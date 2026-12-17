import secrets
import time
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect
from django.utils import timezone

from lms_project.email_service import send_on_commit, send_otp_email
from .models import EmailOTP, SecurityAuditLog
from .signals import get_client_ip

PENDING_OTP_SESSION_KEY = 'lms_pending_otp'
STEP_UP_UNTIL_SESSION_KEY = 'lms_otp_step_up_until'
PASSWORD_RESET_OTP_SESSION_KEY = 'lms_password_reset_otp_user_id'


def generate_otp_code():
    """Return a cryptographically random 6-digit numeric OTP string."""
    return f"{secrets.randbelow(10 ** 6):06d}"


def mask_email(email):
    """Return a partially masked email address for safe UI display."""
    raw = (email or '').strip()
    if '@' not in raw:
        return raw
    local, domain = raw.split('@', 1)
    if len(local) <= 2:
        masked_local = local[0] + '*' * max(1, len(local) - 1)
    else:
        masked_local = f"{local[:2]}{'*' * min(5, len(local) - 3)}{local[-1]}"
    return f"{masked_local}@{domain}"


def _audit_otp_event(event_type, user=None, request=None, details=None):
    user_agent = ''
    if request is not None:
        user_agent = (request.META.get('HTTP_USER_AGENT') or '')[:500]
    SecurityAuditLog.objects.create(
        user=user,
        event_type=event_type,
        ip_address=get_client_ip(request),
        user_agent=user_agent,
        details=details or {},
    )


