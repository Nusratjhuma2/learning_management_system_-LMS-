from decimal import Decimal
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.contrib.sessions.models import Session
from django.db import IntegrityError, models, transaction
from django.db.models import Avg, Count, Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from courses.models import Course, CourseReview
from discussions.models import Notification
from enrollments.models import Certificate, Enrollment, WithdrawalRequest
from lms_project.email_service import send_account_deleted_email, send_on_commit, send_welcome_email
from payments.models import Order
from payments.services.orders import get_all_admin_accounts
from .forms import AccountDeleteForm, EmailOnlyForm, OTPSetPasswordForm, OTPVerifyForm, ProfileUpdateForm, SignUpForm
from .models import ActiveUserSession, EmailOTP, SecurityAuditLog, User
from .otp_service import (
    PASSWORD_RESET_OTP_SESSION_KEY,
    clear_pending_otp,
    create_and_send_otp,
    get_pending_otp,
    has_valid_step_up_otp,
    mark_step_up_otp_verified,
    mask_email,
    store_pending_otp,
    verify_otp,
)
from .permissions import is_admin_user, is_instructor_user, is_student_user
from .signals import get_client_ip


def _safe_redirect_url(request, url, fallback_name='courses:course_list'):
    if url and url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()}):
        return redirect(url)
    return redirect(fallback_name)


def signup_view(request):
    """Handle user registration and send mandatory 6-digit email verification OTP."""
    if request.user.is_authenticated:
        return redirect('courses:course_list')

    if request.method == 'POST':
        form = SignUpForm(request.POST)
        if form.is_valid():
            try:
                user = form.save(commit=False)
                user.is_email_verified = False
                user.save()
                create_and_send_otp(
                    user.email,
                    EmailOTP.Purpose.SIGNUP_VERIFY,
                    user=user,
                    request=request,
                    force=True,
                )
                store_pending_otp(
                    request,
                    email=user.email,
                    purpose=EmailOTP.Purpose.SIGNUP_VERIFY,
                    user_id=user.pk,
                    next_url=reverse('courses:course_list'),
                    action_label='Verify your email to activate your new LMS account',
                )
                messages.info(
                    request,
                    f"We sent a 6-digit verification code to {mask_email(user.email)}. Enter it below to activate your account.",
                )
                return redirect('accounts:verify_otp')
            except IntegrityError:
                form.add_error('username', 'A user with this username already exists. Please choose another username.')
    else:
        form = SignUpForm()
    return render(request, 'accounts/signup.html', {'form': form})


class OTPLoginView(LoginView):
    """Standard password login with unverified-email and optional 2FA OTP enforcement."""

    template_name = 'accounts/login.html'

    def form_valid(self, form):
        user = form.get_user()
        next_url = self.get_success_url()

        if not user.is_email_verified and user.email:
            create_and_send_otp(
                user.email,
                EmailOTP.Purpose.SIGNUP_VERIFY,
                user=user,
                request=self.request,
                force=True,
            )
            store_pending_otp(
                self.request,
                email=user.email,
                purpose=EmailOTP.Purpose.SIGNUP_VERIFY,
                user_id=user.pk,
                next_url=next_url,
                action_label='Verify your email address before signing in',
            )
            messages.info(
                self.request,
                f"Please verify your email first. A 6-digit OTP was sent to {mask_email(user.email)}.",
            )
            return redirect('accounts:verify_otp')

        if user.two_factor_enabled and user.email:
            create_and_send_otp(
                user.email,
                EmailOTP.Purpose.LOGIN_2FA,
                user=user,
                request=self.request,
                force=True,
            )
            store_pending_otp(
                self.request,
                email=user.email,
                purpose=EmailOTP.Purpose.LOGIN_2FA,
                user_id=user.pk,
                next_url=next_url,
                action_label='Two-Factor Login Verification',
            )
            messages.info(
                self.request,
                f"Two-Factor Security: Enter the 6-digit OTP sent to {mask_email(user.email)}.",
            )
            return redirect('accounts:verify_otp')

        return super().form_valid(form)


