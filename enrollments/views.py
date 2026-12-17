import os
import uuid
from decimal import Decimal
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts.otp_service import require_step_up_otp_redirect
from accounts.permissions import (
    deny_role_redirect,
    is_admin_user,
    is_course_manager,
    is_instructor_user,
    is_student_user,
)
from courses.models import Course
from discussions.models import Notification
from lms_project.email_service import send_enrollment_confirmation_email, send_on_commit
from payments.models import Order
from payments.services.orders import (
    get_all_admin_accounts,
    refund_order_via_gateway,
    remit_instructor_share_to_admin,
)
from payments.services.sslcommerz import SSLCommerzError
from .models import Enrollment, Certificate, Badge, StudentBadge, WithdrawalRequest
from .services.certificate_service import generate_certificate_pdf, update_enrollment_progress


@login_required
def enroll(request, course_slug):
    """Enroll the current student in a course after checking prerequisites."""
    course = get_object_or_404(Course, slug=course_slug, status=Course.Status.PUBLISHED, is_blocked=False)

    if not is_student_user(request.user):
        return deny_role_redirect(
            request,
            "Only student accounts can enroll in courses.",
            'courses:course_detail',
            slug=course.slug,
        )

    # Check course prerequisites
    prereqs = course.prerequisite_requirements.select_related('required_course').all()
    unmet_prereqs = []
    for prereq in prereqs:
        req_course = prereq.required_course
        has_completed = Enrollment.objects.filter(
            student=request.user,
            course=req_course,
            is_completed=True,
        ).exists()
        if not has_completed:
            unmet_prereqs.append(req_course.title)

    if unmet_prereqs:
        messages.error(
            request,
            f"Cannot enroll: You must first complete the prerequisite course(s): {', '.join(unmet_prereqs)}.",
        )
        return redirect('courses:course_detail', slug=course.slug)

    # Paid course security check: redirect to checkout if not free
    if not course.is_free and course.effective_price > Decimal('0.00'):
        messages.info(request, f"'{course.title}' is a premium course. Please complete checkout to enroll.")
        return redirect('payments:checkout', course_slug=course.slug)

    enrollment, created = Enrollment.objects.get_or_create(student=request.user, course=course)
    update_enrollment_progress(request.user, course)

    if created:
        if course.instructor_id != request.user.id:
            student_name = request.user.get_full_name() or request.user.username
            Notification.objects.create(
                recipient=course.instructor,
                title=f"{student_name} enrolled in '{course.title}'"[:200],
                link=reverse('courses:course_detail', kwargs={'slug': course.slug}),
            )
        send_on_commit(send_enrollment_confirmation_email, request.user, course)
        messages.success(request, f"Successfully enrolled in '{course.title}'! Welcome aboard.")
    else:
        messages.info(request, f"You are already enrolled in '{course.title}'.")
    return redirect('courses:course_detail', slug=course.slug)


def _safe_redirect_target(request, fallback_url_name):
    """Return a validated local redirect URL or fallback URL."""
    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect(fallback_url_name)


