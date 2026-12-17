import re
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import EmailOTP, SecurityAuditLog
from accounts.otp_service import STEP_UP_UNTIL_SESSION_KEY, create_and_send_otp
from courses.models import Category, Course
from discussions.models import Notification
from enrollments.models import Enrollment, WithdrawalRequest
from payments.models import Order

User = get_user_model()


def _extract_otp_code(email_msg):
    match = re.search(r'\b(\d{6})\b', email_msg.body)
    assert match is not None, f"Could not find 6-digit OTP in email body: {email_msg.body}"
    return match.group(1)


class EmailOTPSystemTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.instructor = User.objects.create_user(
            username='otp_inst',
            email='otp_inst@example.com',
            password='Password123!',
            role='instructor',
        )
        self.student = User.objects.create_user(
            username='otp_stud',
            email='otp_stud@example.com',
            password='Password123!',
            role='student',
            first_name='OTP',
            last_name='Student',
        )
        self.category = Category.objects.create(name='Security', slug='security-otp')
        self.course = Course.objects.create(
            title='Application Security 101',
            slug='app-sec-101',
            instructor=self.instructor,
            category=self.category,
            price=Decimal('30.00'),
            is_free=False,
            status=Course.Status.PUBLISHED,
        )

    @override_settings(OTP_MAX_ATTEMPTS=2, OTP_RESEND_COOLDOWN_SECONDS=60)
    def test_signup_requires_otp_handles_attempts_expiry_and_resend_cooldown(self):
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(
                reverse('accounts:signup'),
                {
                    'username': 'new_otp_user',
                    'email': 'new_otp_user@example.com',
                    'first_name': 'New',
                    'last_name': 'User',
                    'role': 'student',
                    'password1': 'StrongOTP!234',
                    'password2': 'StrongOTP!234',
                },
            )
        self.assertRedirects(res, reverse('accounts:verify_otp'))
        self.assertEqual(len(mail.outbox), 1)
        first_code = _extract_otp_code(mail.outbox[0])

        user = User.objects.get(username='new_otp_user')
        self.assertFalse(user.is_email_verified)
        self.assertTrue(
            SecurityAuditLog.objects.filter(user=user, event_type=SecurityAuditLog.EventType.OTP_SENT).exists()
        )

        # Resend during 60s cooldown is throttled cleanly
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            resend_blocked = self.client.post(reverse('accounts:resend_otp'), follow=True)
        self.assertContains(resend_blocked, 'Please wait')
        self.assertEqual(len(mail.outbox), 0)

        # Wrong code increments attempts and locks after max_attempts=2
        bad1 = self.client.post(reverse('accounts:verify_otp'), {'code': '000000'})
        self.assertContains(bad1, '1 attempt(s) remaining')
        bad2 = self.client.post(reverse('accounts:verify_otp'), {'code': '000001'})
        self.assertContains(bad2, 'Maximum attempts reached')

        # Resend with cooldown disabled issues fresh working OTP; expired check works too
        with override_settings(OTP_RESEND_COOLDOWN_SECONDS=0):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse('accounts:resend_otp'))
        self.assertEqual(len(mail.outbox), 1)
        fresh_code = _extract_otp_code(mail.outbox[0])
        self.assertNotEqual(fresh_code, '')

        # Simulate expiration on fresh_code and verify rejection
        latest_otp = EmailOTP.objects.filter(user=user, purpose=EmailOTP.Purpose.SIGNUP_VERIFY, is_used=False).first()
        EmailOTP.objects.filter(pk=latest_otp.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        exp_res = self.client.post(reverse('accounts:verify_otp'), {'code': fresh_code})
        self.assertContains(exp_res, 'This OTP has expired')

        # Re-issue fresh code and verify account activation + welcome email
        mail.outbox.clear()
        with override_settings(OTP_RESEND_COOLDOWN_SECONDS=0):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse('accounts:resend_otp'))
        valid_code = _extract_otp_code(mail.outbox[0])

        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            ok_res = self.client.post(reverse('accounts:verify_otp'), {'code': valid_code})
        self.assertRedirects(ok_res, reverse('courses:course_list'))
        user.refresh_from_db()
        self.assertTrue(user.is_email_verified)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Welcome to LMS Portal', mail.outbox[0].subject)

    def test_login_2fa_otp_challenge_and_completion(self):
        self.student.two_factor_enabled = True
        self.student.save(update_fields=['two_factor_enabled'])

        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(
                reverse('accounts:login'),
                {'username': self.student.username, 'password': 'Password123!'},
            )
        self.assertRedirects(res, reverse('accounts:verify_otp'))
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual(len(mail.outbox), 1)
        code = _extract_otp_code(mail.outbox[0])

        with self.captureOnCommitCallbacks(execute=True):
            verify_res = self.client.post(reverse('accounts:verify_otp'), {'code': code})
        self.assertEqual(verify_res.status_code, 302)
        self.assertIn('_auth_user_id', self.client.session)

    def test_passwordless_email_otp_login(self):
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(
                reverse('accounts:passwordless_otp_login'),
                {'email': self.student.email},
            )
        self.assertRedirects(res, reverse('accounts:verify_otp'))
        self.assertEqual(len(mail.outbox), 1)
        code = _extract_otp_code(mail.outbox[0])

        verify_res = self.client.post(reverse('accounts:verify_otp'), {'code': code})
        self.assertEqual(verify_res.status_code, 302)
        self.assertEqual(str(self.client.session.get('_auth_user_id')), str(self.student.pk))

    def test_password_reset_via_6_digit_otp(self):
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            req_res = self.client.post(
                reverse('accounts:password_reset_otp_request'),
                {'email': self.student.email},
            )
        self.assertRedirects(req_res, reverse('accounts:verify_otp'))
        self.assertEqual(len(mail.outbox), 1)
        code = _extract_otp_code(mail.outbox[0])

        ver_res = self.client.post(reverse('accounts:verify_otp'), {'code': code})
        self.assertRedirects(ver_res, reverse('accounts:password_reset_otp_confirm'))

        confirm_res = self.client.post(
            reverse('accounts:password_reset_otp_confirm'),
            {'new_password1': 'OtpResetPass!999', 'new_password2': 'OtpResetPass!999'},
        )
        self.assertRedirects(confirm_res, reverse('accounts:password_reset_complete'))
        self.assertTrue(self.client.login(username=self.student.username, password='OtpResetPass!999'))

    def test_profile_email_change_requires_otp_while_other_updates_save_directly(self):
        self.client.force_login(self.student)

        # Updating non-email fields saves directly without OTP
        mail.outbox.clear()
        direct_res = self.client.post(
            reverse('accounts:profile'),
            {
                'first_name': 'UpdatedFirst',
                'last_name': 'Student',
                'email': self.student.email,
                'bio': 'Updated bio directly',
            },
        )
        self.assertRedirects(direct_res, reverse('accounts:profile'))
        self.student.refresh_from_db()
        self.assertEqual(self.student.first_name, 'UpdatedFirst')
        self.assertEqual(len(mail.outbox), 0)

        # Changing email preserves old email until new email OTP is verified
        with self.captureOnCommitCallbacks(execute=True):
            change_res = self.client.post(
                reverse('accounts:profile'),
                {
                    'first_name': 'UpdatedFirst',
                    'last_name': 'Student',
                    'email': 'new_verified_addr@example.com',
                },
            )
        self.assertRedirects(change_res, reverse('accounts:verify_otp'))
        self.student.refresh_from_db()
        self.assertEqual(self.student.email, 'otp_stud@example.com')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['new_verified_addr@example.com'])
        code = _extract_otp_code(mail.outbox[0])

        ok_res = self.client.post(reverse('accounts:verify_otp'), {'code': code})
        self.assertRedirects(ok_res, reverse('accounts:profile'))
        self.student.refresh_from_db()
        self.assertEqual(self.student.email, 'new_verified_addr@example.com')

    def test_toggle_two_factor_requires_otp_and_logs_audit(self):
        self.client.force_login(self.student)
        self.assertFalse(self.student.two_factor_enabled)

        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(reverse('accounts:toggle_two_factor'))
        self.assertRedirects(res, reverse('accounts:verify_otp'))
        code = _extract_otp_code(mail.outbox[0])

        verify_res = self.client.post(reverse('accounts:verify_otp'), {'code': code})
        self.assertRedirects(verify_res, reverse('accounts:profile'))
        self.student.refresh_from_db()
        self.assertTrue(self.student.two_factor_enabled)
        self.assertTrue(
            SecurityAuditLog.objects.filter(
                user=self.student,
                event_type=SecurityAuditLog.EventType.TWO_FACTOR_UPDATED,
            ).exists()
        )

    def test_step_up_otp_on_payment_and_withdrawal_when_2fa_enabled(self):
        self.student.two_factor_enabled = True
        self.student.save(update_fields=['two_factor_enabled'])
        self.client.force_login(self.student)

        self.client.get(reverse('payments:checkout', args=[self.course.slug]))
        order = Order.objects.get(user=self.student, course=self.course, status=Order.Status.PENDING)

        # First payment POST triggers ACTION_CONFIRM OTP step-up
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            pay_gate = self.client.post(
                reverse('payments:process_payment', args=[order.order_id]),
                {'gateway': 'mock'},
            )
        self.assertRedirects(pay_gate, reverse('accounts:verify_otp'))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        code = _extract_otp_code(mail.outbox[0])

        # Verify step-up OTP -> grants 10-min step-up window & returns to checkout
        verify_res = self.client.post(reverse('accounts:verify_otp'), {'code': code})
        self.assertEqual(verify_res.status_code, 302)
        self.assertIn(f"sid={order.order_id}", verify_res.url)

        # Retry payment inside 10-minute window -> succeeds without re-prompting
        with self.captureOnCommitCallbacks(execute=True):
            pay_ok = self.client.post(
                reverse('payments:process_payment', args=[order.order_id]),
                {'gateway': 'mock'},
            )
        self.assertRedirects(pay_ok, reverse('payments:order_invoice', args=[order.order_id]))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertTrue(Enrollment.objects.filter(student=self.student, course=self.course).exists())

        # Still within 10-minute step-up window -> withdrawal does not prompt again
        # Clear step-up session timer to verify unenroll also enforces step-up OTP
        sess = self.client.session
        sess.pop(STEP_UP_UNTIL_SESSION_KEY, None)
        sess.save()

        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            wdr_gate = self.client.post(
                reverse('enrollments:unenroll', args=[self.course.slug]),
                {'reason': 'Schedule change'},
            )
        self.assertRedirects(wdr_gate, reverse('accounts:verify_otp'))
        self.assertFalse(WithdrawalRequest.objects.filter(student=self.student, course=self.course).exists())

        wdr_code = _extract_otp_code(mail.outbox[0])
        self.client.post(reverse('accounts:verify_otp'), {'code': wdr_code})
        with self.captureOnCommitCallbacks(execute=True):
            wdr_ok = self.client.post(
                reverse('enrollments:unenroll', args=[self.course.slug]),
                {'reason': 'Schedule change'},
            )
        self.assertEqual(wdr_ok.status_code, 302)
        self.assertTrue(WithdrawalRequest.objects.filter(student=self.student, course=self.course).exists())

    @override_settings(EMAIL_NOTIFICATIONS_ENABLED=False)
    def test_otp_email_still_sends_when_notifications_disabled(self):
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            otp, cooldown = create_and_send_otp(
                self.student.email,
                EmailOTP.Purpose.ACTION_CONFIRM,
                user=self.student,
                force=True,
            )
        self.assertIsNotNone(otp)
        self.assertEqual(cooldown, 0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.student.email])


class AccountDeletionTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_user(
            username='del_admin',
            email='del_admin@example.com',
            password='Password123!',
            role='admin',
            is_staff=True,
        )
        self.instructor = User.objects.create_user(
            username='del_inst',
            email='del_inst@example.com',
            password='Password123!',
            role='instructor',
            first_name='Lecturer',
        )
        self.student = User.objects.create_user(
            username='del_stud',
            email='del_stud@example.com',
            password='Password123!',
            role='student',
            first_name='Student',
        )
        self.category = Category.objects.create(name='Systems', slug='systems-del')
        self.course = Course.objects.create(
            title='Operating Systems Design',
            slug='os-design-del',
            instructor=self.instructor,
            category=self.category,
            price=Decimal('25.00'),
            is_free=False,
            status=Course.Status.PUBLISHED,
        )

    def test_student_account_deletion_with_password_and_otp(self):
        Enrollment.objects.create(student=self.student, course=self.course)
        self.client.force_login(self.student)

        profile_res = self.client.get(reverse('accounts:profile'))
        self.assertEqual(profile_res.status_code, 200)
        self.assertContains(profile_res, reverse('accounts:delete_account'))

        # Wrong password & wrong DELETE word fail validation without deleting account
        bad_res = self.client.post(
            reverse('accounts:delete_account'),
            {'password': 'WrongPassword!', 'confirm_text': 'NO'},
        )
        self.assertEqual(bad_res.status_code, 200)
        self.assertContains(bad_res, 'Incorrect password')
        self.assertContains(bad_res, 'Please type DELETE')
        self.assertTrue(User.objects.filter(pk=self.student.pk).exists())

        # Valid password + DELETE sends ACCOUNT_DELETE OTP
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            otp_gate = self.client.post(
                reverse('accounts:delete_account'),
                {'password': 'Password123!', 'confirm_text': 'DELETE'},
            )
        self.assertRedirects(otp_gate, reverse('accounts:verify_otp'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.student.email])
        code = _extract_otp_code(mail.outbox[0])

        # Submit OTP -> deletes account & enrollment, logs out, writes audit log, sends final email
        student_pk = self.student.pk
        student_email = self.student.email
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            final_res = self.client.post(reverse('accounts:verify_otp'), {'code': code})
        self.assertRedirects(final_res, reverse('courses:course_list'))

        self.assertFalse(User.objects.filter(pk=student_pk).exists())
        self.assertFalse(Enrollment.objects.filter(student_id=student_pk).exists())
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertTrue(
            SecurityAuditLog.objects.filter(
                event_type=SecurityAuditLog.EventType.ACCOUNT_DELETED,
                details__deleted_user_id=student_pk,
            ).exists()
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [student_email])
        self.assertIn('Permanently Deleted', mail.outbox[0].subject)

    def test_lecturer_account_deletion_cascades_courses_and_notifies_admin(self):
        self.client.force_login(self.instructor)

        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            otp_gate = self.client.post(
                reverse('accounts:delete_account'),
                {'password': 'Password123!', 'confirm_text': 'DELETE'},
            )
        self.assertRedirects(otp_gate, reverse('accounts:verify_otp'))
        code = _extract_otp_code(mail.outbox[0])

        inst_pk = self.instructor.pk
        inst_email = self.instructor.email
        course_pk = self.course.pk
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            final_res = self.client.post(reverse('accounts:verify_otp'), {'code': code})
        self.assertRedirects(final_res, reverse('courses:course_list'))

        self.assertFalse(User.objects.filter(pk=inst_pk).exists())
        self.assertFalse(Course.objects.filter(pk=course_pk).exists())
        self.assertTrue(
            Notification.objects.filter(recipient=self.admin, title__icontains="deleted their account").exists()
        )
        recipients = {m.to[0] for m in mail.outbox}
        self.assertIn(self.admin.email, recipients)
        self.assertIn(inst_email, recipients)

    def test_pending_withdrawal_blocks_student_and_lecturer_deletion(self):
        enr = Enrollment.objects.create(student=self.student, course=self.course)
        WithdrawalRequest.objects.create(
            student=self.student,
            course=self.course,
            enrollment=enr,
            refund_amount=Decimal('25.00'),
            status=WithdrawalRequest.Status.PENDING,
        )

        for actor in (self.student, self.instructor):
            self.client.force_login(actor)
            res = self.client.post(
                reverse('accounts:delete_account'),
                {'password': 'Password123!', 'confirm_text': 'DELETE'},
                follow=True,
            )
            self.assertContains(res, 'pending withdrawal/refund requests')
            self.assertTrue(User.objects.filter(pk=actor.pk).exists())

    def test_admin_cannot_self_delete_via_delete_account_view(self):
        self.client.force_login(self.admin)

        prof_res = self.client.get(reverse('accounts:profile'))
        self.assertEqual(prof_res.status_code, 200)
        self.assertNotContains(prof_res, reverse('accounts:delete_account'))

        get_del = self.client.get(reverse('accounts:delete_account'), follow=True)
        self.assertRedirects(get_del, reverse('accounts:profile'))
        self.assertContains(get_del, 'Administrator accounts cannot be deleted')

        post_del = self.client.post(
            reverse('accounts:delete_account'),
            {'password': 'Password123!', 'confirm_text': 'DELETE'},
        )
        self.assertRedirects(post_del, reverse('accounts:profile'))
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())