def create_and_send_otp(email, purpose, user=None, request=None, force=False):
    """
    Create a hashed 6-digit EmailOTP and queue delivery on commit.
    Returns (otp_instance, cooldown_remaining_seconds). If throttled, otp_instance is None.
    """
    norm_email = (email or '').strip().lower()
    cooldown_secs = max(0, int(getattr(settings, 'OTP_RESEND_COOLDOWN_SECONDS', 60) or 0))
    if not force and cooldown_secs > 0:
        latest = (
            EmailOTP.objects.filter(email__iexact=norm_email, purpose=purpose, is_used=False)
            .order_by('-created_at')
            .first()
        )
        if latest and not latest.is_expired:
            elapsed = (timezone.now() - latest.created_at).total_seconds()
            if elapsed < cooldown_secs:
                return None, max(1, int(cooldown_secs - elapsed))

    EmailOTP.objects.filter(email__iexact=norm_email, purpose=purpose, is_used=False).update(is_used=True)

    expiry_secs = max(60, int(getattr(settings, 'OTP_EXPIRY_SECONDS', 600) or 600))
    max_attempts = max(1, int(getattr(settings, 'OTP_MAX_ATTEMPTS', 5) or 5))
    raw_code = generate_otp_code()

    otp = EmailOTP(
        user=user,
        email=norm_email,
        purpose=purpose,
        max_attempts=max_attempts,
        expires_at=timezone.now() + timedelta(seconds=expiry_secs),
        ip_address=get_client_ip(request),
    )
    otp.set_code(raw_code)
    otp.save()

    _audit_otp_event(
        SecurityAuditLog.EventType.OTP_SENT,
        user=user,
        request=request,
        details={'purpose': purpose, 'email': norm_email},
    )
    send_on_commit(
        send_otp_email,
        norm_email,
        raw_code,
        otp.get_purpose_display(),
        max(1, expiry_secs // 60),
        user=user,
    )
    return otp, 0


def verify_otp(email, purpose, raw_code, user=None, request=None):
    """
    Validate a submitted 6-digit OTP code against the latest active EmailOTP.
    Returns (is_valid, error_message, otp_instance).
    """
    norm_email = (email or '').strip().lower()
    qs = EmailOTP.objects.filter(email__iexact=norm_email, purpose=purpose, is_used=False)
    if user is not None:
        qs = qs.filter(user=user)
    otp = qs.order_by('-created_at').first()

    if otp is None:
        return False, "No active OTP found. Please request a new code.", None

    audit_user = user or otp.user

    if otp.is_expired:
        otp.is_used = True
        otp.save(update_fields=['is_used'])
        _audit_otp_event(
            SecurityAuditLog.EventType.OTP_FAILED,
            user=audit_user,
            request=request,
            details={'purpose': purpose, 'reason': 'expired'},
        )
        return False, "This OTP has expired. Please request a new code.", otp

    if otp.is_locked:
        otp.is_used = True
        otp.save(update_fields=['is_used'])
        _audit_otp_event(
            SecurityAuditLog.EventType.OTP_FAILED,
            user=audit_user,
            request=request,
            details={'purpose': purpose, 'reason': 'locked'},
        )
        return False, "Too many failed attempts. Please request a new OTP.", otp

    if otp.check_code(raw_code):
        otp.is_used = True
        otp.save(update_fields=['is_used'])
        _audit_otp_event(
            SecurityAuditLog.EventType.OTP_VERIFIED,
            user=audit_user,
            request=request,
            details={'purpose': purpose},
        )
        return True, "", otp

    otp.attempts += 1
    update_fields = ['attempts']
    if otp.attempts >= otp.max_attempts:
        otp.is_used = True
        update_fields.append('is_used')
    otp.save(update_fields=update_fields)

    _audit_otp_event(
        SecurityAuditLog.EventType.OTP_FAILED,
        user=audit_user,
        request=request,
        details={'purpose': purpose, 'reason': 'mismatch', 'attempts': otp.attempts},
    )
    remaining = max(0, otp.max_attempts - otp.attempts)
    if remaining == 0:
        return False, "Invalid OTP code. Maximum attempts reached; please request a new code.", otp
    return False, f"Invalid OTP code. {remaining} attempt(s) remaining.", otp


def store_pending_otp(request, *, email, purpose, user_id=None, next_url='', action_label='', extra=None):
    """Store active OTP challenge context in the Django session."""
    request.session[PENDING_OTP_SESSION_KEY] = {
        'email': (email or '').strip().lower(),
        'purpose': purpose,
        'user_id': user_id,
        'next_url': next_url or '',
        'action_label': action_label or '',
        'extra': extra or {},
    }


def get_pending_otp(request):
    return request.session.get(PENDING_OTP_SESSION_KEY)


def clear_pending_otp(request):
    request.session.pop(PENDING_OTP_SESSION_KEY, None)


def has_valid_step_up_otp(request):
    until = float(request.session.get(STEP_UP_UNTIL_SESSION_KEY, 0) or 0)
    return until > time.time()


def mark_step_up_otp_verified(request):
    window = max(60, int(getattr(settings, 'OTP_STEP_UP_WINDOW_SECONDS', 600) or 600))
    request.session[STEP_UP_UNTIL_SESSION_KEY] = time.time() + window


def requires_step_up_otp(user):
    return bool(
        user
        and user.is_authenticated
        and getattr(user, 'email', '')
        and (
            getattr(user, 'two_factor_enabled', False)
            or getattr(settings, 'OTP_FORCE_STEP_UP_FINANCIAL', False)
        )
    )


def require_step_up_otp_redirect(request, *, action_label, next_url):
    """
    Require a fresh 10-minute step-up OTP confirmation before executing sensitive
    financial actions when 2FA or forced step-up OTP is enabled.
    Returns an HttpResponseRedirect to accounts:verify_otp if verification is needed, else None.
    """
    if not requires_step_up_otp(request.user) or has_valid_step_up_otp(request):
        return None

    _, cooldown = create_and_send_otp(
        request.user.email,
        EmailOTP.Purpose.ACTION_CONFIRM,
        user=request.user,
        request=request,
        force=False,
    )
    store_pending_otp(
        request,
        email=request.user.email,
        purpose=EmailOTP.Purpose.ACTION_CONFIRM,
        user_id=request.user.pk,
        next_url=next_url,
        action_label=action_label,
    )
    if cooldown:
        messages.info(
            request,
            f"Please enter the 6-digit OTP sent to {mask_email(request.user.email)} to confirm: {action_label}.",
        )
    else:
        messages.info(
            request,
            f"A 6-digit security OTP has been sent to {mask_email(request.user.email)} to confirm: {action_label}.",
        )
    return redirect('accounts:verify_otp')