@login_required
def unenroll(request, course_slug):
    """Submit a course withdrawal request to the instructor (approval removes enrollment and refunds order)."""
    course = get_object_or_404(Course, slug=course_slug)
    if not is_student_user(request.user):
        return deny_role_redirect(
            request,
            "Only student accounts can manage course enrollments.",
            'courses:course_detail',
            slug=course.slug,
        )

    enrollment = Enrollment.objects.filter(student=request.user, course=course).first()
    if not enrollment:
        messages.info(
            request,
            f"You are not currently enrolled in '{course.title}'.",
            extra_tags='popup-only',
        )
        return redirect('courses:course_detail', slug=course.slug)

    pending_request = WithdrawalRequest.objects.filter(
        student=request.user,
        course=course,
        status__in=[WithdrawalRequest.Status.PENDING, WithdrawalRequest.Status.INSTRUCTOR_APPROVED],
    ).first()
    if pending_request:
        messages.info(
            request,
            f"Your withdrawal request for '{course.title}' is already in progress.",
            extra_tags='popup-only',
        )
        return redirect('courses:course_detail', slug=course.slug)

    completed_order = (
        Order.objects.filter(
            user=request.user,
            course=course,
            status=Order.Status.COMPLETED,
        )
        .order_by('-created_at')
        .first()
    )
    refund_amount = completed_order.final_amount if completed_order else Decimal('0.00')
    if completed_order:
        admin_part, instructor_part = Order.compute_revenue_split(refund_amount)
    else:
        admin_part, instructor_part = Decimal('0.00'), Decimal('0.00')

    if request.method == 'POST':
        step_up = require_step_up_otp_redirect(
            request,
            action_label=f"Submit withdrawal request for '{course.title}'",
            next_url=reverse('enrollments:unenroll', args=[course.slug]),
        )
        if step_up:
            return step_up

        reason = request.POST.get('reason', '').strip()
        WithdrawalRequest.objects.create(
            student=request.user,
            course=course,
            enrollment=enrollment,
            order=completed_order,
            reason=reason,
            refund_amount=refund_amount,
            instructor_paid_amount=instructor_part,
            admin_share_refund=admin_part,
            status=WithdrawalRequest.Status.PENDING,
        )

        student_name = request.user.get_full_name() or request.user.username
        refund_suffix = f" (Refund: ${refund_amount})" if refund_amount > Decimal('0.00') else ""
        notif_title = f"Withdrawal request from {student_name} for '{course.title}'{refund_suffix}"[:200]
        notif_link = reverse('enrollments:withdrawal_requests')

        if course.instructor_id != request.user.id:
            Notification.objects.create(
                recipient=course.instructor,
                title=notif_title,
                link=notif_link,
            )

        # Simultaneously send to all active platform admins in their message/notification box
        for admin_user in get_all_admin_accounts():
            if admin_user.id in {request.user.id, course.instructor_id}:
                continue
            Notification.objects.create(
                recipient=admin_user,
                title=notif_title,
                link=notif_link,
            )

        if refund_amount > Decimal('0.00'):
            messages.success(
                request,
                f"Withdrawal request sent to the lecturer and admin for '{course.title}'. "
                f"First the instructor accepts & returns their share (${instructor_part}) to Admin, "
                f"then Admin refunds ${refund_amount} to your account.",
                extra_tags='popup-only',
            )
        else:
            messages.success(
                request,
                f"Withdrawal request sent to the lecturer and admin for '{course.title}'. "
                "Once accepted, you will be removed from the course.",
                extra_tags='popup-only',
            )
        return redirect('courses:course_detail', slug=course.slug)

    return render(request, 'enrollments/withdraw_request.html', {
        'course': course,
        'enrollment': enrollment,
        'completed_order': completed_order,
        'refund_amount': refund_amount,
        'instructor_share_amount': instructor_part,
        'admin_share_amount': admin_part,
    })


@login_required
def withdrawal_requests(request):
    """Instructor/Admin console to review and execute two-stage withdrawal refunds."""
    if not (is_instructor_user(request.user) or is_admin_user(request.user)):
        return deny_role_redirect(
            request,
            "Only instructors and administrators can review course withdrawal requests.",
        )

    is_admin = is_admin_user(request.user)
    base_qs = WithdrawalRequest.objects.select_related(
        'student',
        'course',
        'course__instructor',
        'order',
        'reviewed_by',
        'instructor_approved_by',
    )
    if not is_admin:
        base_qs = base_qs.filter(course__instructor=request.user)

    pending_requests = base_qs.filter(status=WithdrawalRequest.Status.PENDING)
    awaiting_admin_requests = base_qs.filter(status=WithdrawalRequest.Status.INSTRUCTOR_APPROVED)
    reviewed_requests = base_qs.filter(
        status__in=[WithdrawalRequest.Status.APPROVED, WithdrawalRequest.Status.REJECTED]
    )[:30]

    return render(request, 'enrollments/withdrawal_requests.html', {
        'pending_requests': pending_requests,
        'awaiting_admin_requests': awaiting_admin_requests,
        'reviewed_requests': reviewed_requests,
        'is_admin': is_admin,
    })