def passwordless_otp_login(request):
    """Sign in directly via a 6-digit Email OTP sent to the user's email address."""
    if request.user.is_authenticated:
        return redirect('dashboard:index')

    if request.method == 'POST':
        form = EmailOnlyForm(request.POST)
        if form.is_valid():
            email = form.cleaned_data['email'].strip().lower()
            user = User.objects.filter(email__iexact=email, is_active=True).first()
            if not user:
                form.add_error('email', "No active account found with that email address.")
            else:
                create_and_send_otp(
                    user.email,
                    EmailOTP.Purpose.PASSWORDLESS_LOGIN,
                    user=user,
                    request=request,
                    force=True,
                )
                store_pending_otp(
                    request,
                    email=user.email,
                    purpose=EmailOTP.Purpose.PASSWORDLESS_LOGIN,
                    user_id=user.pk,
                    next_url=reverse('dashboard:index'),
                    action_label='Sign in with Email OTP',
                )
                messages.info(
                    request,
                    f"A 6-digit login code has been sent to {mask_email(user.email)}.",
                )
                return redirect('accounts:verify_otp')
    else:
        form = EmailOnlyForm()
    return render(request, 'accounts/passwordless_login.html', {'form': form})


def password_reset_otp_request(request):
    """Request a 6-digit Email OTP for resetting a forgotten password."""
    if request.method == 'POST':
        form = EmailOnlyForm(request.POST)
        if form.is_valid():
            email = form.cleaned_data['email'].strip().lower()
            user = User.objects.filter(email__iexact=email, is_active=True).first()
            eligible = bool(user and user.has_usable_password())
            if eligible:
                create_and_send_otp(
                    user.email,
                    EmailOTP.Purpose.PASSWORD_RESET,
                    user=user,
                    request=request,
                    force=True,
                )
            store_pending_otp(
                request,
                email=email,
                purpose=EmailOTP.Purpose.PASSWORD_RESET,
                user_id=user.pk if eligible else None,
                action_label='Verify OTP to reset your password',
            )
            messages.info(
                request,
                f"If an account exists for {mask_email(email)}, a 6-digit reset OTP has been sent.",
            )
            return redirect('accounts:verify_otp')
    else:
        form = EmailOnlyForm()
    return render(request, 'accounts/password_reset_otp_request.html', {'form': form})


def password_reset_otp_confirm(request):
    """Set a new password after verifying a PASSWORD_RESET OTP."""
    uid = request.session.get(PASSWORD_RESET_OTP_SESSION_KEY)
    user = User.objects.filter(pk=uid, is_active=True).first() if uid else None
    if not user:
        messages.error(request, "Your OTP password reset session is missing or expired. Please request a new OTP.")
        return redirect('accounts:password_reset_otp_request')

    if request.method == 'POST':
        form = OTPSetPasswordForm(user, request.POST)
        if form.is_valid():
            form.save()
            request.session.pop(PASSWORD_RESET_OTP_SESSION_KEY, None)
            messages.success(request, "Your password has been updated. You can now sign in.")
            return redirect('accounts:password_reset_complete')
    else:
        form = OTPSetPasswordForm(user)
    return render(request, 'accounts/password_reset_otp_confirm.html', {'form': form})


