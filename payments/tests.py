from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from courses.models import Course, Category
from discussions.models import Notification
from enrollments.models import Enrollment
from payments.forms import CouponForm
from payments.models import Coupon, Order, PaymentTransaction, RevenueLedger
from payments.services.shurjopay import build_shurjopay_payload
from payments.services.sslcommerz import _build_ssl_context, build_sslcommerz_payload

User = get_user_model()


class CouponSystemTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Users
        self.admin = User.objects.create_superuser(
            username='admin_boss',
            email='admin@test.com',
            password='Password123!',
        )
        self.instructor_a = User.objects.create_user(
            username='instructor_a',
            email='inst_a@test.com',
            password='Password123!',
            role='instructor',
        )
        self.instructor_b = User.objects.create_user(
            username='instructor_b',
            email='inst_b@test.com',
            password='Password123!',
            role='instructor',
        )
        self.student = User.objects.create_user(
            username='student_sam',
            email='student@test.com',
            password='Password123!',
            role='student',
        )

        self.category = Category.objects.create(name='Computer Science', slug='cs')

        # Courses
        self.course_a = Course.objects.create(
            title='Course By Instructor A',
            slug='course-a',
            instructor=self.instructor_a,
            category=self.category,
            price=Decimal('100.00'),
            status=Course.Status.PUBLISHED,
        )
        self.course_b = Course.objects.create(
            title='Course By Instructor B',
            slug='course-b',
            instructor=self.instructor_b,
            category=self.category,
            price=Decimal('50.00'),
            status=Course.Status.PUBLISHED,
        )

    def test_instructor_can_create_coupon_for_own_course(self):
        """Instructors can successfully create coupons for their own courses."""
        form_data = {
            'code': 'INSTA25',
            'discount_percent': 25,
            'course': self.course_a.pk,
            'max_uses': 50,
            'is_active': True,
        }
        form = CouponForm(data=form_data, user=self.instructor_a)
        self.assertTrue(form.is_valid(), form.errors)
        coupon = form.save(commit=False)
        coupon.created_by = self.instructor_a
        coupon.save()

        self.assertEqual(coupon.code, 'INSTA25')
        self.assertEqual(coupon.course, self.course_a)
        self.assertEqual(coupon.created_by, self.instructor_a)

    def test_instructor_cannot_create_coupon_for_another_instructors_course(self):
        """Instructors cannot create coupons targeting other instructors' courses."""
        form_data = {
            'code': 'HACK50',
            'discount_percent': 50,
            'course': self.course_b.pk,  # Course owned by instructor_b
            'max_uses': 50,
            'is_active': True,
        }
        form = CouponForm(data=form_data, user=self.instructor_a)
        self.assertFalse(form.is_valid())
        self.assertIn('course', form.errors)

    def test_instructor_cannot_create_sitewide_coupon(self):
        """Instructors cannot create coupons with course=None (site-wide)."""
        form_data = {
            'code': 'GLOBAL20',
            'discount_percent': 20,
            'course': '',  # Blank course
            'max_uses': 50,
            'is_active': True,
        }
        form = CouponForm(data=form_data, user=self.instructor_a)
        self.assertFalse(form.is_valid())
        self.assertIn('course', form.errors)

    def test_admin_can_create_sitewide_coupon(self):
        """Admins can create site-wide coupons that apply to all courses."""
        form_data = {
            'code': 'ADMINALL30',
            'discount_percent': 30,
            'course': '',  # Blank course = site-wide
            'max_uses': 200,
            'is_active': True,
        }
        form = CouponForm(data=form_data, user=self.admin)
        self.assertTrue(form.is_valid(), form.errors)
        coupon = form.save(commit=False)
        coupon.created_by = self.admin
        coupon.save()

        self.assertEqual(coupon.code, 'ADMINALL30')
        self.assertIsNone(coupon.course)
        self.assertTrue(coupon.is_site_wide)

    def test_admin_can_create_course_specific_coupon_on_any_course(self):
        """Admins can create coupons for any course on the platform."""
        form_data = {
            'code': 'ADMINSPECIAL',
            'discount_percent': 40,
            'course': self.course_b.pk,
            'max_uses': 20,
            'is_active': True,
        }
        form = CouponForm(data=form_data, user=self.admin)
        self.assertTrue(form.is_valid(), form.errors)
        coupon = form.save(commit=False)
        coupon.created_by = self.admin
        coupon.save()

        self.assertEqual(coupon.course, self.course_b)

    def test_checkout_course_specific_coupon_validation(self):
        """A course-specific coupon is valid on its target course and rejected on other courses."""
        coupon = Coupon.objects.create(
            code='TARGETA',
            discount_percent=20,
            course=self.course_a,
            created_by=self.instructor_a,
        )

        # Valid on course_a
        is_valid, reason = coupon.is_valid(course=self.course_a)
        self.assertTrue(is_valid)

        # Rejected on course_b
        is_valid, reason = coupon.is_valid(course=self.course_b)
        self.assertFalse(is_valid)
        self.assertIn("only valid for 'Course By Instructor A'", reason)

    def test_checkout_sitewide_coupon_valid_on_any_course(self):
        """A site-wide coupon (course=None) is valid on any course."""
        coupon = Coupon.objects.create(
            code='SITEWIDE10',
            discount_percent=10,
            course=None,
            created_by=self.admin,
        )

        is_valid_a, _ = coupon.is_valid(course=self.course_a)
        is_valid_b, _ = coupon.is_valid(course=self.course_b)
        self.assertTrue(is_valid_a)
        self.assertTrue(is_valid_b)

    def test_student_forbidden_from_managing_coupons(self):
        """Students cannot access the coupon console."""
        self.client.force_login(self.student)
        res = self.client.get(reverse('payments:coupon_list'))
        self.assertEqual(res.status_code, 302)  # Redirects with permission denied

    def test_instructor_console_only_shows_authored_coupons(self):
        """Instructors only see coupons for their courses, not other instructors'."""
        coupon_a = Coupon.objects.create(code='COUPONA', discount_percent=10, course=self.course_a, created_by=self.instructor_a)
        coupon_b = Coupon.objects.create(code='COUPONB', discount_percent=10, course=self.course_b, created_by=self.instructor_b)

        self.client.force_login(self.instructor_a)
        res = self.client.get(reverse('payments:coupon_list'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'COUPONA')
        self.assertNotContains(res, 'COUPONB')

    def test_admin_console_shows_all_coupons(self):
        """Admin console lists coupons across the entire system."""
        Coupon.objects.create(code='COUPONA', discount_percent=10, course=self.course_a, created_by=self.instructor_a)
        Coupon.objects.create(code='COUPONB', discount_percent=10, course=self.course_b, created_by=self.instructor_b)

        self.client.force_login(self.admin)
        res = self.client.get(reverse('payments:coupon_list'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'COUPONA')
        self.assertContains(res, 'COUPONB')


class SSLCommerzGatewayTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.instructor = User.objects.create_user(
            username='ssl_inst',
            email='ssl_inst@example.com',
            password='Password123!',
            role='instructor',
        )
        self.student = User.objects.create_user(
            username='ssl_student',
            first_name='Customer',
            last_name='Name',
            email='customer@example.com',
            password='Password123!',
            role='student',
            address='Dhaka',
            city='Dhaka',
            postal_code='1000',
            country='Bangladesh',
            phone_number='01711111111',
        )
        self.category = Category.objects.create(name='Electronic', slug='electronic')
        self.course = Course.objects.create(
            title='Computer',
            slug='computer-course',
            instructor=self.instructor,
            category=self.category,
            price=Decimal('100.00'),
            status=Course.Status.PUBLISHED,
        )
        self.coupon = Coupon.objects.create(
            code='SSL20',
            discount_percent=20,
            course=self.course,
            created_by=self.instructor,
        )
        self.order = Order.objects.create(
            user=self.student,
            course=self.course,
            coupon=self.coupon,
            original_amount=Decimal('100.00'),
            discount_amount=Decimal('20.00'),
            final_amount=Decimal('80.00'),
            status=Order.Status.PENDING,
        )

    @override_settings(
        SSLCOMMERZ_STORE_ID='novat6b1aec0a22022',
        SSLCOMMERZ_STORE_PASSWD='test_store_secret',
        SSLCOMMERZ_IS_SANDBOX=True,
        SSLCOMMERZ_CURRENCY='BDT',
    )
    def test_build_sslcommerz_payload_contains_required_v4_fields(self):
        payload = build_sslcommerz_payload(
            self.order,
            {
                'success_url': 'https://example.com/success',
                'fail_url': 'https://example.com/fail',
                'cancel_url': 'https://example.com/cancel',
                'ipn_url': 'https://example.com/ipn',
            },
            tran_id='TXN_1796926589',
        )
        self.assertEqual(payload['store_id'], 'novat6b1aec0a22022')
        self.assertEqual(payload['store_passwd'], 'test_store_secret')
        self.assertEqual(payload['total_amount'], '80.00')
        self.assertEqual(payload['currency'], 'BDT')
        self.assertEqual(payload['tran_id'], 'TXN_1796926589')
        self.assertEqual(payload['cus_name'], 'Customer Name')
        self.assertEqual(payload['cus_email'], 'customer@example.com')
        self.assertEqual(payload['cus_city'], 'Dhaka')
        self.assertEqual(payload['cus_postcode'], '1000')
        self.assertEqual(payload['cus_country'], 'Bangladesh')
        self.assertEqual(payload['cus_phone'], '01711111111')
        self.assertEqual(payload['shipping_method'], 'NO')
        self.assertEqual(payload['product_name'], 'Computer')
        self.assertEqual(payload['product_category'], 'Electronic')
        self.assertEqual(payload['product_profile'], 'general')

    @override_settings(SSLCOMMERZ_STORE_ID='novat6b1aec0a22022', SSLCOMMERZ_STORE_PASSWD='')
    def test_checkout_redirects_with_message_when_store_passwd_missing(self):
        self.client.force_login(self.student)
        checkout_page = self.client.get(reverse('payments:checkout', args=[self.course.slug]))
        self.assertEqual(checkout_page.status_code, 200)

        res = self.client.post(
            reverse('payments:process_payment', args=[self.order.order_id]),
            {'gateway': 'sslcommerz'},
            follow=True,
        )
        self.assertRedirects(res, reverse('payments:checkout', args=[self.course.slug]))
        self.assertContains(res, 'SSLCOMMERZ_STORE_PASSWD')
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PENDING)

    @override_settings(
        SSLCOMMERZ_STORE_ID='novat6b1aec0a22022',
        SSLCOMMERZ_STORE_PASSWD='test_store_secret',
        SSLCOMMERZ_IS_SANDBOX=True,
        SSLCOMMERZ_CURRENCY='BDT',
    )
    @patch('payments.services.sslcommerz._http_get_json')
    @patch('payments.services.sslcommerz._http_post_form')
    def test_sslcommerz_session_initiation_and_validated_success_flow(self, mock_post, mock_get):
        admin_user = User.objects.create_user(
            username='ssl_admin',
            email='ssl_admin@example.com',
            password='Password123!',
            role='admin',
            is_staff=True,
        )
        mock_post.return_value = {
            'status': 'SUCCESS',
            'sessionkey': 'SESSIONKEY123',
            'GatewayPageURL': 'https://sandbox.sslcommerz.com/gwprocess/v4/gw.php?Q=PAY&SESSIONKEY=SESSIONKEY123',
        }

        self.client.force_login(self.student)
        init_res = self.client.post(
            reverse('payments:process_payment', args=[self.order.order_id]),
            {'gateway': 'sslcommerz'},
        )
        self.assertEqual(init_res.status_code, 302)
        self.assertIn('sandbox.sslcommerz.com/gwprocess/v4/gw.php', init_res.url)

        self.order.refresh_from_db()
        tran_id = self.order.transaction_id
        self.assertTrue(tran_id.startswith('TXN_'))
        self.assertEqual(self.order.status, Order.Status.PENDING)

        # Mock SSLCommerz Validator API verification
        mock_get.return_value = {
            'status': 'VALID',
            'tran_id': tran_id,
            'val_id': 'VAL_ID_999',
            'amount': '80.00',
            'currency': 'BDT',
            'card_type': 'BKASH-BKash',
        }

        # Cross-site POST from SSLCommerz gateway does not require CSRF or session cookie
        anon_client = Client()
        success_res = anon_client.post(
            reverse('payments:sslcommerz_success'),
            {'tran_id': tran_id, 'val_id': 'VAL_ID_999', 'value_a': self.order.order_id},
        )
        self.assertEqual(success_res.status_code, 200)
        self.assertContains(success_res, 'Payment Confirmed')
        self.assertContains(success_res, reverse('payments:order_invoice', args=[self.order.order_id]))

        # Same-site authenticated callback redirects directly to invoice
        auth_res = self.client.post(
            reverse('payments:sslcommerz_success'),
            {'tran_id': tran_id, 'val_id': 'VAL_ID_999', 'value_a': self.order.order_id},
        )
        self.assertEqual(auth_res.status_code, 302)
        self.assertEqual(auth_res.url, reverse('payments:order_invoice', args=[self.order.order_id]))

        self.order.refresh_from_db()
        self.coupon.refresh_from_db()
        self.instructor.refresh_from_db()
        admin_user.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)
        self.assertEqual(self.order.transaction_id, 'VAL_ID_999')
        self.assertEqual(self.order.admin_share_amount, Decimal('8.00'))
        self.assertEqual(self.order.instructor_share_amount, Decimal('72.00'))
        self.assertEqual(admin_user.wallet_balance, Decimal('8.00'))
        self.assertEqual(self.instructor.wallet_balance, Decimal('72.00'))
        self.assertTrue(
            RevenueLedger.objects.filter(
                order=self.order,
                entry_type=RevenueLedger.EntryType.STUDENT_TO_ADMIN,
                amount=Decimal('80.00'),
                to_user=admin_user,
            ).exists()
        )
        self.assertTrue(
            RevenueLedger.objects.filter(
                order=self.order,
                entry_type=RevenueLedger.EntryType.ADMIN_TO_INSTRUCTOR,
                amount=Decimal('72.00'),
                from_user=admin_user,
                to_user=self.instructor,
            ).exists()
        )
        self.assertEqual(self.coupon.used_count, 1)
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.course).exists())
        self.assertTrue(Notification.objects.filter(recipient=self.instructor).exists())
        self.assertEqual(Notification.objects.filter(recipient=admin_user).count(), 1)

        # Subsequent IPN delivery is idempotent and does not double-count coupon or notifications
        ipn_res = anon_client.post(
            reverse('payments:sslcommerz_ipn'),
            {'tran_id': tran_id, 'val_id': 'VAL_ID_999', 'value_a': self.order.order_id},
        )
        self.assertEqual(ipn_res.status_code, 200)
        self.assertFalse(ipn_res.json()['newly_completed'])
        self.coupon.refresh_from_db()
        self.instructor.refresh_from_db()
        admin_user.refresh_from_db()
        self.assertEqual(self.coupon.used_count, 1)
        self.assertEqual(self.instructor.wallet_balance, Decimal('72.00'))
        self.assertEqual(admin_user.wallet_balance, Decimal('8.00'))
        self.assertEqual(Notification.objects.filter(recipient=self.instructor).count(), 1)
        self.assertEqual(Notification.objects.filter(recipient=admin_user).count(), 1)

    @override_settings(
        SSLCOMMERZ_STORE_ID='novat6b1aec0a22022',
        SSLCOMMERZ_STORE_PASSWD='test_store_secret',
        SSLCOMMERZ_CURRENCY='BDT',
    )
    @patch('payments.services.sslcommerz._http_get_json')
    def test_sslcommerz_rejects_underpayment_and_handles_fail_cancel(self, mock_get):
        self.order.transaction_id = 'TXN_TAMPERCHECK'
        self.order.save(update_fields=['transaction_id'])

        mock_get.return_value = {
            'status': 'VALID',
            'tran_id': 'TXN_TAMPERCHECK',
            'val_id': 'VAL_BAD_AMT',
            'amount': '10.00',
            'currency': 'BDT',
        }
        self.client.force_login(self.student)
        bad_res = self.client.post(
            reverse('payments:sslcommerz_success'),
            {'tran_id': 'TXN_TAMPERCHECK', 'val_id': 'VAL_BAD_AMT'},
        )
        self.assertEqual(bad_res.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PENDING)
        self.assertFalse(Enrollment.objects.filter(student=self.student, course=self.course).exists())

        # Cancel keeps pending and logs cancellation
        cancel_res = self.client.post(
            reverse('payments:sslcommerz_cancel'),
            {'tran_id': 'TXN_TAMPERCHECK', 'value_a': self.order.order_id},
        )
        self.assertRedirects(cancel_res, reverse('payments:checkout', args=[self.course.slug]), fetch_redirect_response=False)
        self.assertTrue(PaymentTransaction.objects.filter(order=self.order, gateway='sslcommerz').exists())

        # Fail marks order failed and redirects back to checkout
        fail_res = self.client.post(
            reverse('payments:sslcommerz_fail'),
            {'tran_id': 'TXN_TAMPERCHECK', 'value_a': self.order.order_id},
        )
        self.assertRedirects(fail_res, reverse('payments:checkout', args=[self.course.slug]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.FAILED)

        # Cross-site anonymous fail renders 200 status page cleanly without login redirect
        anon_fail_res = Client().post(
            reverse('payments:sslcommerz_fail'),
            {'tran_id': 'TXN_TAMPERCHECK', 'value_a': self.order.order_id},
        )
        self.assertEqual(anon_fail_res.status_code, 200)
        self.assertContains(anon_fail_res, 'Authorization Declined')

        # Duplicate pending orders do not crash checkout()
        Order.objects.create(
            user=self.student,
            course=self.course,
            original_amount=Decimal('100.00'),
            discount_amount=Decimal('0.00'),
            final_amount=Decimal('100.00'),
            status=Order.Status.PENDING,
        )
        checkout_res = self.client.get(reverse('payments:checkout', args=[self.course.slug]))
        self.assertEqual(checkout_res.status_code, 200)

    def test_ssl_context_loads_verified_ca_certificates(self):
        ctx = _build_ssl_context()
        self.assertGreater(ctx.cert_store_stats().get('x509_ca', 0), 50)

    @override_settings(
        SSLCOMMERZ_STORE_ID='novat6b1aec0a22022',
        SSLCOMMERZ_STORE_PASSWD='test_store_secret',
        SSLCOMMERZ_CURRENCY='BDT',
    )
    @patch('payments.services.sslcommerz._http_get_json')
    def test_sslcommerz_refund_initiation_and_status_query(self, mock_get):
        # Complete an SSLCommerz order with bank_tran_id recorded
        self.order.status = Order.Status.COMPLETED
        self.order.transaction_id = 'VAL_REFUND_TEST'
        self.order.save(update_fields=['status', 'transaction_id'])
        PaymentTransaction.objects.create(
            order=self.order,
            gateway='sslcommerz',
            transaction_reference='VAL_REFUND_TEST',
            payload={
                'stage': 'validated',
                'bank_tran_id': 'BANK_TXN_7788',
                'validation': {'status': 'VALID', 'bank_tran_id': 'BANK_TXN_7788', 'amount': '80.00'},
            },
        )
        Enrollment.objects.create(student=self.student, course=self.course)

        # Students cannot access refund console or trigger refunds
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse('payments:refund_list')).status_code, 302)
        self.assertEqual(
            self.client.post(reverse('payments:refund_order', args=[self.order.order_id])).status_code,
            302,
        )
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)

        # Owning instructor can open refund console and initiate SSLCommerz refund
        self.client.force_login(self.instructor)
        console_res = self.client.get(reverse('payments:refund_list'))
        self.assertEqual(console_res.status_code, 200)
        self.assertContains(console_res, self.order.order_id)
        self.assertContains(console_res, 'SSLCommerz Refund')

        mock_get.return_value = {
            'APIConnect': 'DONE',
            'status': 'success',
            'refund_ref_id': 'REF_SSL_555',
            'bank_tran_id': 'BANK_TXN_7788',
            'trans_id': 'TXN_ORIG_1',
            'errorReason': '',
        }

        refund_res = self.client.post(
            reverse('payments:refund_order', args=[self.order.order_id]),
            {'refund_reason': 'Student requested cancellation', 'refund_amount': '80.00'},
        )
        self.assertEqual(refund_res.status_code, 302)

        # Verify SSLCommerz Merchant Refund API parameters
        called_url, called_params = mock_get.call_args[0]
        self.assertIn('merchantTransIDvalidationAPI.php', called_url)
        self.assertEqual(called_params['bank_tran_id'], 'BANK_TXN_7788')
        self.assertEqual(called_params['refund_amount'], '80.00')
        self.assertEqual(called_params['refund_remarks'], 'Student requested cancellation')

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.REFUNDED)
        self.assertFalse(Enrollment.objects.filter(student=self.student, course=self.course).exists())
        refund_tx = PaymentTransaction.objects.filter(
            order=self.order,
            gateway='sslcommerz',
            transaction_reference='REF_SSL_555',
        ).first()
        self.assertIsNotNone(refund_tx)
        self.assertEqual(refund_tx.payload.get('refund_ref_id'), 'REF_SSL_555')
        self.assertTrue(Notification.objects.filter(recipient=self.student).exists())

        # Check live refund status endpoint
        mock_get.return_value = {
            'APIConnect': 'DONE',
            'bank_tran_id': 'BANK_TXN_7788',
            'trans_id': 'TXN_ORIG_1',
            'refund_ref_id': 'REF_SSL_555',
            'status': 'success',
            'errorReason': '',
        }
        status_res = self.client.post(reverse('payments:check_refund_status', args=[self.order.order_id]))
        self.assertEqual(status_res.status_code, 302)
        _, query_params = mock_get.call_args[0]
        self.assertEqual(query_params['refund_ref_id'], 'REF_SSL_555')
        refund_tx.refresh_from_db()
        self.assertEqual(refund_tx.payload.get('status'), 'SUCCESS')

    @override_settings(
        SSLCOMMERZ_STORE_ID='novat6b1aec0a22022',
        SSLCOMMERZ_STORE_PASSWD='test_store_secret',
        SSLCOMMERZ_CURRENCY='BDT',
    )
    @patch('payments.services.sslcommerz._http_get_json')
    def test_sslcommerz_refund_failure_preserves_order_and_enrollment(self, mock_get):
        self.order.status = Order.Status.COMPLETED
        self.order.transaction_id = 'VAL_FAIL_TEST'
        self.order.save(update_fields=['status', 'transaction_id'])
        PaymentTransaction.objects.create(
            order=self.order,
            gateway='sslcommerz',
            transaction_reference='VAL_FAIL_TEST',
            payload={'stage': 'validated', 'bank_tran_id': 'BANK_FAIL_99'},
        )
        Enrollment.objects.create(student=self.student, course=self.course)

        mock_get.return_value = {
            'APIConnect': 'DONE',
            'status': 'failed',
            'errorReason': 'Bank declined refund window.',
        }
        self.client.force_login(self.instructor)
        res = self.client.post(
            reverse('payments:refund_order', args=[self.order.order_id]),
            {'refund_reason': 'Too late'},
            follow=True,
        )
        self.assertContains(res, 'Bank declined refund window.')
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.course).exists())


class ShurjoPayGatewayTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_user(
            username='sp_admin',
            email='sp_admin@example.com',
            password='Password123!',
            role='admin',
            is_staff=True,
        )
        self.instructor = User.objects.create_user(
            username='sp_inst',
            email='sp_inst@example.com',
            password='Password123!',
            role='instructor',
        )
        self.student = User.objects.create_user(
            username='sp_student',
            first_name='Customer',
            last_name='Name',
            email='customer@example.com',
            password='Password123!',
            role='student',
            address='Dhaka',
            city='Dhaka',
            postal_code='1000',
            phone_number='01711111111',
        )
        self.category = Category.objects.create(name='Software', slug='software')
        self.course = Course.objects.create(
            title='Django Payments Lab',
            slug='django-payments-lab',
            instructor=self.instructor,
            category=self.category,
            price=Decimal('100.00'),
            status=Course.Status.PUBLISHED,
        )
        self.coupon = Coupon.objects.create(
            code='SP20',
            discount_percent=20,
            course=self.course,
            created_by=self.instructor,
        )
        self.order = Order.objects.create(
            user=self.student,
            course=self.course,
            coupon=self.coupon,
            original_amount=Decimal('100.00'),
            discount_amount=Decimal('20.00'),
            final_amount=Decimal('80.00'),
            status=Order.Status.PENDING,
        )

    @override_settings(
        SHURJOPAY_USERNAME='sp_sandbox',
        SHURJOPAY_PASSWORD='pyyk97hu&6u6',
        SHURJOPAY_PREFIX='NOK',
        SHURJOPAY_IS_SANDBOX=True,
        SHURJOPAY_CURRENCY='BDT',
    )
    def test_checkout_shows_shurjopay_and_payload_matches_spec(self):
        self.client.force_login(self.student)
        checkout_res = self.client.get(reverse('payments:checkout', args=[self.course.slug]))
        self.assertEqual(checkout_res.status_code, 200)
        self.assertContains(checkout_res, 'shurjoPay Gateway')
        self.assertContains(checkout_res, 'value="shurjopay"')
        self.assertNotContains(checkout_res, 'SSLCommerz Gateway')
        self.assertNotContains(checkout_res, 'Authorize Payment')
        self.assertContains(checkout_res, 'data-hold-gateway="true"')
        self.assertContains(checkout_res, 'id="gatewayHoldWindow"')
        self.assertContains(checkout_res, '2 seconds')

        payload = build_shurjopay_payload(
            self.order,
            callback_urls={
                'return_url': 'http://testserver/payments/shurjopay/return/',
                'cancel_url': 'http://testserver/payments/shurjopay/cancel/',
            },
            auth_data={'token': 'JWT_TOK', 'store_id': 1},
            merchant_order_id='NOKTESTORDER1',
            client_ip='127.0.0.1',
        )
        self.assertEqual(payload['prefix'], 'NOK')
        self.assertEqual(payload['token'], 'JWT_TOK')
        self.assertEqual(payload['store_id'], 1)
        self.assertEqual(payload['amount'], '80.00')
        self.assertEqual(payload['currency'], 'BDT')
        self.assertEqual(payload['order_id'], 'NOKTESTORDER1')
        self.assertEqual(payload['value1'], self.order.order_id)
        self.assertEqual(payload['customer_email'], 'customer@example.com')

    @override_settings(
        SHURJOPAY_USERNAME='sp_sandbox',
        SHURJOPAY_PASSWORD='pyyk97hu&6u6',
        SHURJOPAY_PREFIX='NOK',
        SHURJOPAY_IS_SANDBOX=True,
        SHURJOPAY_CURRENCY='BDT',
    )
    @patch('payments.services.shurjopay._http_post_json')
    def test_shurjopay_initiation_and_verification_completes_order_with_split(self, mock_post):
        mock_post.side_effect = [
            {
                'token': 'SP_JWT_1',
                'store_id': 1,
                'execute_url': 'https://sandbox.shurjopayment.com/api/secret-pay',
                'token_type': 'Bearer',
                'sp_code': '200',
                'message': 'Ok',
            },
            {
                'checkout_url': 'https://sandbox.securepay.shurjopayment.com/spaycheckout/?order_id=NOK6B1C999',
                'sp_order_id': 'NOK6B1C999',
                'customer_order_id': 'NOK_CUST_1',
                'transactionStatus': 'Initiated',
            },
            {
                'token': 'SP_JWT_2',
                'store_id': 1,
                'execute_url': 'https://sandbox.shurjopayment.com/api/secret-pay',
                'sp_code': '200',
            },
            [
                {
                    'order_id': 'NOK6B1C999',
                    'customer_order_id': 'NOK_CUST_1',
                    'currency': 'BDT',
                    'amount': '80.0000',
                    'payable_amount': '80.0000',
                    'recived_amount': '80.0000',
                    'sp_code': '1000',
                    'sp_message': 'Success',
                    'bank_status': 'Success',
                    'bank_trx_id': 'SP_BANK_77',
                    'invoice_no': 'SP_INV_77',
                    'method': 'bKash',
                    'value1': self.order.order_id,
                }
            ],
            {
                'token': 'SP_JWT_3',
                'store_id': 1,
                'sp_code': '200',
            },
            [
                {
                    'order_id': 'NOK6B1C999',
                    'customer_order_id': 'NOK_CUST_1',
                    'currency': 'BDT',
                    'payable_amount': '80.0000',
                    'sp_code': '1000',
                    'bank_status': 'Success',
                    'value1': self.order.order_id,
                }
            ],
        ]

        self.client.force_login(self.student)
        init_res = self.client.post(
            reverse('payments:process_payment', args=[self.order.order_id]),
            {'gateway': 'shurjopay'},
        )
        self.assertEqual(init_res.status_code, 302)
        self.assertIn('sandbox.securepay.shurjopayment.com/spaycheckout', init_res.url)

        self.order.refresh_from_db()
        self.assertEqual(self.order.transaction_id, 'NOK6B1C999')
        self.assertEqual(self.order.status, Order.Status.PENDING)

        # Cross-site browser return from shurjoPay renders confirmation page without losing status
        anon_client = Client()
        ret_res = anon_client.get(reverse('payments:shurjopay_return'), {'order_id': 'NOK6B1C999'})
        self.assertEqual(ret_res.status_code, 200)
        self.assertContains(ret_res, 'Your shurjoPay payment')
        self.assertContains(ret_res, reverse('payments:order_invoice', args=[self.order.order_id]))

        # Same-site return redirects directly to invoice
        auth_ret = self.client.get(reverse('payments:shurjopay_return'), {'order_id': 'NOK6B1C999'})
        self.assertEqual(auth_ret.status_code, 302)
        self.assertEqual(auth_ret.url, reverse('payments:order_invoice', args=[self.order.order_id]))

        self.order.refresh_from_db()
        self.coupon.refresh_from_db()
        self.instructor.refresh_from_db()
        self.admin.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)
        self.assertEqual(self.order.transaction_id, 'NOK6B1C999')
        self.assertEqual(self.order.admin_share_amount, Decimal('8.00'))
        self.assertEqual(self.order.instructor_share_amount, Decimal('72.00'))
        self.assertEqual(self.admin.wallet_balance, Decimal('8.00'))
        self.assertEqual(self.instructor.wallet_balance, Decimal('72.00'))
        self.assertEqual(self.coupon.used_count, 1)
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.course).exists())
        self.assertTrue(
            PaymentTransaction.objects.filter(
                order=self.order, gateway='shurjopay', transaction_reference='NOK6B1C999'
            ).exists()
        )
        self.assertTrue(
            RevenueLedger.objects.filter(
                order=self.order,
                entry_type=RevenueLedger.EntryType.STUDENT_TO_ADMIN,
                amount=Decimal('80.00'),
                to_user=self.admin,
            ).exists()
        )

        # Asynchronous IPN delivery is idempotent
        ipn_res = anon_client.post(
            reverse('payments:shurjopay_ipn'),
            data='{"order_id": "NOK6B1C999"}',
            content_type='application/json',
        )
        self.assertEqual(ipn_res.status_code, 200)
        self.assertFalse(ipn_res.json()['newly_completed'])
        self.assertEqual(Notification.objects.filter(recipient=self.instructor).count(), 1)
        self.assertEqual(Notification.objects.filter(recipient=self.admin).count(), 1)

    @override_settings(
        SHURJOPAY_USERNAME='sp_sandbox',
        SHURJOPAY_PASSWORD='pyyk97hu&6u6',
        SHURJOPAY_PREFIX='NOK',
        SHURJOPAY_IS_SANDBOX=True,
        SHURJOPAY_CURRENCY='BDT',
    )
    @patch('payments.services.shurjopay._http_post_json')
    def test_shurjopay_underpayment_and_cancel_callbacks(self, mock_post):
        self.order.transaction_id = 'NOK_UNDER_1'
        self.order.save(update_fields=['transaction_id'])

        mock_post.side_effect = [
            {'token': 'TOK_1', 'store_id': 1, 'sp_code': '200'},
            [
                {
                    'order_id': 'NOK_UNDER_1',
                    'currency': 'BDT',
                    'payable_amount': '10.0000',
                    'sp_code': '1000',
                    'bank_status': 'Success',
                    'value1': self.order.order_id,
                }
            ],
        ]

        # Cancel leaves order retryable (PENDING)
        cancel_res = Client().get(reverse('payments:shurjopay_cancel'), {'order_id': 'NOK_UNDER_1'})
        self.assertEqual(cancel_res.status_code, 200)
        self.assertContains(cancel_res, 'You cancelled the shurjoPay checkout')
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PENDING)

        # Underpayment verification fails and marks order FAILED without unlocking course
        fail_res = Client().get(reverse('payments:shurjopay_return'), {'order_id': 'NOK_UNDER_1'})
        self.assertEqual(fail_res.status_code, 200)
        self.assertContains(fail_res, 'less than the order total')
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.FAILED)
        self.assertFalse(Enrollment.objects.filter(student=self.student, course=self.course).exists())


class PaymentSessionExpiryAndBackNavigationTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.instructor = User.objects.create_user(
            username='sess_inst',
            email='sess_inst@example.com',
            password='Password123!',
            role='instructor',
        )
        self.student = User.objects.create_user(
            username='sess_stud',
            email='sess_stud@example.com',
            password='Password123!',
            role='student',
        )
        self.category = Category.objects.create(name='Systems', slug='systems')
        self.course = Course.objects.create(
            title='Distributed Systems',
            slug='distributed-systems',
            instructor=self.instructor,
            category=self.category,
            price=Decimal('50.00'),
            status=Course.Status.PUBLISHED,
        )

    def test_payment_session_lasts_10_minutes_then_returns_404_not_found(self):
        self.client.force_login(self.student)
        checkout_url = reverse('payments:checkout', args=[self.course.slug])

        res = self.client.get(checkout_url)
        self.assertEqual(res.status_code, 200)
        self.assertIn('no-store', res['Cache-Control'])
        self.assertContains(res, 'id="paymentSessionCountdown"')
        self.assertContains(res, '10 minutes')
        self.assertContains(res, 'data-payment-checkout="true"')

        order = Order.objects.get(user=self.student, course=self.course, status=Order.Status.PENDING)
        self.assertIsNotNone(order.session_expires_at)
        self.assertGreater(order.remaining_session_seconds, 500)
        self.assertLessEqual(order.remaining_session_seconds, 600)

        # Simulate elapsed > 10 minutes
        Order.objects.filter(pk=order.pk).update(
            session_expires_at=timezone.now() - timedelta(minutes=11)
        )

        # Checkout URL, ?sid URL, /session/<order_id>/, and /process/<order_id>/ all return 404 Not Found
        expired_res = self.client.get(checkout_url)
        self.assertEqual(expired_res.status_code, 404)
        self.assertContains(expired_res, 'Payment Page Not Found', status_code=404)

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.EXPIRED)

        sid_res = self.client.get(f"{checkout_url}?sid={order.order_id}")
        self.assertEqual(sid_res.status_code, 404)

        sess_res = self.client.get(reverse('payments:payment_session', args=[order.order_id]))
        self.assertEqual(sess_res.status_code, 404)

        proc_res = self.client.post(
            reverse('payments:process_payment', args=[order.order_id]),
            {'gateway': 'mock'},
        )
        self.assertEqual(proc_res.status_code, 404)

        portal_res = self.client.get(reverse('payments:gateway_portal', args=[order.order_id, 'bkash']))
        self.assertEqual(portal_res.status_code, 404)

        # Starting fresh from a course link (?fresh=1) creates a brand-new 10-minute session
        fresh_res = self.client.get(f"{checkout_url}?fresh=1")
        self.assertEqual(fresh_res.status_code, 200)
        new_order = Order.objects.get(user=self.student, course=self.course, status=Order.Status.PENDING)
        self.assertNotEqual(new_order.order_id, order.order_id)

    def test_post_payment_back_navigation_redirects_to_home_instead_of_payment_page(self):
        self.client.force_login(self.student)
        checkout_url = reverse('payments:checkout', args=[self.course.slug])
        home_url = reverse('courses:course_list')

        self.client.get(checkout_url)
        order = Order.objects.get(user=self.student, course=self.course, status=Order.Status.PENDING)

        portal_url = reverse('payments:gateway_portal', args=[order.order_id, 'mock'])
        init_res = self.client.post(
            reverse('payments:process_payment', args=[order.order_id]),
            {'gateway': 'mock'},
        )
        self.assertRedirects(init_res, portal_url, fetch_redirect_response=False)

        pay_res = self.client.post(
            portal_url,
            {'sender_number': '01711223344', 'transaction_id': 'TRX-GUARD-1001'},
            follow=True,
        )
        self.assertEqual(pay_res.status_code, 200)
        self.assertIn('no-store', pay_res['Cache-Control'])
        self.assertContains(pay_res, 'data-post-payment="true"')
        self.assertContains(pay_res, f'data-home-url="{home_url}"')

        # Clicking Back / revisiting payment URLs redirects straight to Home page (never payment page)
        back_checkout = self.client.get(checkout_url)
        self.assertEqual(back_checkout.status_code, 302)
        self.assertEqual(back_checkout.url, home_url)
        self.assertIn('no-store', back_checkout['Cache-Control'])

        back_sid = self.client.get(f"{checkout_url}?sid={order.order_id}")
        self.assertEqual(back_sid.status_code, 302)
        self.assertEqual(back_sid.url, home_url)

        back_session = self.client.get(reverse('payments:payment_session', args=[order.order_id]))
        self.assertEqual(back_session.status_code, 302)
        self.assertEqual(back_session.url, home_url)

        back_process = self.client.get(reverse('payments:process_payment', args=[order.order_id]))
        self.assertEqual(back_process.status_code, 302)
        self.assertEqual(back_process.url, home_url)

        back_portal = self.client.get(portal_url)
        self.assertEqual(back_portal.status_code, 302)
        self.assertEqual(back_portal.url, home_url)

        # Viewing invoice later from Order History does NOT lock Back navigation
        hist_invoice = self.client.get(
            reverse('payments:order_invoice', args=[order.order_id]),
            HTTP_REFERER=reverse('payments:order_history'),
        )
        self.assertEqual(hist_invoice.status_code, 200)
        self.assertNotContains(hist_invoice, 'data-post-payment="true"')


class ManualGatewayPortalTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_user(
            username='manual_admin',
            email='manual_admin@example.com',
            password='Password123!',
            role='admin',
            is_staff=True,
            phone_number='01899887766',
        )
        self.instructor = User.objects.create_user(
            username='manual_inst',
            email='manual_inst@example.com',
            password='Password123!',
            role='instructor',
        )
        self.student = User.objects.create_user(
            username='manual_stud',
            email='manual_stud@example.com',
            password='Password123!',
            role='student',
            phone_number='01755443322',
        )
        self.category = Category.objects.create(name='Cloud', slug='cloud')
        self.course = Course.objects.create(
            title='Cloud Native Architecture',
            slug='cloud-native-architecture',
            instructor=self.instructor,
            category=self.category,
            price=Decimal('100.00'),
            status=Course.Status.PUBLISHED,
        )
        self.second_course = Course.objects.create(
            title='Kubernetes Operators',
            slug='kubernetes-operators',
            instructor=self.instructor,
            category=self.category,
            price=Decimal('60.00'),
            status=Course.Status.PUBLISHED,
        )

    def test_other_gateways_redirect_to_portal_and_show_send_money_number(self):
        self.client.force_login(self.student)
        self.client.get(reverse('payments:checkout', args=[self.course.slug]))
        order = Order.objects.get(user=self.student, course=self.course, status=Order.Status.PENDING)

        for gw in ('bkash', 'stripe', 'mock'):
            res = self.client.post(
                reverse('payments:process_payment', args=[order.order_id]),
                {'gateway': gw},
            )
            expected_portal = reverse('payments:gateway_portal', args=[order.order_id, gw])
            self.assertRedirects(res, expected_portal, fetch_redirect_response=False)

        # Fallback uses primary admin phone_number when gateway env override is empty
        portal_res = self.client.get(reverse('payments:gateway_portal', args=[order.order_id, 'bkash']))
        self.assertEqual(portal_res.status_code, 200)
        self.assertContains(portal_res, '01899887766')
        self.assertContains(portal_res, 'name="sender_number"')
        self.assertContains(portal_res, 'name="transaction_id"')
        self.assertContains(portal_res, 'id="paymentSessionCountdown"')
        self.assertContains(portal_res, '$100.00')

        # Gateway-specific setting overrides fallback Send Money number
        with override_settings(BKASH_SEND_MONEY_NUMBER='01700-112233'):
            override_res = self.client.get(reverse('payments:gateway_portal', args=[order.order_id, 'bkash']))
            self.assertEqual(override_res.status_code, 200)
            self.assertContains(override_res, '01700-112233')

    def test_manual_portal_validation_and_completion_with_duplicate_trx_guard(self):
        self.client.force_login(self.student)
        self.client.get(reverse('payments:checkout', args=[self.course.slug]))
        order = Order.objects.get(user=self.student, course=self.course, status=Order.Status.PENDING)
        portal_url = reverse('payments:gateway_portal', args=[order.order_id, 'bkash'])

        # Missing / invalid inputs stay on portal and keep order PENDING
        invalid_res = self.client.post(
            portal_url,
            {'sender_number': '12', 'transaction_id': 'x'},
        )
        self.assertEqual(invalid_res.status_code, 200)
        self.assertContains(invalid_res, 'Enter a valid sender number')
        self.assertContains(invalid_res, 'Transaction ID must be 4-100 characters')
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertFalse(Enrollment.objects.filter(student=self.student, course=self.course).exists())

        # Valid submission settles order with 90/10 split and shows details on invoice
        with override_settings(BKASH_SEND_MONEY_NUMBER='01700-998877'):
            ok_res = self.client.post(
                portal_url,
                {'sender_number': '01755443322', 'transaction_id': 'BK9988XYZ1'},
                follow=True,
            )
        self.assertEqual(ok_res.status_code, 200)
        self.assertContains(ok_res, '01755443322')
        self.assertContains(ok_res, '01700-998877')
        self.assertContains(ok_res, 'BK9988XYZ1')

        order.refresh_from_db()
        self.admin.refresh_from_db()
        self.instructor.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertEqual(order.transaction_id, 'BK9988XYZ1')
        self.assertEqual(self.admin.wallet_balance, Decimal('10.00'))
        self.assertEqual(self.instructor.wallet_balance, Decimal('90.00'))
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.course).exists())

        tx = PaymentTransaction.objects.get(order=order, gateway='bkash')
        self.assertEqual(tx.payload.get('sender_number'), '01755443322')
        self.assertEqual(tx.payload.get('send_money_number'), '01700-998877')

        # Duplicate Transaction ID cannot be reused for a second order
        self.client.get(reverse('payments:checkout', args=[self.second_course.slug]))
        second_order = Order.objects.get(
            user=self.student,
            course=self.second_course,
            status=Order.Status.PENDING,
        )
        dup_res = self.client.post(
            reverse('payments:gateway_portal', args=[second_order.order_id, 'stripe']),
            {'sender_number': '01755443322', 'transaction_id': 'bk9988xyz1'},
        )
        self.assertEqual(dup_res.status_code, 200)
        self.assertContains(dup_res, 'This Transaction ID has already been used')
        second_order.refresh_from_db()
        self.assertEqual(second_order.status, Order.Status.PENDING)
        self.assertFalse(Enrollment.objects.filter(student=self.student, course=self.second_course).exists())