@login_required
@require_POST
def approve_withdrawal(request, request_id):
    """
    Stage 1 of withdrawal/refund flow:
    - For paid courses: Instructor accepts the refund and pays their 90% share back to Admin.
      Admin then issues the final refund to the student.
    - For free courses ($0.00): Directly approves and removes enrollment.
    """
    withdrawal = get_object_or_404(
        WithdrawalRequest.objects.select_related('student', 'course', 'course__instructor', 'order'),
        pk=request_id,
    )
    is_admin = is_admin_user(request.user)
    is_course_owner = withdrawal.course.instructor_id == request.user.id

    if not (is_course_owner or is_admin):
        return deny_role_redirect(
            request,
            "Permission denied. You can only manage withdrawal requests for your own courses.",
        )

    if withdrawal.status != WithdrawalRequest.Status.PENDING:
        messages.warning(request, "This withdrawal request has already been processed.", extra_tags='popup-only')
        return _safe_redirect_target(request, 'enrollments:withdrawal_requests')

    step_up = require_step_up_otp_redirect(
        request,
        action_label=f"Accept withdrawal for '{withdrawal.course.title}'",
        next_url=reverse('enrollments:withdrawal_requests'),
    )
    if step_up:
        return step_up

    instructor_note = request.POST.get('instructor_note', '').strip()

    with transaction.atomic():
        completed_orders = list(
            Order.objects.filter(
                user=withdrawal.student,
                course=withdrawal.course,
                status=Order.Status.COMPLETED,
            ).order_by('-created_at')
        )
        if withdrawal.order and withdrawal.order.status == Order.Status.COMPLETED and withdrawal.order not in completed_orders:
            completed_orders.append(withdrawal.order)

        total_refund_due = sum((o.final_amount for o in completed_orders), Decimal('0.00'))

        # Paid course: Instructor must accept first and remit their 90% share to Admin
        if total_refund_due > Decimal('0.00'):
            if not is_course_owner and not is_instructor_user(request.user):
                messages.warning(
                    request,
                    "First the course instructor must accept this refund and pay their share to Admin before Admin can refund the student.",
                    extra_tags='popup-only',
                )
                return _safe_redirect_target(request, 'enrollments:withdrawal_requests')

            total_remitted = Decimal('0.00')
            total_admin_part = Decimal('0.00')
            for order in completed_orders:
                inst_part, admin_part = remit_instructor_share_to_admin(
                    order,
                    withdrawal_request=withdrawal,
                    approved_by=request.user,
                )
                total_remitted += inst_part
                total_admin_part += admin_part

            withdrawal.status = WithdrawalRequest.Status.INSTRUCTOR_APPROVED
            withdrawal.refund_amount = total_refund_due
            withdrawal.instructor_paid_amount = total_remitted
            withdrawal.admin_share_refund = total_admin_part
            withdrawal.instructor_note = instructor_note
            withdrawal.instructor_approved_by = request.user
            withdrawal.instructor_approved_at = timezone.now()
            withdrawal.save(update_fields=[
                'status',
                'refund_amount',
                'instructor_paid_amount',
                'admin_share_refund',
                'instructor_note',
                'instructor_approved_by',
                'instructor_approved_at',
                'updated_at',
            ])

            student_name = withdrawal.student.get_full_name() or withdrawal.student.username
            for admin_user in get_all_admin_accounts():
                Notification.objects.create(
                    recipient=admin_user,
                    title=(
                        f"Instructor accepted refund for '{withdrawal.course.title}' and paid "
                        f"${total_remitted} to Admin — ready to refund ${total_refund_due} to {student_name}."
                    )[:200],
                    link=reverse('enrollments:withdrawal_requests'),
                )
            Notification.objects.create(
                recipient=withdrawal.student,
                title=(
                    f"Instructor accepted your withdrawal for '{withdrawal.course.title}' and paid Admin. "
                    f"Awaiting final Admin refund of ${total_refund_due}."
                )[:200],
                link=reverse('courses:course_detail', kwargs={'slug': withdrawal.course.slug}),
            )

            messages.success(
                request,
                f"Accepted withdrawal for {student_name} and transferred ${total_remitted} (90% share) to Admin. "
                f"Admin can now complete the ${total_refund_due} refund to the student.",
                extra_tags='popup-only',
            )
            return _safe_redirect_target(request, 'enrollments:withdrawal_requests')

        # Free course ($0.00): directly remove enrollment and mark approved
        Enrollment.objects.filter(student=withdrawal.student, course=withdrawal.course).delete()
        withdrawal.enrollment = None
        withdrawal.status = WithdrawalRequest.Status.APPROVED
        withdrawal.refund_amount = Decimal('0.00')
        withdrawal.instructor_note = instructor_note
        withdrawal.instructor_approved_by = request.user
        withdrawal.instructor_approved_at = timezone.now()
        withdrawal.reviewed_by = request.user
        withdrawal.reviewed_at = timezone.now()
        withdrawal.save(update_fields=[
            'enrollment',
            'status',
            'refund_amount',
            'instructor_note',
            'instructor_approved_by',
            'instructor_approved_at',
            'reviewed_by',
            'reviewed_at',
            'updated_at',
        ])
        Notification.objects.create(
            recipient=withdrawal.student,
            title=f"Withdrawal approved: you have been removed from '{withdrawal.course.title}'."[:200],
            link=reverse('courses:course_list'),
        )
        student_name = withdrawal.student.get_full_name() or withdrawal.student.username
        messages.success(
            request,
            f"Accepted withdrawal for {student_name} and removed from '{withdrawal.course.title}'.",
            extra_tags='popup-only',
        )
        return _safe_redirect_target(request, 'enrollments:withdrawal_requests')


