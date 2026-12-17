import logging
import os
import threading

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)


def absolute_url(path_or_url):
    """Build an absolute URL using SITE_URL when given a relative path."""
    base = str(getattr(settings, 'SITE_URL', 'http://127.0.0.1:8000')).rstrip('/')
    raw = (path_or_url or '').strip()
    if not raw:
        return f"{base}/"
    if raw.startswith('http://') or raw.startswith('https://'):
        return raw
    if not raw.startswith('/'):
        raw = f"/{raw}"
    return f"{base}{raw}"


def _should_send():
    return bool(getattr(settings, 'EMAIL_NOTIFICATIONS_ENABLED', True))


def _send_message_sync(message):
    try:
        message.send(fail_silently=False)
    except Exception:
        logger.exception("Failed sending email '%s' to %s", message.subject, message.to)


def _dispatch(message):
    backend = str(getattr(settings, 'EMAIL_BACKEND', '') or '')
    async_enabled = bool(getattr(settings, 'EMAIL_ASYNC', True))
    if async_enabled and 'locmem' not in backend:
        thread = threading.Thread(
            target=_send_message_sync,
            args=(message,),
            name='lms-email-dispatch',
            daemon=True,
        )
        thread.start()
        return
    _send_message_sync(message)


def send_templated_email(
    subject,
    recipients,
    template_name,
    context=None,
    attachments=None,
    reply_to=None,
    bypass_notification_toggle=False,
):
    """
    Render text & HTML email templates and dispatch safely.
    Returns True if dispatched, False if skipped or failed.
    """
    if not bypass_notification_toggle and not _should_send():
        return False

    seen = set()
    clean_recipients = []
    for addr in recipients or ():
        email = str(addr or '').strip()
        if email and email.lower() not in seen:
            seen.add(email.lower())
            clean_recipients.append(email)

    if not clean_recipients:
        return False

    try:
        base_context = {
            'site_url': str(getattr(settings, 'SITE_URL', 'http://127.0.0.1:8000')).rstrip('/'),
            'site_name': 'LMS Portal',
            'support_email': getattr(settings, 'EMAIL_HOST_USER', ''),
            'current_year': timezone.now().year,
        }
        if context:
            base_context.update(context)

        text_body = render_to_string(f'emails/{template_name}.txt', base_context)
        html_body = render_to_string(f'emails/{template_name}.html', base_context)

        prefix = str(getattr(settings, 'EMAIL_SUBJECT_PREFIX', '[LMS Portal] '))
        clean_subject = ' '.join(str(subject or 'Notification').splitlines()).strip()
        full_subject = f"{prefix}{clean_subject}"[:200]

        msg = EmailMultiAlternatives(
            subject=full_subject,
            body=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=clean_recipients,
            reply_to=reply_to,
        )
        msg.attach_alternative(html_body, 'text/html')

        for item in attachments or ():
            if not item or len(item) != 3:
                continue
            filename, content_bytes, mimetype = item
            msg.attach(filename, content_bytes, mimetype)

        _dispatch(msg)
        return True
    except Exception:
        logger.exception("Error preparing/dispatching '%s' email to %s", template_name, clean_recipients)
        return False


def send_on_commit(func, *args, **kwargs):
    """Schedule an email-sending callable to execute after the DB transaction commits."""
    transaction.on_commit(lambda: func(*args, **kwargs))


def send_notification_email(notification):
    """Email an individual in-app Notification to its recipient."""
    recipient = getattr(notification, 'recipient', None)
    if not recipient or not recipient.email or not recipient.is_active:
        return False

    action_url = absolute_url(notification.link or '/discussions/notifications/')
    notifications_url = absolute_url(reverse('discussions:notifications_list'))
    return send_templated_email(
        subject=notification.title[:150],
        recipients=[recipient.email],
        template_name='notification',
        context={
            'recipient': recipient,
            'title': notification.title,
            'action_url': action_url,
            'notifications_url': notifications_url,
        },
    )


def send_welcome_email(user):
    """Send welcome email after a new user signs up."""
    if not user or not user.email or not user.is_active:
        return False

    role_display = user.get_role_display() if hasattr(user, 'get_role_display') else getattr(user, 'role', '')
    return send_templated_email(
        subject=f"Welcome to LMS Portal, {user.first_name or user.username}!",
        recipients=[user.email],
        template_name='welcome',
        context={
            'user': user,
            'role_display': role_display,
            'courses_url': absolute_url(reverse('courses:course_list')),
            'dashboard_url': absolute_url(reverse('dashboard:index')),
            'login_url': absolute_url(reverse('accounts:login')),
        },
    )


