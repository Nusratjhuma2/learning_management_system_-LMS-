import re
import tempfile
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.base import ContentFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from assignments.models import Assignment, AssignmentSubmission
from courses.models import Category, Course
from discussions.models import Notification
from enrollments.models import Certificate, Enrollment
from lms_project.email_service import send_certificate_email
from payments.models import Order

User = get_user_model()


class EmailIntegrationTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.category = Category.objects.create(name='Computer Science', slug='cs-email')
        self.instructor = User.objects.create_user(
            username='email_inst',
            email='inst_email@example.com',
            password='Password123!',
            role='instructor',
        )
        self.student = User.objects.create_user(
            username='email_stud',
            email='stud_email@example.com',
            password='Password123!',
            role='student',
        )
        self.student_two = User.objects.create_user(
            username='email_stud2',
            email='stud2_email@example.com',
            password='Password123!',
            role='student',
        )
        self.paid_course = Course.objects.create(
            title='Email Integration Course',
            slug='email-integration-course',
            instructor=self.instructor,
            category=self.category,
            price=Decimal('40.00'),
            is_free=False,
            status=Course.Status.PUBLISHED,
        )
        self.free_course = Course.objects.create(
            title='Free Email Course',
            slug='free-email-course',
            instructor=self.instructor,
            category=self.category,
            price=Decimal('0.00'),
            is_free=True,
            status=Course.Status.PUBLISHED,
        )

    def test_notification_post_save_emails_recipient_on_commit(self):
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            Notification.objects.create(
                recipient=self.student,
                title='Assignment deadline extended',
                link='/courses/email-integration-course/',
            )

        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertEqual(msg.to, [self.student.email])
        self.assertIn('Assignment deadline extended', msg.subject)
        self.assertIn(settings.SITE_URL, msg.body)

    @override_settings(EMAIL_NOTIFICATIONS_ENABLED=False)
    def test_notification_does_not_send_when_disabled(self):
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            Notification.objects.create(
                recipient=self.student,
                title='Silent alert',
                link='/courses/',
            )
        self.assertEqual(len(mail.outbox), 0)

    def test_signup_sends_welcome_email(self):
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(
                reverse('accounts:signup'),
                {
                    'username': 'welcome_user',
                    'email': 'welcome_user@example.com',
                    'first_name': 'Welcome',
                    'last_name': 'Learner',
                    'role': 'student',
                    'password1': 'StrongPass!234',
                    'password2': 'StrongPass!234',
                },
            )
        self.assertRedirects(res, reverse('accounts:verify_otp'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['welcome_user@example.com'])
        match = re.search(r'\b(\d{6})\b', mail.outbox[0].body)
        self.assertIsNotNone(match)
        code = match.group(1)

        user = User.objects.get(username='welcome_user')
        self.assertFalse(user.is_email_verified)

        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            verify_res = self.client.post(reverse('accounts:verify_otp'), {'code': code})
        self.assertRedirects(verify_res, reverse('courses:course_list'))
        user.refresh_from_db()
        self.assertTrue(user.is_email_verified)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['welcome_user@example.com'])
        self.assertIn('Welcome to LMS Portal', mail.outbox[0].subject)

    def test_password_reset_full_flow(self):
        mail.outbox.clear()
        get_res = self.client.get(reverse('accounts:password_reset'))
        self.assertEqual(get_res.status_code, 200)

        post_res = self.client.post(
            reverse('accounts:password_reset'),
            {'email': self.student.email},
        )
        self.assertRedirects(post_res, reverse('accounts:password_reset_done'))
        self.assertEqual(len(mail.outbox), 1)
        reset_body = mail.outbox[0].body
        self.assertIn('/accounts/reset/', reset_body)

        match = re.search(r'https?://[^/\s]+(/accounts/reset/[^\s]+)', reset_body)
        self.assertIsNotNone(match)
        confirm_path = match.group(1)

        confirm_get = self.client.get(confirm_path, follow=True)
        self.assertEqual(confirm_get.status_code, 200)

        final_url = confirm_get.redirect_chain[-1][0] if confirm_get.redirect_chain else confirm_path
        confirm_post = self.client.post(
            final_url,
            {
                'new_password1': 'UpdatedPass!987',
                'new_password2': 'UpdatedPass!987',
            },
        )
        self.assertRedirects(confirm_post, reverse('accounts:password_reset_complete'))

        # Verify new password authenticates cleanly
        logged_in = self.client.login(username=self.student.username, password='UpdatedPass!987')
        self.assertTrue(logged_in)

    def test_mock_payment_emails_student_receipt_and_instructor_notification(self):
        mail.outbox.clear()
        self.client.force_login(self.student)
        self.client.get(reverse('payments:checkout', args=[self.paid_course.slug]))
        order = Order.objects.get(user=self.student, course=self.paid_course, status=Order.Status.PENDING)

        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(
                reverse('payments:process_payment', args=[order.order_id]),
                {'gateway': 'mock'},
            )
        self.assertEqual(res.status_code, 302)

        student_msgs = [m for m in mail.outbox if m.to == [self.student.email]]
        instructor_msgs = [m for m in mail.outbox if m.to == [self.instructor.email]]
        self.assertEqual(len(student_msgs), 1)
        self.assertIn('Payment Receipt', student_msgs[0].subject)
        self.assertIn(self.paid_course.title, student_msgs[0].subject)
        self.assertEqual(len(instructor_msgs), 1)
        self.assertIn(self.paid_course.title, instructor_msgs[0].subject)

    def test_free_enrollment_emails_student_and_instructor(self):
        mail.outbox.clear()
        self.client.force_login(self.student)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.get(reverse('enrollments:enroll', args=[self.free_course.slug]))
        self.assertEqual(res.status_code, 302)

        student_msgs = [m for m in mail.outbox if m.to == [self.student.email]]
        instructor_msgs = [m for m in mail.outbox if m.to == [self.instructor.email]]
        self.assertEqual(len(student_msgs), 1)
        self.assertIn('Enrollment Confirmed', student_msgs[0].subject)
        self.assertEqual(len(instructor_msgs), 1)

    def test_announcement_emails_each_student_individually(self):
        Enrollment.objects.create(student=self.student, course=self.paid_course)
        Enrollment.objects.create(student=self.student_two, course=self.paid_course)

        mail.outbox.clear()
        self.client.force_login(self.instructor)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(
                reverse('discussions:create_announcement', args=[self.paid_course.slug]),
                {
                    'title': 'Live Session Tomorrow',
                    'content': 'Join us at 8 PM.',
                },
            )
        self.assertEqual(res.status_code, 302)
        self.assertEqual(len(mail.outbox), 2)
        for msg in mail.outbox:
            self.assertEqual(len(msg.to), 1)
        recipients = {m.to[0] for m in mail.outbox}
        self.assertEqual(recipients, {self.student.email, self.student_two.email})

    def test_assignment_grading_emails_student_via_notification(self):
        Enrollment.objects.create(student=self.student, course=self.paid_course)
        assignment = Assignment.objects.create(
            course=self.paid_course,
            title='REST API Lab',
            description='Build endpoints.',
            max_score=100,
        )
        Assignment.objects.create(
            course=self.paid_course,
            title='Second Module Project',
            description='Keep course < 100% complete during grading test.',
            max_score=100,
        )
        submission = AssignmentSubmission.objects.create(
            assignment=assignment,
            student=self.student,
            submission_text='Done',
        )

        mail.outbox.clear()
        self.client.force_login(self.instructor)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(
                reverse('assignments:grade_submission', args=[submission.pk]),
                {'score': 95, 'feedback': 'Great work!'},
            )
        self.assertEqual(res.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.student.email])
        self.assertIn('REST API Lab', mail.outbox[0].subject)
        self.assertIn('95', mail.outbox[0].subject)

    def test_certificate_email_attaches_pdf_when_present(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with override_settings(MEDIA_ROOT=tmpdir):
                enrollment = Enrollment.objects.create(student=self.student, course=self.paid_course)
                cert = Certificate.objects.create(enrollment=enrollment)
                cert.pdf_file.save('cert_test.pdf', ContentFile(b'%PDF-1.4 sample'), save=True)

                mail.outbox.clear()
                sent = send_certificate_email(cert)
                self.assertTrue(sent)
                self.assertEqual(len(mail.outbox), 1)
                self.assertEqual(mail.outbox[0].to, [self.student.email])
                self.assertEqual(len(mail.outbox[0].attachments), 1)
                self.assertEqual(mail.outbox[0].attachments[0][2], 'application/pdf')

    def test_email_backend_configured_for_smtp_or_locmem(self):
        self.assertTrue('smtp' in settings.EMAIL_BACKEND or 'locmem' in settings.EMAIL_BACKEND)
