import json
import uuid
from decimal import Decimal, InvalidOperation
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import models
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_http_methods

from accounts.otp_service import require_step_up_otp_redirect
from accounts.permissions import deny_role_redirect, is_admin_user, is_course_manager, is_instructor_user, is_student_user
from courses.models import Course
from enrollments.models import Enrollment
from lms_project.email_service import (
    send_enrollment_confirmation_email,
    send_on_commit,
    send_purchase_receipt_email,
)
from .forms import CouponForm
from .models import Coupon, Order, PaymentTransaction
from .services.manual_gateways import (
    MANUAL_GATEWAY_CODES,
    get_manual_gateway_config,
    validate_manual_payment_submission,
)
from .services.orders import (
    _get_settlement_gateway,
    complete_order_from_gateway,
    notify_instructor_course_purchase,
    refund_order_via_gateway,
)
from .services.shurjopay import (
    ShurjoPayError,
    find_order_by_shurjopay_id,
    get_shurjopay_config,
    initiate_shurjopay_session,
    is_shurjopay_configured,
    verify_and_complete_shurjopay_order,
)
from .services.sslcommerz import (
    SSLCommerzError,
    extract_bank_tran_id,
    find_order_by_tran_id,
    get_sslcommerz_config,
    initiate_sslcommerz_session,
    is_sslcommerz_configured,
    query_sslcommerz_refund_status,
    verify_and_complete_sslcommerz_order,
)


_notify_instructor_course_purchase = notify_instructor_course_purchase


def _apply_no_store_headers(response):
    """Prevent Back-Forward Cache (bfcache) from retaining sensitive payment pages."""
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    response['Expires'] = '0'
    return response


def _render_payment_not_found(request, course=None, order=None):
    """Return HTTP 404 Not Found when a 10-minute payment session is expired or invalid."""
    response = render(
        request,
        'payments/session_not_found.html',
        {
            'course': course,
            'order': order,
        },
        status=404,
    )
    return _apply_no_store_headers(response)


def _mark_post_payment_navigation(request, order):
    """Track just-completed order in session so Back navigation redirects to Home."""
    if hasattr(request, 'session'):
        request.session['last_paid_order_id'] = order.order_id


def _expire_order_if_timed_out(order):
    """Transition an elapsed PENDING order to EXPIRED; return True if expired."""
    if order.status == Order.Status.EXPIRED:
        return True
    if order.status == Order.Status.PENDING and order.is_session_expired:
        order.status = Order.Status.EXPIRED
        order.save(update_fields=['status', 'updated_at'])
        return True
    return False