def send_purchase_receipt_email(order):
    """Send official course payment receipt email to the student."""
    student = getattr(order, 'user', None)
    course = getattr(order, 'course', None)
    if not student or not student.email or not student.is_active or not course:
        return False

    latest_tx = order.transactions.order_by('-created_at').first()
    gateway = latest_tx.get_gateway_display() if latest_tx else '—'
    return send_templated_email(
        subject=f"Payment Receipt: {course.title} ({order.order_id})",
        recipients=[student.email],
        template_name='purchase_receipt',
        context={
            'order': order,
            'course': course,
            'student': student,
            'gateway': gateway,
            'invoice_url': absolute_url(reverse('payments:order_invoice', args=[order.order_id])),
            'course_url': absolute_url(reverse('courses:course_detail', args=[course.slug])),
        },
    )


def send_enrollment_confirmation_email(student, course):
    """Send free-course enrollment confirmation email to the student."""
    if not student or not student.email or not student.is_active or not course:
        return False

    return send_templated_email(
        subject=f"Enrollment Confirmed: {course.title}",
        recipients=[student.email],
        template_name='enrollment_confirmation',
        context={
            'student': student,
            'course': course,
            'course_url': absolute_url(reverse('courses:course_detail', args=[course.slug])),
            'my_courses_url': absolute_url(reverse('enrollments:my_courses')),
        },
    )


def send_certificate_email(certificate):
    """Email course completion certificate (with PDF attachment if available) to student."""
    enrollment = getattr(certificate, 'enrollment', None)
    student = getattr(enrollment, 'student', None)
    course = getattr(enrollment, 'course', None)
    if not student or not student.email or not student.is_active or not course:
        return False

    attachments = []
    if getattr(certificate, 'pdf_file', None):
        try:
            pdf_path = certificate.pdf_file.path
            if pdf_path and os.path.exists(pdf_path):
                with open(pdf_path, 'rb') as f:
                    attachments.append((os.path.basename(certificate.pdf_file.name), f.read(), 'application/pdf'))
        except (ValueError, OSError, NotImplementedError):
            logger.warning("Could not attach local PDF for certificate %s", getattr(certificate, 'pk', None))

    return send_templated_email(
        subject=f"Certificate Issued: {course.title}",
        recipients=[student.email],
        template_name='certificate_issued',
        context={
            'certificate': certificate,
            'course': course,
            'student': student,
            'certificate_uid': getattr(certificate, 'certificate_uid', ''),
            'certificate_id': getattr(certificate, 'certificate_id', ''),
            'my_certificates_url': absolute_url(reverse('enrollments:my_certificates')),
        },
        attachments=attachments or None,
    )


def send_announcement_email(announcement, recipients_qs_or_list):
    """Send a separate course announcement email to each enrolled student for privacy."""
    course = getattr(announcement, 'course', None)
    if not announcement or not course:
        return False

    course_url = absolute_url(reverse('courses:course_detail', args=[course.slug]))
    any_sent = False
    for recipient in recipients_qs_or_list or ():
        if not recipient or not getattr(recipient, 'email', '') or not getattr(recipient, 'is_active', True):
            continue
        sent = send_templated_email(
            subject=f"Announcement ({course.title}): {announcement.title}"[:150],
            recipients=[recipient.email],
            template_name='course_announcement',
            context={
                'announcement': announcement,
                'course': course,
                'recipient': recipient,
                'course_url': course_url,
            },
        )
        any_sent = any_sent or sent
    return any_sent


def send_otp_email(email, code, purpose_label, expiry_minutes=10, user=None):
    """Send a 6-digit security/verification OTP email regardless of notification toggle."""
    if not email or not code:
        return False
    recipient_name = (user.first_name or user.username) if user else email
    return send_templated_email(
        subject=f"Your Verification Code ({code}) - {purpose_label}",
        recipients=[email],
        template_name='otp_code',
        context={
            'code': code,
            'purpose_label': purpose_label,
            'expiry_minutes': expiry_minutes,
            'recipient_name': recipient_name,
        },
        bypass_notification_toggle=True,
    )


def send_account_deleted_email(email, recipient_name, role_display):
    """Send final confirmation email after a student or lecturer account is deleted."""
    if not email:
        return False
    return send_templated_email(
        subject="Account Permanently Deleted - LMS Portal",
        recipients=[email],
        template_name='account_deleted',
        context={
            'recipient_name': recipient_name,
            'role_display': role_display,
        },
        bypass_notification_toggle=True,
    )
