from decimal import Decimal
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from courses.models import Category, Course
from discussions.models import Notification
from enrollments.models import Enrollment, WithdrawalRequest
from payments.models import Coupon, Order, PaymentTransaction, RevenueLedger
from payments.services.orders import complete_order_from_gateway

User = get_user_model()


class PurchaseAndWithdrawalNotificationTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.instructor = User.objects.create_user(
            username='inst_owner',
            email='inst_owner@example.com',
            password='Password123!',
            role='instructor',
        )
        self.other_instructor = User.objects.create_user(
            username='inst_other',
            email='inst_other@example.com',
            password='Password123!',
            role='instructor',
        )
        self.admin = User.objects.create_user(
            username='platform_admin',
            email='admin@example.com',
            password='Password123!',
            role='admin',
            is_staff=True,
        )
        self.student = User.objects.create_user(
            username='stud_buyer',
            email='stud_buyer@example.com',
            password='Password123!',
            role='student',
        )
        self.category = Category.objects.create(name='Software Engineering', slug='swe')
        self.paid_course = Course.objects.create(
            title='Advanced Django Architecture',
            slug='advanced-django-arch',
            instructor=self.instructor,
            category=self.category,
            price=Decimal('49.99'),
            is_free=False,
            status=Course.Status.PUBLISHED,
        )
        self.free_course = Course.objects.create(
            title='Intro to Python',
            slug='intro-to-python',
            instructor=self.instructor,
            category=self.category,
            price=Decimal('0.00'),
            is_free=True,
            status=Course.Status.PUBLISHED,
        )

    def test_instructor_notified_when_student_buys_paid_course(self):
        self.client.force_login(self.student)
        checkout_res = self.client.get(reverse('payments:checkout', args=[self.paid_course.slug]))
        self.assertEqual(checkout_res.status_code, 200)

        order = Order.objects.get(user=self.student, course=self.paid_course, status=Order.Status.PENDING)
        process_res = self.client.post(
            reverse('payments:process_payment', args=[order.order_id]),
            {'gateway': 'mock'},
        )
        portal_url = reverse('payments:gateway_portal', args=[order.order_id, 'mock'])
        self.assertRedirects(process_res, portal_url, fetch_redirect_response=False)

        pay_res = self.client.post(
            portal_url,
            {'sender_number': '01712345678', 'transaction_id': 'TRX-MOCK-1001'},
        )
        self.assertEqual(pay_res.status_code, 302)

        order.refresh_from_db()
        self.instructor.refresh_from_db()
        self.admin.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertEqual(order.admin_share_amount, Decimal('5.00'))
        self.assertEqual(order.instructor_share_amount, Decimal('44.99'))
        self.assertEqual(self.admin.wallet_balance, Decimal('5.00'))
        self.assertEqual(self.instructor.wallet_balance, Decimal('44.99'))
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.paid_course).exists())
        self.assertTrue(
            RevenueLedger.objects.filter(
                order=order,
                entry_type=RevenueLedger.EntryType.STUDENT_TO_ADMIN,
                amount=Decimal('49.99'),
                to_user=self.admin,
            ).exists()
        )
        self.assertTrue(
            RevenueLedger.objects.filter(
                order=order,
                entry_type=RevenueLedger.EntryType.ADMIN_TO_INSTRUCTOR,
                amount=Decimal('44.99'),
                from_user=self.admin,
                to_user=self.instructor,
            ).exists()
        )

        notif = Notification.objects.filter(recipient=self.instructor).first()
        self.assertIsNotNone(notif)
        self.assertIn(self.paid_course.title, notif.title)
        self.assertIn('49.99', notif.title)

        admin_notif = Notification.objects.filter(recipient=self.admin).first()
        self.assertIsNotNone(admin_notif)
        self.assertIn('Admin 10%: $5.00', admin_notif.title)
        self.assertIn('Instructor 90%: $44.99', admin_notif.title)

    def test_instructor_notified_when_student_buys_with_100_percent_coupon(self):
        Coupon.objects.create(
            code='FREE100',
            discount_percent=100,
            course=self.paid_course,
            created_by=self.instructor,
        )
        self.client.force_login(self.student)
        res = self.client.get(reverse('payments:checkout', args=[self.paid_course.slug]) + '?coupon=FREE100')
        self.assertEqual(res.status_code, 302)
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.paid_course).exists())

        notif = Notification.objects.filter(recipient=self.instructor).first()
        self.assertIsNotNone(notif)
        self.assertIn('FREE100', notif.title)

    def test_instructor_notified_when_student_enrolls_free_course(self):
        self.client.force_login(self.student)
        res = self.client.get(reverse('enrollments:enroll', args=[self.free_course.slug]))
        self.assertEqual(res.status_code, 302)
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.free_course).exists())

        notif = Notification.objects.filter(recipient=self.instructor).first()
        self.assertIsNotNone(notif)
        self.assertIn(self.free_course.title, notif.title)

    def test_withdrawal_request_approval_refunds_and_removes_student(self):
        order = Order.objects.create(
            user=self.student,
            course=self.paid_course,
            original_amount=Decimal('49.99'),
            discount_amount=Decimal('0.00'),
            final_amount=Decimal('49.99'),
            status=Order.Status.PENDING,
        )
        complete_order_from_gateway(
            order,
            gateway='mock',
            transaction_ref='TXN-MOCK-123456',
            payload={'amount': '49.99', 'status': 'SUCCESS'},
        )
        Notification.objects.all().delete()

        # Student submits withdrawal request
        self.client.force_login(self.student)
        get_res = self.client.get(reverse('enrollments:unenroll', args=[self.paid_course.slug]))
        self.assertEqual(get_res.status_code, 200)
        self.assertContains(get_res, 'data-processing-popup="true"')
        self.assertContains(get_res, 'id="lmsProcessingModal"')

        post_res = self.client.post(
            reverse('enrollments:unenroll', args=[self.paid_course.slug]),
            {'reason': 'Schedule conflict'},
            follow=True,
        )
        self.assertEqual(post_res.status_code, 200)
        # Withdrawal confirmation shows ONLY inside popup modal, never as top alert banner
        post_html = post_res.content.decode('utf-8')
        self.assertIn('data-popup-result="true"', post_html)
        self.assertIn('Withdrawal request sent to the lecturer and admin', post_html)
        self.assertNotIn('alert-popup-only', post_html)

        withdrawal = WithdrawalRequest.objects.get(student=self.student, course=self.paid_course)
        self.assertEqual(withdrawal.status, WithdrawalRequest.Status.PENDING)
        self.assertEqual(withdrawal.refund_amount, Decimal('49.99'))
        self.assertEqual(withdrawal.instructor_paid_amount, Decimal('44.99'))
        self.assertEqual(withdrawal.admin_share_refund, Decimal('5.00'))
        # Student remains enrolled and order remains completed until Stage 2 Admin refund completes
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.paid_course).exists())
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)

        # Both lecturer and admin receive withdrawal notification simultaneously
        inst_notif = Notification.objects.filter(recipient=self.instructor).first()
        admin_notif = Notification.objects.filter(recipient=self.admin).first()
        self.assertIsNotNone(inst_notif)
        self.assertIsNotNone(admin_notif)
        self.assertIn('Withdrawal request', inst_notif.title)
        self.assertIn('Withdrawal request', admin_notif.title)
        self.assertEqual(inst_notif.link, reverse('enrollments:withdrawal_requests'))
        self.assertEqual(admin_notif.link, reverse('enrollments:withdrawal_requests'))

        # Non-owning instructor and student cannot approve withdrawal
        for actor in (self.other_instructor, self.student):
            self.client.force_login(actor)
            denied_res = self.client.post(reverse('enrollments:approve_withdrawal', args=[withdrawal.pk]))
            self.assertEqual(denied_res.status_code, 302)
            withdrawal.refresh_from_db()
            self.assertEqual(withdrawal.status, WithdrawalRequest.Status.PENDING)

        # Admin cannot finalize refund before instructor accepts and remits 90% share
        self.client.force_login(self.admin)
        early_admin_res = self.client.post(
            reverse('enrollments:admin_refund_withdrawal', args=[withdrawal.pk]),
            follow=True,
        )
        self.assertContains(early_admin_res, 'First the course instructor must accept')
        withdrawal.refresh_from_db()
        self.assertEqual(withdrawal.status, WithdrawalRequest.Status.PENDING)

        # Stage 1: Owning instructor accepts withdrawal and pays 90% share back to Admin
        Notification.objects.all().delete()
        self.client.force_login(self.instructor)
        dash_res = self.client.get(reverse('dashboard:instructor_dashboard'))
        self.assertContains(dash_res, self.paid_course.title)
        self.assertContains(dash_res, '44.99')
        self.assertContains(dash_res, 'Recent Purchases')

        list_res = self.client.get(reverse('enrollments:withdrawal_requests'))
        self.assertContains(list_res, 'data-processing-popup="true"')

        approve_res = self.client.post(
            reverse('enrollments:approve_withdrawal', args=[withdrawal.pk]),
            follow=True,
        )
        self.assertEqual(approve_res.status_code, 200)
        approve_html = approve_res.content.decode('utf-8')
        self.assertIn('data-popup-result="true"', approve_html)
        self.assertIn('Accepted withdrawal for', approve_html)
        self.assertIn('transferred $44.99 (90% share) to Admin', approve_html)
        self.assertNotIn('alert-popup-only', approve_html)

        withdrawal.refresh_from_db()
        order.refresh_from_db()
        self.instructor.refresh_from_db()
        self.admin.refresh_from_db()
        self.assertEqual(withdrawal.status, WithdrawalRequest.Status.INSTRUCTOR_APPROVED)
        self.assertEqual(withdrawal.instructor_approved_by, self.instructor)
        self.assertEqual(self.instructor.wallet_balance, Decimal('0.00'))
        self.assertEqual(self.admin.wallet_balance, Decimal('49.99'))
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.paid_course).exists())
        self.assertTrue(
            RevenueLedger.objects.filter(
                order=order,
                withdrawal_request=withdrawal,
                entry_type=RevenueLedger.EntryType.INSTRUCTOR_TO_ADMIN,
                amount=Decimal('44.99'),
                from_user=self.instructor,
                to_user=self.admin,
            ).exists()
        )
        self.assertTrue(Notification.objects.filter(recipient=self.admin, title__icontains='paid $44.99 to Admin').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.student, title__icontains='Awaiting final Admin refund').exists())

        # Instructor cannot execute Stage 2 Admin refund
        self.client.force_login(self.instructor)
        self.client.post(reverse('enrollments:admin_refund_withdrawal', args=[withdrawal.pk]))
        withdrawal.refresh_from_db()
        self.assertEqual(withdrawal.status, WithdrawalRequest.Status.INSTRUCTOR_APPROVED)

        # Stage 2: Admin executes final refund to student account & removes student
        self.client.force_login(self.admin)
        admin_dash_res = self.client.get(reverse('dashboard:admin_dashboard'))
        self.assertContains(admin_dash_res, 'Two-Stage Student Refund')
        self.assertContains(admin_dash_res, 'Refund Student Account')
        self.assertContains(admin_dash_res, 'inst_owner')
        self.assertContains(admin_dash_res, '44.99')

        admin_refund_res = self.client.post(
            reverse('enrollments:admin_refund_withdrawal', args=[withdrawal.pk]),
            follow=True,
        )
        self.assertEqual(admin_refund_res.status_code, 200)
        admin_refund_html = admin_refund_res.content.decode('utf-8')
        self.assertIn('data-popup-result="true"', admin_refund_html)
        self.assertIn('Refunded $49.99 from Admin account', admin_refund_html)
        self.assertNotIn('alert-popup-only', admin_refund_html)

        withdrawal.refresh_from_db()
        order.refresh_from_db()
        self.admin.refresh_from_db()
        self.assertEqual(withdrawal.status, WithdrawalRequest.Status.APPROVED)
        self.assertEqual(withdrawal.reviewed_by, self.admin)
        self.assertEqual(order.status, Order.Status.REFUNDED)
        self.assertEqual(self.admin.wallet_balance, Decimal('0.00'))
        self.assertFalse(Enrollment.objects.filter(student=self.student, course=self.paid_course).exists())
        self.assertTrue(
            PaymentTransaction.objects.filter(order=order, transaction_reference__startswith='REFUND-').exists()
        )
        self.assertTrue(
            RevenueLedger.objects.filter(
                order=order,
                withdrawal_request=withdrawal,
                entry_type=RevenueLedger.EntryType.ADMIN_TO_STUDENT,
                amount=Decimal('49.99'),
                from_user=self.admin,
                to_user=self.student,
            ).exists()
        )

        # Student & instructor notified of final refund
        stud_notif = Notification.objects.filter(recipient=self.student, title__icontains='Refund completed').first()
        self.assertIsNotNone(stud_notif)
        self.assertTrue(Notification.objects.filter(recipient=self.instructor, title__icontains='Admin refunded $49.99').exists())

    def test_free_course_withdrawal_removes_immediately_on_instructor_accept(self):
        Enrollment.objects.create(student=self.student, course=self.free_course)
        self.client.force_login(self.student)
        self.client.post(reverse('enrollments:unenroll', args=[self.free_course.slug]), {'reason': 'Done browsing'})
        withdrawal = WithdrawalRequest.objects.get(student=self.student, course=self.free_course)

        self.client.force_login(self.instructor)
        res = self.client.post(reverse('enrollments:approve_withdrawal', args=[withdrawal.pk]))
        self.assertEqual(res.status_code, 302)
        withdrawal.refresh_from_db()
        self.assertEqual(withdrawal.status, WithdrawalRequest.Status.APPROVED)
        self.assertFalse(Enrollment.objects.filter(student=self.student, course=self.free_course).exists())

    def test_withdrawal_request_decline_keeps_enrollment_and_order(self):
        order = Order.objects.create(
            user=self.student,
            course=self.paid_course,
            original_amount=Decimal('49.99'),
            discount_amount=Decimal('0.00'),
            final_amount=Decimal('49.99'),
            status=Order.Status.COMPLETED,
            transaction_id='TXN-MOCK-999999',
        )
        Enrollment.objects.create(student=self.student, course=self.paid_course)

        self.client.force_login(self.student)
        self.client.post(reverse('enrollments:unenroll', args=[self.paid_course.slug]), {'reason': 'Testing'})
        withdrawal = WithdrawalRequest.objects.get(student=self.student, course=self.paid_course)

        self.client.force_login(self.instructor)
        res = self.client.post(reverse('enrollments:reject_withdrawal', args=[withdrawal.pk]))
        self.assertEqual(res.status_code, 302)

        withdrawal.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(withdrawal.status, WithdrawalRequest.Status.REJECTED)
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.paid_course).exists())

    @override_settings(
        SSLCOMMERZ_STORE_ID='novat6b1aec0a22022',
        SSLCOMMERZ_STORE_PASSWD='test_store_secret',
        SSLCOMMERZ_CURRENCY='BDT',
    )
    @patch('payments.services.sslcommerz._http_get_json')
    def test_withdrawal_approval_invokes_sslcommerz_refund_and_rolls_back_on_error(self, mock_get):
        order = Order.objects.create(
            user=self.student,
            course=self.paid_course,
            original_amount=Decimal('49.99'),
            discount_amount=Decimal('0.00'),
            final_amount=Decimal('49.99'),
            status=Order.Status.PENDING,
        )
        complete_order_from_gateway(
            order,
            gateway='sslcommerz',
            transaction_ref='VAL_WDR_001',
            payload={'stage': 'validated', 'bank_tran_id': 'BANK_WDR_77'},
        )

        self.client.force_login(self.student)
        self.client.post(reverse('enrollments:unenroll', args=[self.paid_course.slug]), {'reason': 'Schedule conflict'})
        withdrawal = WithdrawalRequest.objects.get(student=self.student, course=self.paid_course)

        # Stage 1: Instructor accepts & remits 90% share ($44.99) to Admin
        self.client.force_login(self.instructor)
        stage1_res = self.client.post(reverse('enrollments:approve_withdrawal', args=[withdrawal.pk]))
        self.assertEqual(stage1_res.status_code, 302)
        withdrawal.refresh_from_db()
        self.instructor.refresh_from_db()
        self.admin.refresh_from_db()
        self.assertEqual(withdrawal.status, WithdrawalRequest.Status.INSTRUCTOR_APPROVED)
        self.assertEqual(self.instructor.wallet_balance, Decimal('0.00'))
        self.assertEqual(self.admin.wallet_balance, Decimal('49.99'))

        # Stage 2: If SSLCommerz rejects refund, withdrawal stays instructor_approved and enrollment remains active
        mock_get.return_value = {'APIConnect': 'DONE', 'status': 'failed', 'errorReason': 'Gateway busy'}
        self.client.force_login(self.admin)
        err_res = self.client.post(reverse('enrollments:admin_refund_withdrawal', args=[withdrawal.pk]), follow=True)
        self.assertContains(err_res, 'Gateway busy')
        withdrawal.refresh_from_db()
        order.refresh_from_db()
        self.admin.refresh_from_db()
        self.assertEqual(withdrawal.status, WithdrawalRequest.Status.INSTRUCTOR_APPROVED)
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertEqual(self.admin.wallet_balance, Decimal('49.99'))
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.paid_course).exists())

        # Once SSLCommerz succeeds, Admin refund approves, order refunds, and student is removed
        mock_get.return_value = {
            'APIConnect': 'DONE',
            'status': 'processing',
            'refund_ref_id': 'SSL_WDR_123',
            'bank_tran_id': 'BANK_WDR_77',
            'trans_id': 'TXN_WDR_ORIG',
        }
        ok_res = self.client.post(reverse('enrollments:admin_refund_withdrawal', args=[withdrawal.pk]))
        self.assertEqual(ok_res.status_code, 302)
        withdrawal.refresh_from_db()
        order.refresh_from_db()
        self.admin.refresh_from_db()
        self.assertEqual(withdrawal.status, WithdrawalRequest.Status.APPROVED)
        self.assertEqual(order.status, Order.Status.REFUNDED)
        self.assertEqual(self.admin.wallet_balance, Decimal('0.00'))
        self.assertFalse(Enrollment.objects.filter(student=self.student, course=self.paid_course).exists())
        self.assertTrue(
            PaymentTransaction.objects.filter(
                order=order, gateway='sslcommerz', transaction_reference='SSL_WDR_123'
            ).exists()
        )