@login_required
@require_POST
def admin_refund_withdrawal(request, request_id):
    """
    Stage 2 of withdrawal/refund flow:
    Admin executes the refund to the student's account (calling SSLCommerz Refund API if paid via SSLCommerz),
    marks Order refunded, and removes the student from the course.
    """
    if not is_admin_user(request.user):
        return deny_role_redirect(
            request,
            "Only platform administrators can complete the final refund to the student's account.",
        )

    withdrawal = get_object_or_404(
        WithdrawalRequest.objects.select_related('student', 'course', 'course__instructor', 'order'),
        pk=request_id,
    )

    if withdrawal.status == WithdrawalRequest.Status.PENDING:
        messages.error(
            request,
            "First the course instructor must accept this refund and pay their share to Admin before Admin can refund the student.",
            extra_tags='popup-only',
        )
        return _safe_redirect_target(request, 'enrollments:withdrawal_requests')

    if withdrawal.status != WithdrawalRequest.Status.INSTRUCTOR_APPROVED:
        messages.warning(request, "This withdrawal request has already been finalized.", extra_tags='popup-only')
        return _safe_redirect_target(request, 'enrollments:withdrawal_requests')

    step_up = require_step_up_otp_redirect(
        request,
        action_label=f"Refund student for '{withdrawal.course.title}'",
        next_url=reverse('enrollments:withdrawal_requests'),
    )
    if step_up:
        return step_up

    admin_note = request.POST.get('instructor_note', '').strip() or withdrawal.instructor_note

    try:
        with transaction.atomic():
            completed_orders = list(
                Order.objects.filter(
                    user=withdrawal.student,
                    course=withdrawal.course,
                    status=Order.Status.COMPLETED,
                ).order_by('-created_at')
            )
            if withdrawal.order and withdrawal.order.status == Order.Status.COMPLETED and withdrawal.order not in completed_orders:
                completed_orders.append(withdrawal.order)

            total_refunded = Decimal('0.00')
            refund_reason = admin_note or withdrawal.reason or f"Withdrawal refund approved for {withdrawal.course.title}"
            for order in completed_orders:
                _, refunded, _ = refund_order_via_gateway(
                    order,
                    reason=refund_reason,
                    approved_by=request.user,
                    withdrawal_request_id=withdrawal.pk,
                    notify_student=False,
                    instructor_already_remitted=True,
                )
                if refunded:
                    total_refunded += order.final_amount

            Enrollment.objects.filter(student=withdrawal.student, course=withdrawal.course).delete()

            withdrawal.enrollment = None
            withdrawal.status = WithdrawalRequest.Status.APPROVED
            withdrawal.refund_amount = total_refunded
            withdrawal.instructor_note = admin_note
            withdrawal.reviewed_by = request.user
            withdrawal.reviewed_at = timezone.now()
            withdrawal.save(update_fields=[
                'enrollment',
                'status',
                'refund_amount',
                'instructor_note',
                'reviewed_by',
                'reviewed_at',
                'updated_at',
            ])

            student_name = withdrawal.student.get_full_name() or withdrawal.student.username
            Notification.objects.create(
                recipient=withdrawal.student,
                title=(
                    f"Refund completed: ${total_refunded} has been refunded to your account from Admin "
                    f"for '{withdrawal.course.title}'."
                )[:200],
                link=reverse('payments:order_history'),
            )
            if withdrawal.course.instructor_id != request.user.id:
                Notification.objects.create(
                    recipient=withdrawal.course.instructor,
                    title=(
                        f"Admin refunded ${total_refunded} to {student_name}'s account for '{withdrawal.course.title}'."
                    )[:200],
                    link=reverse('enrollments:withdrawal_requests'),
                )
    except SSLCommerzError as exc:
        messages.error(
            request,
            f"SSLCommerz refund failed; student refund was not completed: {exc}",
            extra_tags='popup-only',
        )
        return _safe_redirect_target(request, 'enrollments:withdrawal_requests')

    student_name = withdrawal.student.get_full_name() or withdrawal.student.username
    messages.success(
        request,
        f"Refunded ${total_refunded} from Admin account to {student_name} and removed them from '{withdrawal.course.title}'.",
        extra_tags='popup-only',
    )
    return _safe_redirect_target(request, 'enrollments:withdrawal_requests')