def verify_otp_view(request):
    """Unified 6-digit OTP verification endpoint for auth, profile, and step-up flows."""
    pending = get_pending_otp(request)
    if not pending:
        messages.info(request, "No pending OTP verification found.")
        return redirect('accounts:login')

    target_user = User.objects.filter(pk=pending.get('user_id')).first() if pending.get('user_id') else None
    purpose = pending.get('purpose') or ''

    if request.method == 'POST':
        form = OTPVerifyForm(request.POST)
        if form.is_valid():
            ok, err, _ = verify_otp(
                pending['email'],
                purpose,
                form.cleaned_data['code'],
                user=target_user,
                request=request,
            )
            if not ok:
                form.add_error('code', err)
            else:
                next_url = pending.get('next_url') or ''
                extra = pending.get('extra') or {}

                if purpose == EmailOTP.Purpose.SIGNUP_VERIFY:
                    if not target_user:
                        clear_pending_otp(request)
                        return redirect('accounts:login')
                    target_user.is_email_verified = True
                    target_user.save(update_fields=['is_email_verified'])
                    clear_pending_otp(request)
                    login(request, target_user, backend='django.contrib.auth.backends.ModelBackend')
                    send_on_commit(send_welcome_email, target_user)
                    messages.success(
                        request,
                        f"Email verified! Welcome to LMS Portal, {target_user.first_name or target_user.username}.",
                    )
                    return _safe_redirect_url(request, next_url, 'courses:course_list')

                if purpose in (EmailOTP.Purpose.LOGIN_2FA, EmailOTP.Purpose.PASSWORDLESS_LOGIN):
                    if not target_user or not target_user.is_active:
                        clear_pending_otp(request)
                        messages.error(request, "Account is inactive or unavailable.")
                        return redirect('accounts:login')
                    if not target_user.is_email_verified:
                        target_user.is_email_verified = True
                        target_user.save(update_fields=['is_email_verified'])
                    clear_pending_otp(request)
                    login(request, target_user, backend='django.contrib.auth.backends.ModelBackend')
                    messages.success(request, "OTP verified. Signed in successfully.")
                    return _safe_redirect_url(request, next_url, 'dashboard:index')

                if purpose == EmailOTP.Purpose.PASSWORD_RESET:
                    if not target_user:
                        clear_pending_otp(request)
                        return redirect('accounts:password_reset_otp_request')
                    clear_pending_otp(request)
                    request.session[PASSWORD_RESET_OTP_SESSION_KEY] = target_user.pk
                    messages.success(request, "OTP verified. Please choose your new password.")
                    return redirect('accounts:password_reset_otp_confirm')

                if purpose == EmailOTP.Purpose.EMAIL_CHANGE:
                    if not (request.user.is_authenticated and target_user and request.user.pk == target_user.pk):
                        clear_pending_otp(request)
                        messages.error(request, "Please sign in to confirm email address changes.")
                        return redirect('accounts:login')
                    new_email = pending['email']
                    if User.objects.filter(email__iexact=new_email).exclude(pk=request.user.pk).exists():
                        clear_pending_otp(request)
                        messages.error(request, "That email address is already used by another account.")
                        return redirect('accounts:profile')
                    request.user.email = new_email
                    request.user.is_email_verified = True
                    request.user.save(update_fields=['email', 'is_email_verified'])
                    clear_pending_otp(request)
                    messages.success(request, f"Your email address has been verified and updated to {new_email}.")
                    return redirect('accounts:profile')

                if purpose == EmailOTP.Purpose.ACTION_CONFIRM:
                    if not (request.user.is_authenticated and target_user and request.user.pk == target_user.pk):
                        clear_pending_otp(request)
                        messages.error(request, "Please sign in to complete this security verification.")
                        return redirect('accounts:login')
                    mark_step_up_otp_verified(request)
                    if 'toggle_2fa' in extra:
                        target_state = bool(extra['toggle_2fa'])
                        request.user.two_factor_enabled = target_state
                        request.user.save(update_fields=['two_factor_enabled'])
                        SecurityAuditLog.objects.create(
                            user=request.user,
                            event_type=SecurityAuditLog.EventType.TWO_FACTOR_UPDATED,
                            ip_address=get_client_ip(request),
                            user_agent=(request.META.get('HTTP_USER_AGENT') or '')[:500],
                            details={'two_factor_enabled': target_state},
                        )
                        clear_pending_otp(request)
                        state_label = "enabled" if target_state else "disabled"
                        messages.success(request, f"Two-Factor Email OTP has been {state_label}.")
                        return redirect('accounts:profile')

                    clear_pending_otp(request)
                    messages.success(
                        request,
                        "Security verification confirmed (valid for 10 minutes). You may now complete your action.",
                    )
                    return _safe_redirect_url(request, next_url, 'dashboard:index')

                if purpose == EmailOTP.Purpose.ACCOUNT_DELETE:
                    if not (request.user.is_authenticated and target_user and request.user.pk == target_user.pk):
                        clear_pending_otp(request)
                        messages.error(request, "Please sign in to confirm account deletion.")
                        return redirect('accounts:login')
                    if is_admin_user(request.user) or _get_blocking_withdrawals_count(request.user) > 0:
                        clear_pending_otp(request)
                        messages.error(
                            request,
                            "Account deletion cannot proceed while an administrator restriction or pending withdrawal exists.",
                        )
                        return redirect('accounts:profile')
                    deleted_email, _ = _execute_account_deletion(request, request.user)
                    if deleted_email:
                        messages.success(
                            request,
                            f"Your account has been permanently deleted. A confirmation email has been sent to {deleted_email}.",
                        )
                    else:
                        messages.success(request, "Your account has been permanently deleted.")
                    return redirect('courses:course_list')
    else:
        form = OTPVerifyForm()

    purpose_label = dict(EmailOTP.Purpose.choices).get(purpose, 'Verification')
    return render(request, 'accounts/otp_verify.html', {
        'form': form,
        'masked_email': mask_email(pending.get('email', '')),
        'purpose': purpose,
        'purpose_label': purpose_label,
        'action_label': pending.get('action_label') or purpose_label,
        'expiry_minutes': max(1, int(getattr(settings, 'OTP_EXPIRY_SECONDS', 600)) // 60),
    })


@require_POST
def resend_otp_view(request):
    """Re-send a 6-digit OTP code respecting the resend cooldown."""
    pending = get_pending_otp(request)
    if not pending:
        messages.info(request, "No active OTP verification session found.")
        return redirect('accounts:login')

    target_user = User.objects.filter(pk=pending.get('user_id')).first() if pending.get('user_id') else None
    _, cooldown = create_and_send_otp(
        pending['email'],
        pending['purpose'],
        user=target_user,
        request=request,
        force=False,
    )
    if cooldown:
        messages.warning(request, f"Please wait {cooldown} second(s) before requesting another OTP.")
    else:
        messages.success(request, f"A new 6-digit OTP has been sent to {mask_email(pending['email'])}.")
    return redirect('accounts:verify_otp')


@login_required
@require_POST
def toggle_two_factor(request):
    """Enable or disable Two-Factor Email OTP after verifying an ACTION_CONFIRM OTP."""
    if not request.user.email:
        messages.error(request, "Please add an email address to your profile before enabling Two-Factor OTP.")
        return redirect('accounts:profile')

    target_state = not request.user.two_factor_enabled
    create_and_send_otp(
        request.user.email,
        EmailOTP.Purpose.ACTION_CONFIRM,
        user=request.user,
        request=request,
        force=True,
    )
    store_pending_otp(
        request,
        email=request.user.email,
        purpose=EmailOTP.Purpose.ACTION_CONFIRM,
        user_id=request.user.pk,
        next_url=reverse('accounts:profile'),
        action_label=f"{'Enable' if target_state else 'Disable'} Two-Factor Email OTP",
        extra={'toggle_2fa': target_state},
    )
    messages.info(
        request,
        f"Enter the 6-digit OTP sent to {mask_email(request.user.email)} to confirm this security change.",
    )
    return redirect('accounts:verify_otp')


@login_required
@require_POST
def verify_email_now(request):
    """Allow an authenticated user with an unverified email to request verification OTP."""
    if request.user.is_email_verified:
        messages.info(request, "Your email address is already verified.")
        return redirect('accounts:profile')
    if not request.user.email:
        messages.error(request, "Please save an email address on your profile first.")
        return redirect('accounts:profile')

    create_and_send_otp(
        request.user.email,
        EmailOTP.Purpose.SIGNUP_VERIFY,
        user=request.user,
        request=request,
        force=True,
    )
    store_pending_otp(
        request,
        email=request.user.email,
        purpose=EmailOTP.Purpose.SIGNUP_VERIFY,
        user_id=request.user.pk,
        next_url=reverse('accounts:profile'),
        action_label='Verify your email address',
    )
    messages.info(
        request,
        f"We sent a 6-digit verification OTP to {mask_email(request.user.email)}.",
    )
    return redirect('accounts:verify_otp')


def _get_blocking_withdrawals_count(user):
    """Count open two-stage withdrawal/refund requests involving this student or lecturer."""
    active_statuses = [
        WithdrawalRequest.Status.PENDING,
        WithdrawalRequest.Status.INSTRUCTOR_APPROVED,
    ]
    if is_instructor_user(user):
        return WithdrawalRequest.objects.filter(course__instructor=user, status__in=active_statuses).count()
    return WithdrawalRequest.objects.filter(student=user, status__in=active_statuses).count()


def _execute_account_deletion(request, user):
    """Atomically remove the student/lecturer account, write audit log, notify admins, and email confirmation."""
    user_id = user.pk
    username = user.username
    email = (user.email or '').strip()
    display_name = user.get_full_name() or user.username
    role = user.role
    role_display = user.get_role_display()
    is_lecturer = is_instructor_user(user)
    authored_courses_count = user.courses_created.count() if is_lecturer else 0

    try:
        active_session_key = user.active_session.session_key
    except ActiveUserSession.DoesNotExist:
        active_session_key = None

    with transaction.atomic():
        if active_session_key:
            Session.objects.filter(session_key=active_session_key).delete()

        SecurityAuditLog.objects.create(
            user=None,
            event_type=SecurityAuditLog.EventType.ACCOUNT_DELETED,
            ip_address=get_client_ip(request),
            user_agent=(request.META.get('HTTP_USER_AGENT') or '')[:500],
            details={
                'deleted_user_id': user_id,
                'username': username,
                'email': email,
                'role': role,
                'authored_courses_removed': authored_courses_count,
            },
        )

        if is_lecturer:
            for admin_user in get_all_admin_accounts():
                if admin_user.pk == user_id:
                    continue
                Notification.objects.create(
                    recipient=admin_user,
                    title=f"Lecturer '{username}' deleted their account ({authored_courses_count} course(s) removed)."[:200],
                    link=reverse('dashboard:admin_dashboard'),
                )

        user.delete()

        if email:
            send_on_commit(send_account_deleted_email, email, display_name, role_display)

    clear_pending_otp(request)
    logout(request)
    return email, display_name


@login_required
def delete_account_view(request):
    """Self-service permanent account deletion for students and lecturers (Admins blocked)."""
    if is_admin_user(request.user) or not (is_student_user(request.user) or is_instructor_user(request.user)):
        messages.error(request, "Administrator accounts cannot be deleted from profile settings.")
        return redirect('accounts:profile')

    is_lecturer = is_instructor_user(request.user)
    authored_courses = list(request.user.courses_created.all()[:10]) if is_lecturer else []
    authored_courses_count = request.user.courses_created.count() if is_lecturer else 0
    affected_students_count = (
        Enrollment.objects.filter(course__instructor=request.user).values('student_id').distinct().count()
        if is_lecturer
        else 0
    )
    enrolled_courses_count = Enrollment.objects.filter(student=request.user).count() if not is_lecturer else 0
    certificates_count = Certificate.objects.filter(enrollment__student=request.user).count() if not is_lecturer else 0
    blocking_withdrawals_count = _get_blocking_withdrawals_count(request.user)

    if request.method == 'POST':
        if blocking_withdrawals_count > 0:
            messages.error(
                request,
                "Please resolve all pending withdrawal/refund requests before deleting your account.",
            )
            return redirect('accounts:delete_account')

        form = AccountDeleteForm(request.user, request.POST)
        if form.is_valid():
            if request.user.email:
                create_and_send_otp(
                    request.user.email,
                    EmailOTP.Purpose.ACCOUNT_DELETE,
                    user=request.user,
                    request=request,
                    force=True,
                )
                store_pending_otp(
                    request,
                    email=request.user.email,
                    purpose=EmailOTP.Purpose.ACCOUNT_DELETE,
                    user_id=request.user.pk,
                    next_url=reverse('courses:course_list'),
                    action_label='Permanently Delete Your LMS Account',
                )
                messages.info(
                    request,
                    f"Enter the 6-digit OTP sent to {mask_email(request.user.email)} to permanently delete your account.",
                )
                return redirect('accounts:verify_otp')

            _execute_account_deletion(request, request.user)
            messages.success(request, "Your account has been permanently deleted.")
            return redirect('courses:course_list')
    else:
        form = AccountDeleteForm(request.user)

    return render(request, 'accounts/delete_account.html', {
        'form': form,
        'is_lecturer': is_lecturer,
        'authored_courses': authored_courses,
        'authored_courses_count': authored_courses_count,
        'affected_students_count': affected_students_count,
        'enrolled_courses_count': enrolled_courses_count,
        'certificates_count': certificates_count,
        'blocking_withdrawals_count': blocking_withdrawals_count,
    })


@login_required
def profile_view(request):
    """Display and update user profile, requiring OTP confirmation before changing email."""
    if request.method == 'POST':
        old_email = (request.user.email or '').strip()
        form = ProfileUpdateForm(request.POST, request.FILES, instance=request.user)
        if form.is_valid():
            submitted_email = (form.cleaned_data.get('email') or '').strip()
            email_changed = bool(submitted_email and submitted_email.lower() != old_email.lower())
            updated_user = form.save(commit=False)
            if email_changed:
                updated_user.email = old_email
                updated_user.save()
                create_and_send_otp(
                    submitted_email,
                    EmailOTP.Purpose.EMAIL_CHANGE,
                    user=request.user,
                    request=request,
                    force=True,
                )
                store_pending_otp(
                    request,
                    email=submitted_email,
                    purpose=EmailOTP.Purpose.EMAIL_CHANGE,
                    user_id=request.user.pk,
                    next_url=reverse('accounts:profile'),
                    action_label='Confirm your new email address',
                )
                messages.info(
                    request,
                    f"Profile updated. Enter the 6-digit OTP sent to {mask_email(submitted_email)} to verify your new email.",
                )
                return redirect('accounts:verify_otp')

            updated_user.save()
            messages.success(request, "Your profile has been updated successfully.")
            return redirect('accounts:profile')
    else:
        form = ProfileUpdateForm(instance=request.user)

    is_student = is_student_user(request.user)
    purchased_courses = []

    if is_student:
        completed_orders = (
            Order.objects.filter(user=request.user, status=Order.Status.COMPLETED)
            .select_related('course', 'course__instructor', 'coupon')
            .order_by('-created_at')
        )
        enrollments = (
            Enrollment.objects.filter(student=request.user)
            .select_related('course', 'course__instructor')
            .order_by('-enrolled_at')
        )

        ordered_course_ids = set()

        for order in completed_orders:
            ordered_course_ids.add(order.course_id)
            purchased_courses.append({
                'course': order.course,
                'order': order,
                'paid_amount': order.final_amount,
                'original_price': order.course.price,
                'discount_amount': order.discount_amount,
                'coupon': order.coupon,
                'date': order.created_at,
                'is_free': order.course.is_free and order.final_amount == Decimal('0.00'),
            })

        for enr in enrollments:
            if enr.course_id not in ordered_course_ids:
                course = enr.course
                purchased_courses.append({
                    'course': course,
                    'order': None,
                    'paid_amount': Decimal('0.00') if course.is_free else course.effective_price,
                    'original_price': course.price,
                    'discount_amount': course.savings_amount,
                    'coupon': None,
                    'date': enr.enrolled_at,
                    'is_free': course.is_free,
                })

    return render(request, 'accounts/profile.html', {
        'form': form,
        'purchased_courses': purchased_courses,
        'is_student_profile': is_student,
        'step_up_active': has_valid_step_up_otp(request),
    })


def instructor_list(request):
    """
    Public directory of all faculty members and course instructors.
    Allows students to browse instructor profiles, credentials, and courses taught.
    """
    instructors = (
        User.objects.filter(role=User.Role.INSTRUCTOR, is_active=True)
        .annotate(
            published_courses_count=Count(
                'courses_created',
                filter=Q(courses_created__status=Course.Status.PUBLISHED),
                distinct=True,
            ),
            total_students_enrolled=Count(
                'courses_created__enrollments',
                filter=Q(courses_created__status=Course.Status.PUBLISHED),
                distinct=True,
            ),
        )
        .prefetch_related(
            Prefetch(
                'courses_created',
                queryset=Course.objects.filter(status=Course.Status.PUBLISHED).select_related('category'),
                to_attr='published_courses'
            )
        )
        .order_by('-published_courses_count', 'first_name', 'username')
    )

    q = request.GET.get('q', '').strip()
    if q:
        instructors = instructors.filter(
            Q(first_name__icontains=q) |
            Q(last_name__icontains=q) |
            Q(username__icontains=q) |
            Q(institution_name__icontains=q) |
            Q(department__icontains=q) |
            Q(bio__icontains=q)
        )

    dept = request.GET.get('dept', '').strip()
    if dept:
        instructors = instructors.filter(department__iexact=dept)

    # Collect available departments for filter pills
    departments = (
        User.objects.filter(role=User.Role.INSTRUCTOR, is_active=True)
        .exclude(department='')
        .values_list('department', flat=True)
        .distinct()
    )

    total_instructors = instructors.count()
    total_courses = sum(inst.published_courses_count for inst in instructors)
    total_students = sum(inst.total_students_enrolled for inst in instructors)

    return render(request, 'accounts/instructor_list.html', {
        'instructors': instructors,
        'q': q,
        'selected_dept': dept,
        'departments': departments,
        'total_instructors': total_instructors,
        'total_courses': total_courses,
        'total_students': total_students,
    })


def instructor_detail(request, username):
    """
    Public profile page for a specific instructor.
    Shows faculty credentials, biography, and all authored courses.
    """
    instructor = get_object_or_404(
        User,
        username=username,
        role=User.Role.INSTRUCTOR,
        is_active=True,
    )

    courses = (
        Course.objects.filter(instructor=instructor, status=Course.Status.PUBLISHED)
        .select_related('category')
        .prefetch_related('lessons', 'enrollments')
        .order_by('-created_at')
    )

    total_courses = courses.count()
    total_students = (
        Enrollment.objects.filter(course__instructor=instructor)
        .values('student')
        .distinct()
        .count()
    )
    total_lessons = sum(c.lessons.count() for c in courses)

    reviews = (
        CourseReview.objects.filter(course__instructor=instructor)
        .select_related('student', 'course')
        .order_by('-created_at')[:10]
    )
    avg_rating = (
        CourseReview.objects.filter(course__instructor=instructor)
        .aggregate(avg=Avg('rating'))['avg'] or 5.0
    )

    enrolled_course_ids = set()
    if is_student_user(request.user):
        enrolled_course_ids = set(
            Enrollment.objects.filter(student=request.user).values_list('course_id', flat=True)
        ) | set(
            Order.objects.filter(user=request.user, status=Order.Status.COMPLETED).values_list('course_id', flat=True)
        )

    return render(request, 'accounts/instructor_detail.html', {
        'instructor': instructor,
        'courses': courses,
        'total_courses': total_courses,
        'total_students': total_students,
        'total_lessons': total_lessons,
        'avg_rating': round(avg_rating, 1),
        'reviews': reviews,
        'enrolled_course_ids': enrolled_course_ids,
    })