@login_required
@never_cache
def checkout(request, course_slug):
    """
    Checkout portal for enrolling in paid courses.
    Enforces a 10-minute payment session timeout (404 once expired) and redirects
    already-purchased students directly to the home page.
    """
    course = get_object_or_404(Course, slug=course_slug, status=Course.Status.PUBLISHED, is_blocked=False)

    if not is_student_user(request.user):
        return deny_role_redirect(
            request,
            "Only student accounts can purchase or enroll in courses.",
            'courses:course_detail',
            slug=course.slug,
        )

    # If student is already enrolled or already bought the course, never show payment page again
    already_enrolled = Enrollment.objects.filter(student=request.user, course=course).exists()
    already_purchased = Order.objects.filter(
        user=request.user, course=course, status=Order.Status.COMPLETED
    ).exists()
    if already_enrolled or already_purchased:
        if already_purchased and not already_enrolled:
            Enrollment.objects.get_or_create(student=request.user, course=course)
        messages.info(request, f"Payment already completed for '{course.title}'.")
        return _apply_no_store_headers(redirect('courses:course_list'))

    # Base price calculation
    course_price = course.discount_price if (course.discount_price and course.discount_price > 0) else course.price
    course_price = Decimal(str(course_price or '0.00'))

    # Free course auto-enrollment
    if course.is_free or course_price <= Decimal('0.00'):
        _, created_enrollment = Enrollment.objects.get_or_create(student=request.user, course=course)
        if created_enrollment:
            _notify_instructor_course_purchase(request.user, course, amount=Decimal('0.00'))
            send_on_commit(send_enrollment_confirmation_email, request.user, course)
        messages.success(request, f"Free enrollment confirmed for '{course.title}'!")
        return redirect('courses:course_detail', slug=course.slug)

    applied_coupon = None
    discount_amount = Decimal('0.00')
    coupon_error = None
    coupon_code = request.GET.get('coupon', '').strip() or request.POST.get('coupon_code', '').strip()

    if coupon_code:
        try:
            coupon = Coupon.objects.get(code__iexact=coupon_code)
            is_valid, reason = coupon.is_valid(course=course)
            if is_valid:
                applied_coupon = coupon
                discount_amount = round(course_price * Decimal(str(coupon.discount_percent / 100)), 2)
            else:
                coupon_error = reason
        except Coupon.DoesNotExist:
            coupon_error = "Invalid coupon code."

    final_amount = max(Decimal('0.00'), course_price - discount_amount)

    sid = request.GET.get('sid', '').strip()
    fresh = request.GET.get('fresh') == '1'

    if sid and not fresh:
        order = Order.objects.filter(order_id=sid, user=request.user, course=course).first()
        if order is None:
            return _render_payment_not_found(request, course=course)
        if order.status == Order.Status.COMPLETED:
            return _apply_no_store_headers(redirect('courses:course_list'))
        if order.status == Order.Status.REFUNDED or _expire_order_if_timed_out(order):
            return _render_payment_not_found(request, course=course, order=order)
        if order.status == Order.Status.FAILED:
            order.status = Order.Status.PENDING
        order.original_amount = course_price
        order.discount_amount = discount_amount
        order.final_amount = final_amount
        order.coupon = applied_coupon
        order.save()
    else:
        # Retrieve latest pending order or start a fresh 10-minute session
        order = (
            Order.objects.filter(
                user=request.user,
                course=course,
                status=Order.Status.PENDING,
            )
            .order_by('-created_at')
            .first()
        )
        if order is not None and _expire_order_if_timed_out(order):
            if not fresh:
                return _render_payment_not_found(request, course=course, order=order)
            order = None

        if order is None:
            order = Order.objects.create(
                user=request.user,
                course=course,
                status=Order.Status.PENDING,
                original_amount=course_price,
                discount_amount=discount_amount,
                final_amount=final_amount,
                coupon=applied_coupon,
            )
        else:
            order.original_amount = course_price
            order.discount_amount = discount_amount
            order.final_amount = final_amount
            order.coupon = applied_coupon
            order.save()

    # 100% discount auto-completion
    if final_amount == Decimal('0.00') and applied_coupon:
        order.status = Order.Status.COMPLETED
        order.transaction_id = f"FREE-COUPON-{uuid.uuid4().hex[:8].upper()}"
        order.save()

        applied_coupon.used_count += 1
        applied_coupon.save()

        Enrollment.objects.get_or_create(student=request.user, course=course)
        _notify_instructor_course_purchase(
            request.user,
            course,
            amount=Decimal('0.00'),
            coupon_code=applied_coupon.code,
        )
        _mark_post_payment_navigation(request, order)
        send_on_commit(send_purchase_receipt_email, order)
        messages.success(request, f"100% Coupon applied! Enrolled in '{course.title}'.")
        return redirect('payments:order_invoice', order_id=order.order_id)

    ssl_config = get_sslcommerz_config()
    sp_config = get_shurjopay_config()
    response = render(request, 'payments/checkout.html', {
        'course': course,
        'order': order,
        'course_price': course_price,
        'regular_price': course.price,
        'has_course_discount': course.has_discount,
        'course_discount_savings': course.savings_amount,
        'course_discount_percentage': course.discount_percentage,
        'discount_amount': discount_amount,
        'final_amount': final_amount,
        'applied_coupon': applied_coupon,
        'coupon_error': coupon_error,
        'coupon_code': coupon_code,
        'sslcommerz_configured': is_sslcommerz_configured(ssl_config),
        'sslcommerz_is_sandbox': ssl_config['is_sandbox'],
        'sslcommerz_currency': ssl_config['currency'],
        'shurjopay_configured': is_shurjopay_configured(sp_config),
        'shurjopay_is_sandbox': sp_config['is_sandbox'],
        'shurjopay_currency': sp_config['currency'],
        'remaining_session_seconds': order.remaining_session_seconds,
        'session_expires_at': order.session_expires_at,
        'session_timeout_minutes': max(1, order.get_session_timeout_seconds() // 60),
        'home_url': reverse('courses:course_list'),
    })
    return _apply_no_store_headers(response)


@login_required
@never_cache
def payment_session(request, order_id):
    """Order-scoped checkout URL that expires with 404 after 10 minutes or redirects Home once paid."""
    if not is_student_user(request.user):
        return deny_role_redirect(
            request,
            "Only student accounts can access payment sessions.",
            'courses:course_list',
        )

    order = Order.objects.select_related('course').filter(order_id=order_id, user=request.user).first()
    if order is None:
        return _render_payment_not_found(request)

    if order.status == Order.Status.COMPLETED or Enrollment.objects.filter(
        student=request.user, course=order.course
    ).exists():
        messages.info(request, f"Payment already completed for '{order.course.title}'.")
        return _apply_no_store_headers(redirect('courses:course_list'))

    if order.status == Order.Status.REFUNDED or _expire_order_if_timed_out(order):
        return _render_payment_not_found(request, course=order.course, order=order)

    checkout_url = f"{reverse('payments:checkout', args=[order.course.slug])}?sid={order.order_id}"
    return _apply_no_store_headers(redirect(checkout_url))


def _get_client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR') or '127.0.0.1'


def _extract_callback_data(request):
    """Extract key-value callback fields from POST, JSON body, or GET."""
    if request.method == 'POST':
        if request.POST:
            return {k: v for k, v in request.POST.items()}
        if request.body:
            try:
                parsed = json.loads(request.body.decode('utf-8'))
                if isinstance(parsed, dict):
                    return parsed
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
    return {k: v for k, v in request.GET.items()}


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def process_mock_payment(request, order_id):
    """
    Executes checkout payment: initiates SSLCommerz/shurjoPay redirect when selected,
    or runs instant mock settlement. Enforces the 10-minute session expiry (404)
    and redirects completed orders straight to Home on GET/Back navigation.
    """
    if not is_student_user(request.user):
        return deny_role_redirect(
            request,
            "Only student accounts can complete course payments.",
            'courses:course_list',
        )

    order = Order.objects.select_related('course').filter(order_id=order_id, user=request.user).first()
    if order is None:
        return _render_payment_not_found(request)

    if order.status == Order.Status.COMPLETED:
        messages.info(request, "This payment has already been completed.")
        return _apply_no_store_headers(redirect('courses:course_list'))

    if order.status == Order.Status.REFUNDED or _expire_order_if_timed_out(order):
        return _render_payment_not_found(request, course=order.course, order=order)

    if request.method == 'GET':
        return _apply_no_store_headers(
            redirect(f"{reverse('payments:checkout', args=[order.course.slug])}?sid={order.order_id}")
        )

    step_up = require_step_up_otp_redirect(
        request,
        action_label=f"Authorize payment for '{order.course.title}'",
        next_url=f"{reverse('payments:checkout', args=[order.course.slug])}?sid={order.order_id}",
    )
    if step_up:
        return step_up

    gateway = request.POST.get('gateway', 'mock')

    if gateway == 'sslcommerz':
        callback_urls = {
            'success_url': request.build_absolute_uri(reverse('payments:sslcommerz_success')),
            'fail_url': request.build_absolute_uri(reverse('payments:sslcommerz_fail')),
            'cancel_url': request.build_absolute_uri(reverse('payments:sslcommerz_cancel')),
            'ipn_url': request.build_absolute_uri(reverse('payments:sslcommerz_ipn')),
        }
        try:
            session_info = initiate_sslcommerz_session(order, callback_urls)
            return redirect(session_info['gateway_url'])
        except SSLCommerzError as exc:
            messages.error(request, f"SSLCommerz payment could not be started: {exc}")
            return redirect('payments:checkout', course_slug=order.course.slug)

    if gateway == 'shurjopay':
        callback_urls = {
            'return_url': request.build_absolute_uri(reverse('payments:shurjopay_return')),
            'cancel_url': request.build_absolute_uri(reverse('payments:shurjopay_cancel')),
        }
        try:
            session_info = initiate_shurjopay_session(
                order,
                callback_urls,
                client_ip=_get_client_ip(request),
            )
            return redirect(session_info['checkout_url'])
        except ShurjoPayError as exc:
            messages.error(request, f"shurjoPay payment could not be started: {exc}")
            return redirect('payments:checkout', course_slug=order.course.slug)

    if gateway in MANUAL_GATEWAY_CODES:
        return _apply_no_store_headers(
            redirect('payments:gateway_portal', order_id=order.order_id, gateway=gateway)
        )

    messages.error(request, "Please select a supported payment gateway option.")
    return _apply_no_store_headers(
        redirect(f"{reverse('payments:checkout', args=[order.course.slug])}?sid={order.order_id}")
    )


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def gateway_portal(request, order_id, gateway):
    """
    Payment portal for manual / direct Send Money gateways (bKash, Stripe, Sandbox).
    Displays the Send Money Number and collects the student's Sender Number and Transaction ID.
    """
    if not is_student_user(request.user):
        return deny_role_redirect(
            request,
            "Only student accounts can complete course payments.",
            'courses:course_list',
        )

    gateway_cfg = get_manual_gateway_config(gateway)
    if gateway_cfg is None:
        return _render_payment_not_found(request)

    order = (
        Order.objects.select_related('course', 'course__instructor', 'coupon')
        .filter(order_id=order_id, user=request.user)
        .first()
    )
    if order is None:
        return _render_payment_not_found(request)

    if order.status == Order.Status.COMPLETED or Enrollment.objects.filter(
        student=request.user, course=order.course
    ).exists():
        messages.info(request, f"Payment already completed for '{order.course.title}'.")
        return _apply_no_store_headers(redirect('courses:course_list'))

    if order.status == Order.Status.REFUNDED or _expire_order_if_timed_out(order):
        return _render_payment_not_found(request, course=order.course, order=order)

    sender_number = (getattr(request.user, 'phone_number', '') or '').strip() if request.method == 'GET' else ''
    transaction_id = ''
    errors = {}

    if request.method == 'POST':
        portal_url = reverse('payments:gateway_portal', args=[order.order_id, gateway_cfg['code']])
        step_up = require_step_up_otp_redirect(
            request,
            action_label=f"Authorize payment for '{order.course.title}'",
            next_url=portal_url,
        )
        if step_up:
            return step_up

        sender_number, transaction_id, errors = validate_manual_payment_submission(
            request.POST.get('sender_number', ''),
            request.POST.get('transaction_id', ''),
            exclude_order_pk=order.pk,
        )
        if not errors:
            complete_order_from_gateway(
                order=order,
                gateway=gateway_cfg['code'],
                transaction_ref=transaction_id,
                payload={
                    'stage': 'manual_verified',
                    'gateway_label': gateway_cfg['name'],
                    'send_money_number': gateway_cfg['send_money_number'],
                    'sender_number': sender_number,
                    'transaction_id': transaction_id,
                    'submitted_at': timezone.now().isoformat(),
                    'amount': str(order.final_amount),
                    'currency': 'USD',
                    'status': 'SUCCESS',
                    'buyer_email': request.user.email,
                },
            )
            _mark_post_payment_navigation(request, order)
            messages.success(
                request,
                f"Payment confirmed (TrxID: {transaction_id})! You have unlocked '{order.course.title}'.",
            )
            return _apply_no_store_headers(redirect('payments:order_invoice', order_id=order.order_id))

    response = render(
        request,
        'payments/gateway_portal.html',
        {
            'order': order,
            'course': order.course,
            'gateway_cfg': gateway_cfg,
            'remaining_session_seconds': order.remaining_session_seconds,
            'session_timeout_minutes': max(1, order.get_session_timeout_seconds() // 60),
            'home_url': reverse('courses:course_list'),
            'sender_number': sender_number,
            'transaction_id': transaction_id,
            'errors': errors,
        },
    )
    return _apply_no_store_headers(response)


def _respond_gateway_result(
    request,
    order,
    result_status,
    redirect_url,
    message_text,
    error_message='',
    gateway_name='SSLCommerz',
):
    """
    Redirect back to invoice/checkout when the user session cookie is present;
    otherwise render a 200 status page so cross-site gateway redirects don't hit login redirects.
    """
    if request.user.is_authenticated and (request.user.id == order.user_id or is_admin_user(request.user)):
        if result_status == 'success':
            _mark_post_payment_navigation(request, order)
            messages.success(request, message_text)
        elif result_status == 'cancelled':
            messages.info(request, message_text)
        else:
            messages.error(request, message_text)
        return _apply_no_store_headers(redirect(redirect_url))

    response = render(request, 'payments/sslcommerz_result.html', {
        'order': order,
        'result_status': result_status,
        'error_message': error_message,
        'gateway_name': gateway_name,
        'home_url': reverse('courses:course_list'),
    })
    return _apply_no_store_headers(response)


_respond_sslcommerz_result = _respond_gateway_result


@csrf_exempt
@require_http_methods(['POST', 'GET'])
def sslcommerz_success(request):
    """Handle SSLCommerz browser redirect after successful payment authorization."""
    data = _extract_callback_data(request)
    tran_id = (data.get('tran_id') or '').strip()
    val_id = (data.get('val_id') or '').strip()
    order_hint = (data.get('value_a') or '').strip()
    order = find_order_by_tran_id(tran_id, order_id_hint=order_hint)

    if not order:
        messages.error(request, "Could not locate the matching order for this payment.")
        return redirect('courses:course_list')

    invoice_url = reverse('payments:order_invoice', args=[order.order_id])
    checkout_url = reverse('payments:checkout', args=[order.course.slug])

    if order.status == Order.Status.COMPLETED:
        Enrollment.objects.get_or_create(student=order.user, course=order.course)
        return _respond_sslcommerz_result(
            request,
            order,
            'success',
            invoice_url,
            f"Payment confirmed! You have unlocked '{order.course.title}'.",
        )

    try:
        verify_and_complete_sslcommerz_order(
            order=order,
            tran_id=tran_id,
            val_id=val_id,
            callback_payload=data,
        )
    except SSLCommerzError as exc:
        err = f"Payment verification failed: {exc}"
        return _respond_sslcommerz_result(request, order, 'failed', checkout_url, err, error_message=err)

    return _respond_sslcommerz_result(
        request,
        order,
        'success',
        invoice_url,
        f"SSLCommerz payment confirmed! You have unlocked '{order.course.title}'.",
    )


@csrf_exempt
@require_http_methods(['POST', 'GET'])
def sslcommerz_fail(request):
    """Handle failed SSLCommerz payment callback."""
    data = _extract_callback_data(request)
    tran_id = (data.get('tran_id') or '').strip()
    order = find_order_by_tran_id(tran_id, order_id_hint=(data.get('value_a') or '').strip())

    if not order:
        messages.error(request, "SSLCommerz payment failed.")
        return redirect('courses:course_list')

    if order.status == Order.Status.PENDING:
        order.status = Order.Status.FAILED
        order.save(update_fields=['status', 'updated_at'])
        PaymentTransaction.objects.create(
            order=order,
            gateway='sslcommerz',
            transaction_reference=tran_id or order.order_id,
            payload={'stage': 'failed', 'callback': data},
        )

    msg = "SSLCommerz payment failed or was declined. Please try again."
    return _respond_sslcommerz_result(
        request,
        order,
        'failed',
        reverse('payments:checkout', args=[order.course.slug]),
        msg,
        error_message=msg,
    )


@csrf_exempt
@require_http_methods(['POST', 'GET'])
def sslcommerz_cancel(request):
    """Handle customer-cancelled SSLCommerz checkout callback."""
    data = _extract_callback_data(request)
    tran_id = (data.get('tran_id') or '').strip()
    order = find_order_by_tran_id(tran_id, order_id_hint=(data.get('value_a') or '').strip())

    if not order:
        messages.info(request, "SSLCommerz checkout was cancelled.")
        return redirect('courses:course_list')

    if order.status == Order.Status.PENDING:
        PaymentTransaction.objects.create(
            order=order,
            gateway='sslcommerz',
            transaction_reference=tran_id or order.order_id,
            payload={'stage': 'cancelled', 'callback': data},
        )

    return _respond_sslcommerz_result(
        request,
        order,
        'cancelled',
        reverse('payments:checkout', args=[order.course.slug]),
        "Payment cancelled. You can choose a gateway and retry anytime.",
    )


@csrf_exempt
@require_POST
def sslcommerz_ipn(request):
    """Handle asynchronous SSLCommerz Instant Payment Notification (IPN) server POST."""
    data = _extract_callback_data(request)
    tran_id = (data.get('tran_id') or '').strip()
    val_id = (data.get('val_id') or '').strip()
    order = find_order_by_tran_id(tran_id, order_id_hint=(data.get('value_a') or '').strip())

    if not order or not val_id:
        return JsonResponse({'status': 'error', 'message': 'Invalid order or missing val_id.'}, status=400)

    try:
        _, newly_completed = verify_and_complete_sslcommerz_order(
            order=order,
            tran_id=tran_id,
            val_id=val_id,
            callback_payload=data,
        )
    except SSLCommerzError as exc:
        return JsonResponse({'status': 'error', 'message': str(exc)}, status=400)

    return JsonResponse({'status': 'ok', 'order_id': order.order_id, 'newly_completed': newly_completed})


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def shurjopay_return(request):
    """Handle shurjoPay return redirect after customer completes or cancels checkout."""
    data = _extract_callback_data(request)
    sp_order_id = str(data.get('order_id') or data.get('sp_order_id') or '').strip()
    order = find_order_by_shurjopay_id(sp_order_id)

    if order and order.status == Order.Status.COMPLETED:
        Enrollment.objects.get_or_create(student=order.user, course=order.course)
        return _respond_gateway_result(
            request,
            order,
            'success',
            reverse('payments:order_invoice', args=[order.order_id]),
            f"shurjoPay payment confirmed! You have unlocked '{order.course.title}'.",
            gateway_name='shurjoPay',
        )

    try:
        completed_order, _, _ = verify_and_complete_shurjopay_order(
            sp_order_id,
            order=order,
            callback_payload=data,
        )
    except ShurjoPayError as exc:
        if not order and sp_order_id:
            order = find_order_by_shurjopay_id(sp_order_id)
        if not order:
            if exc.is_cancelled:
                messages.info(request, "shurjoPay checkout was cancelled.")
            else:
                messages.error(request, f"shurjoPay payment could not be verified: {exc}")
            return redirect('courses:course_list')

        checkout_url = reverse('payments:checkout', args=[order.course.slug])
        if exc.is_cancelled:
            if order.status == Order.Status.PENDING:
                PaymentTransaction.objects.create(
                    order=order,
                    gateway='shurjopay',
                    transaction_reference=sp_order_id or order.order_id,
                    payload={'stage': 'cancelled', 'callback': data},
                )
            return _respond_gateway_result(
                request,
                order,
                'cancelled',
                checkout_url,
                "shurjoPay checkout was cancelled. You can choose a gateway and retry anytime.",
                gateway_name='shurjoPay',
            )

        if order.status == Order.Status.PENDING:
            order.status = Order.Status.FAILED
            order.save(update_fields=['status', 'updated_at'])
            PaymentTransaction.objects.create(
                order=order,
                gateway='shurjopay',
                transaction_reference=sp_order_id or order.order_id,
                payload={'stage': 'failed', 'error': str(exc), 'callback': data},
            )
        err = f"shurjoPay verification failed: {exc}"
        return _respond_gateway_result(
            request,
            order,
            'failed',
            checkout_url,
            err,
            error_message=err,
            gateway_name='shurjoPay',
        )

    return _respond_gateway_result(
        request,
        completed_order,
        'success',
        reverse('payments:order_invoice', args=[completed_order.order_id]),
        f"shurjoPay payment confirmed! You have unlocked '{completed_order.course.title}'.",
        gateway_name='shurjoPay',
    )


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def shurjopay_cancel(request):
    """Handle customer-cancelled shurjoPay checkout callback."""
    data = _extract_callback_data(request)
    sp_order_id = str(data.get('order_id') or data.get('sp_order_id') or '').strip()
    order = find_order_by_shurjopay_id(sp_order_id)

    if not order:
        messages.info(request, "shurjoPay checkout was cancelled.")
        return redirect('courses:course_list')

    if order.status == Order.Status.PENDING:
        PaymentTransaction.objects.create(
            order=order,
            gateway='shurjopay',
            transaction_reference=sp_order_id or order.order_id,
            payload={'stage': 'cancelled', 'callback': data},
        )

    return _respond_gateway_result(
        request,
        order,
        'cancelled',
        reverse('payments:checkout', args=[order.course.slug]),
        "shurjoPay payment cancelled. You can choose a gateway and retry anytime.",
        gateway_name='shurjoPay',
    )


@csrf_exempt
@require_POST
def shurjopay_ipn(request):
    """Handle asynchronous shurjoPay Instant Payment Notification (IPN) callback."""
    data = _extract_callback_data(request)
    sp_order_id = str(data.get('order_id') or data.get('sp_order_id') or '').strip()
    if not sp_order_id:
        return JsonResponse({'status': 'error', 'message': 'Missing shurjoPay order_id.'}, status=400)

    try:
        completed_order, newly_completed, _ = verify_and_complete_shurjopay_order(
            sp_order_id,
            callback_payload=data,
        )
    except ShurjoPayError as exc:
        return JsonResponse({'status': 'error', 'message': str(exc)}, status=400)

    return JsonResponse({
        'status': 'ok',
        'order_id': completed_order.order_id,
        'newly_completed': newly_completed,
    })


@login_required
@never_cache
def order_invoice(request, order_id):
    """
    Displays a formal, printable invoice for course purchase records.
    """
    order = get_object_or_404(
        Order.objects.select_related('user', 'course', 'course__instructor', 'coupon'),
        order_id=order_id,
    )

    is_buyer = order.user == request.user
    is_manager = is_course_manager(request.user, order.course)

    if not is_buyer and not is_manager:
        messages.error(request, "Permission denied.")
        return redirect('courses:course_list')

    referer = request.META.get('HTTP_REFERER') or ''
    last_paid = request.session.get('last_paid_order_id') if hasattr(request, 'session') else None
    is_post_payment = (
        order.status == Order.Status.COMPLETED
        and is_buyer
        and last_paid == order.order_id
        and '/payments/history/' not in referer
    )
    if '/payments/history/' in referer and last_paid == order.order_id and hasattr(request, 'session'):
        request.session.pop('last_paid_order_id', None)

    txs = list(order.transactions.all().order_by('-created_at'))
    latest_tx = txs[0] if txs else None
    refund_tx = next((tx for tx in txs if (tx.payload or {}).get('type') == 'REFUND'), None)
    settlement_gateway = _get_settlement_gateway(order)
    response = render(request, 'payments/invoice.html', {
        'order': order,
        'course': order.course,
        'student': order.user,
        'instructor': order.course.instructor,
        'latest_tx': latest_tx,
        'refund_tx': refund_tx,
        'settlement_gateway': settlement_gateway,
        'can_refund': is_manager and order.status == Order.Status.COMPLETED,
        'is_post_payment': is_post_payment,
        'home_url': reverse('courses:course_list'),
    })
    if is_post_payment:
        return _apply_no_store_headers(response)
    return response


def _safe_next_url(request, fallback_url):
    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return next_url
    return fallback_url


@login_required
def refund_list(request):
    """Instructor and Admin console to issue SSLCommerz/gateway refunds and inspect refund statuses."""
    if not (is_admin_user(request.user) or is_instructor_user(request.user)):
        return deny_role_redirect(
            request,
            "Only instructors and administrators can manage course refunds.",
        )

    is_admin = is_admin_user(request.user)
    orders_qs = (
        Order.objects.select_related('user', 'course', 'course__instructor')
        .prefetch_related('transactions')
        .filter(status__in=[Order.Status.COMPLETED, Order.Status.REFUNDED])
        .order_by('-updated_at')
    )
    if not is_admin:
        orders_qs = orders_qs.filter(course__instructor=request.user)

    refundable_orders = []
    refunded_rows = []
    for ord_obj in orders_qs[:60]:
        gateway = _get_settlement_gateway(ord_obj)
        refund_tx = next(
            (tx for tx in ord_obj.transactions.all() if (tx.payload or {}).get('type') == 'REFUND'),
            None,
        )
        if ord_obj.status == Order.Status.COMPLETED:
            refundable_orders.append({
                'order': ord_obj,
                'gateway': gateway,
                'has_bank_tran_id': bool(extract_bank_tran_id(ord_obj)) if gateway == 'sslcommerz' else False,
            })
        elif ord_obj.status == Order.Status.REFUNDED:
            refunded_rows.append({
                'order': ord_obj,
                'gateway': gateway,
                'refund_tx': refund_tx,
                'refund_ref_id': (refund_tx.payload or {}).get('refund_ref_id', '') if refund_tx else '',
                'refund_status': (refund_tx.payload or {}).get('status', 'REFUNDED') if refund_tx else 'REFUNDED',
            })

    return render(request, 'payments/refund_list.html', {
        'refundable_orders': refundable_orders,
        'refunded_rows': refunded_rows,
        'sslcommerz_configured': is_sslcommerz_configured(),
        'is_admin': is_admin,
    })


@login_required
@require_POST
def refund_order(request, order_id):
    """Issue a full or partial refund for a completed order (calls SSLCommerz Refund API if paid via SSLCommerz)."""
    order = get_object_or_404(
        Order.objects.select_related('user', 'course', 'course__instructor'),
        order_id=order_id,
    )
    if not is_course_manager(request.user, order.course):
        return deny_role_redirect(
            request,
            "Permission denied. You can only issue refunds for your own courses.",
        )

    fallback = reverse('payments:order_invoice', args=[order.order_id])
    redirect_to = _safe_next_url(request, fallback)

    if order.status == Order.Status.REFUNDED:
        messages.info(request, f"Order {order.order_id} has already been refunded.", extra_tags='popup-only')
        return redirect(redirect_to)

    if order.status != Order.Status.COMPLETED:
        messages.error(request, "Only completed orders can be refunded.", extra_tags='popup-only')
        return redirect(redirect_to)

    step_up = require_step_up_otp_redirect(
        request,
        action_label=f"Issue refund for {order.order_id}",
        next_url=redirect_to,
    )
    if step_up:
        return step_up

    raw_amount = (request.POST.get('refund_amount') or '').strip()
    refund_amount = None
    if raw_amount:
        try:
            refund_amount = Decimal(raw_amount)
        except (InvalidOperation, ValueError):
            messages.error(request, "Invalid refund amount entered.", extra_tags='popup-only')
            return redirect(redirect_to)

    reason = (request.POST.get('refund_reason') or '').strip()

    try:
        updated_order, refunded, refund_tx = refund_order_via_gateway(
            order,
            reason=reason,
            refund_amount=refund_amount,
            approved_by=request.user,
            notify_student=True,
        )
    except SSLCommerzError as exc:
        messages.error(request, f"SSLCommerz refund failed: {exc}", extra_tags='popup-only')
        return redirect(redirect_to)

    if refunded and refund_tx:
        ref_code = refund_tx.transaction_reference
        amt_str = (refund_tx.payload or {}).get('amount', str(updated_order.final_amount))
        gw_label = refund_tx.get_gateway_display()
        messages.success(
            request,
            f"Refund of ${amt_str} initiated via {gw_label} (Ref: {ref_code}).",
            extra_tags='popup-only',
        )
    else:
        messages.info(request, f"No additional refund was needed for {order.order_id}.", extra_tags='popup-only')
    return redirect(redirect_to)


@login_required
@require_http_methods(['GET', 'POST'])
def check_refund_status(request, order_id):
    """Query SSLCommerz Merchant API for live status of an initiated refund."""
    order = get_object_or_404(
        Order.objects.select_related('user', 'course', 'course__instructor'),
        order_id=order_id,
    )
    if order.user_id != request.user.id and not is_course_manager(request.user, order.course):
        messages.error(request, "Permission denied.")
        return redirect('courses:course_list')

    fallback = reverse('payments:order_invoice', args=[order.order_id])
    redirect_to = _safe_next_url(request, fallback)

    refund_tx = next(
        (
            tx for tx in order.transactions.filter(gateway='sslcommerz').order_by('-created_at')
            if (tx.payload or {}).get('type') == 'REFUND'
        ),
        None,
    )
    refund_ref_id = ''
    if refund_tx:
        refund_ref_id = (refund_tx.payload or {}).get('refund_ref_id') or refund_tx.transaction_reference

    if not refund_ref_id:
        messages.warning(request, "No SSLCommerz refund reference ID found for this order.", extra_tags='popup-only')
        return redirect(redirect_to)

    try:
        status_payload = query_sslcommerz_refund_status(refund_ref_id)
    except SSLCommerzError as exc:
        messages.error(request, f"Could not check SSLCommerz refund status: {exc}", extra_tags='popup-only')
        return redirect(redirect_to)

    live_status = (status_payload.get('status') or 'unknown').upper()
    updated_payload = dict(refund_tx.payload or {})
    updated_payload['status'] = live_status
    updated_payload['latest_status_response'] = status_payload
    updated_payload['status_checked_at'] = timezone.now().isoformat()
    refund_tx.payload = updated_payload
    refund_tx.save(update_fields=['payload'])

    messages.info(request, f"SSLCommerz Refund ({refund_ref_id}) status: {live_status}.", extra_tags='popup-only')
    return redirect(redirect_to)


@login_required
def student_order_history(request):
    """
    Lists past orders and invoices for the logged in student.
    """
    if not is_student_user(request.user):
        return deny_role_redirect(
            request,
            "Order history is available only for student accounts.",
        )

    orders = Order.objects.filter(
        user=request.user
    ).select_related('course').order_by('-created_at')

    return render(request, 'payments/order_history.html', {
        'orders': orders,
    })


def _is_coupon_admin(user):
    return is_admin_user(user)


def _is_coupon_instructor(user):
    return is_instructor_user(user)


def _can_manage_coupons(user):
    return _is_coupon_admin(user) or _is_coupon_instructor(user)


def _user_can_edit_coupon(user, coupon):
    if _is_coupon_admin(user):
        return True
    if coupon.created_by == user:
        return True
    if coupon.course and coupon.course.instructor == user:
        return True
    return False


@login_required
def coupon_list(request):
    """
    Promotional Coupon Management console.
    Instructors view coupons for their own courses; Admins view and manage all coupons.
    """
    if not _can_manage_coupons(request.user):
        messages.error(request, "Permission denied. Only instructors and administrators can manage coupons.")
        return redirect('dashboard:index')

    is_admin = _is_coupon_admin(request.user)

    if is_admin:
        coupons = Coupon.objects.select_related('course', 'course__instructor', 'created_by').all()
    else:
        coupons = Coupon.objects.select_related('course', 'created_by').filter(
            models.Q(created_by=request.user) | models.Q(course__instructor=request.user)
        ).distinct()

    # Search filter
    q = request.GET.get('q', '').strip()
    if q:
        coupons = coupons.filter(
            models.Q(code__icontains=q) | models.Q(course__title__icontains=q)
        )

    # Status filter
    status_filter = request.GET.get('status', 'all')
    now = timezone.now()
    if status_filter == 'active':
        coupons = coupons.filter(is_active=True).filter(
            models.Q(valid_until__isnull=True) | models.Q(valid_until__gte=now)
        ).filter(used_count__lt=models.F('max_uses'))
    elif status_filter == 'inactive':
        coupons = coupons.filter(is_active=False)
    elif status_filter == 'expired':
        coupons = coupons.filter(valid_until__lt=now)

    total_coupons = coupons.count()
    active_coupons = sum(1 for c in coupons if c.is_active and not c.is_expired and c.used_count < c.max_uses)
    total_redemptions = sum(c.used_count for c in coupons)

    return render(request, 'payments/coupon_list.html', {
        'coupons': coupons,
        'is_admin': is_admin,
        'q': q,
        'status_filter': status_filter,
        'total_coupons': total_coupons,
        'active_coupons': active_coupons,
        'total_redemptions': total_redemptions,
    })


@login_required
def coupon_create(request):
    """
    Creates a new promotional coupon.
    Instructors can assign to their own courses; Admins can create site-wide or course-specific coupons.
    """
    if not _can_manage_coupons(request.user):
        messages.error(request, "Permission denied.")
        return redirect('dashboard:index')

    is_admin = _is_coupon_admin(request.user)

    if request.method == 'POST':
        form = CouponForm(request.POST, user=request.user)
        if form.is_valid():
            coupon = form.save(commit=False)
            coupon.created_by = request.user
            coupon.save()
            messages.success(request, f"Coupon '{coupon.code}' created successfully!")
            return redirect('payments:coupon_list')
    else:
        initial = {'is_active': True, 'max_uses': 100, 'discount_percent': 20}
        course_id = request.GET.get('course_id')
        if course_id:
            try:
                course = Course.objects.get(pk=course_id)
                if is_admin or course.instructor == request.user:
                    initial['course'] = course
            except Course.DoesNotExist:
                pass
        form = CouponForm(initial=initial, user=request.user)

    return render(request, 'payments/coupon_form.html', {
        'form': form,
        'is_edit': False,
        'is_admin': is_admin,
    })


@login_required
def coupon_edit(request, coupon_id):
    """
    Updates an existing promotional coupon.
    """
    coupon = get_object_or_404(Coupon.objects.select_related('course'), pk=coupon_id)
    if not _user_can_edit_coupon(request.user, coupon):
        messages.error(request, "Permission denied. You cannot edit this coupon.")
        return redirect('payments:coupon_list')

    is_admin = _is_coupon_admin(request.user)

    if request.method == 'POST':
        form = CouponForm(request.POST, instance=coupon, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, f"Coupon '{coupon.code}' updated successfully.")
            return redirect('payments:coupon_list')
    else:
        form = CouponForm(instance=coupon, user=request.user)

    return render(request, 'payments/coupon_form.html', {
        'form': form,
        'coupon': coupon,
        'is_edit': True,
        'is_admin': is_admin,
    })


@login_required
@require_POST
def coupon_toggle_status(request, coupon_id):
    """
    Quickly toggles a coupon's is_active status.
    """
    coupon = get_object_or_404(Coupon.objects.select_related('course'), pk=coupon_id)
    if not _user_can_edit_coupon(request.user, coupon):
        messages.error(request, "Permission denied.")
        return redirect('payments:coupon_list')

    coupon.is_active = not coupon.is_active
    coupon.save(update_fields=['is_active'])
    status_str = "activated" if coupon.is_active else "deactivated"
    messages.success(request, f"Coupon '{coupon.code}' has been {status_str}.")
    return redirect('payments:coupon_list')


@login_required
@require_POST
def coupon_delete(request, coupon_id):
    """
    Deletes a promotional coupon.
    """
    coupon = get_object_or_404(Coupon.objects.select_related('course'), pk=coupon_id)
    if not _user_can_edit_coupon(request.user, coupon):
        messages.error(request, "Permission denied.")
        return redirect('payments:coupon_list')

    code = coupon.code
    coupon.delete()
    messages.success(request, f"Coupon '{code}' has been deleted.")
    return redirect('payments:coupon_list')