@login_required
@require_POST
def reject_withdrawal(request, request_id):
    """Decline a student's withdrawal request without removing enrollment or issuing a refund."""
    withdrawal = get_object_or_404(
        WithdrawalRequest.objects.select_related('student', 'course', 'course__instructor'),
        pk=request_id,
    )
    if not is_course_manager(request.user, withdrawal.course):
        return deny_role_redirect(
            request,
            "Permission denied. You can only manage withdrawal requests for your own courses.",
        )

    if withdrawal.status != WithdrawalRequest.Status.PENDING:
        messages.warning(request, "This withdrawal request has already been processed.", extra_tags='popup-only')
        return _safe_redirect_target(request, 'enrollments:withdrawal_requests')

    withdrawal.status = WithdrawalRequest.Status.REJECTED
    withdrawal.instructor_note = request.POST.get('instructor_note', '').strip()
    withdrawal.reviewed_by = request.user
    withdrawal.reviewed_at = timezone.now()
    withdrawal.save()

    Notification.objects.create(
        recipient=withdrawal.student,
        title=f"Your withdrawal request for '{withdrawal.course.title}' was declined by the instructor."[:200],
        link=reverse('courses:course_detail', kwargs={'slug': withdrawal.course.slug}),
    )

    student_name = withdrawal.student.get_full_name() or withdrawal.student.username
    messages.info(
        request,
        f"Declined withdrawal request from {student_name} for '{withdrawal.course.title}'.",
        extra_tags='popup-only',
    )
    return _safe_redirect_target(request, 'enrollments:withdrawal_requests')


@login_required
def my_courses(request):
    """Show courses the current student is enrolled in with progress indicators."""
    if not is_student_user(request.user):
        return deny_role_redirect(
            request,
            "My Enrolled Courses is available only for student accounts.",
        )

    enrollments = Enrollment.objects.filter(
        student=request.user
    ).select_related('course', 'course__instructor').prefetch_related('course__lessons')

    for enr in enrollments:
        update_enrollment_progress(request.user, enr.course)

    pending_withdrawal_course_ids = set(
        WithdrawalRequest.objects.filter(
            student=request.user,
            status__in=[WithdrawalRequest.Status.PENDING, WithdrawalRequest.Status.INSTRUCTOR_APPROVED],
        ).values_list('course_id', flat=True)
    )

    return render(request, 'enrollments/my_courses.html', {
        'enrollments': enrollments,
        'pending_withdrawal_course_ids': pending_withdrawal_course_ids,
    })


def verify_certificate(request, certificate_uid):
    """
    Publicly accessible certificate verification endpoint.
    Validates certificate UID against database and displays official accreditation credentials.
    """
    certificate = get_object_or_404(
        Certificate.objects.select_related(
            'enrollment__student',
            'enrollment__course',
            'enrollment__course__instructor',
        ),
        certificate_uid=certificate_uid,
    )

    return render(request, 'enrollments/verify_certificate.html', {
        'certificate': certificate,
        'enrollment': certificate.enrollment,
        'course': certificate.enrollment.course,
        'student': certificate.enrollment.student,
        'instructor': certificate.enrollment.course.instructor,
    })


def download_certificate(request, certificate_uid):
    """Streams the official certificate PDF file to the client."""
    certificate = get_object_or_404(Certificate, certificate_uid=certificate_uid)

    if not certificate.pdf_file or not os.path.exists(certificate.pdf_file.path):
        generate_certificate_pdf(certificate)

    if certificate.pdf_file:
        return FileResponse(
            open(certificate.pdf_file.path, 'rb'),
            content_type='application/pdf',
            as_attachment=True,
            filename=f"Certificate_{certificate.certificate_id}.pdf",
        )
    raise Http404("Certificate document not found.")


@login_required
def my_certificates(request):
    """Student portal view for earned certificates, badges, and gamification stats."""
    if not is_student_user(request.user):
        return deny_role_redirect(
            request,
            "Certificates and badges are available only for student accounts.",
        )

    certificates = Certificate.objects.filter(
        enrollment__student=request.user,
    ).select_related('enrollment__course', 'enrollment__course__instructor').order_by('-issued_at')

    badges = StudentBadge.objects.filter(
        student=request.user,
    ).select_related('badge').order_by('-awarded_at')

    all_badges = Badge.objects.all()

    return render(request, 'enrollments/my_certificates.html', {
        'certificates': certificates,
        'earned_badges': badges,
        'all_badges': all_badges,
        'xp_points': getattr(request.user, 'xp_points', 0),
        'streak_days': getattr(request.user, 'streak_days', 0),
    })
