import uuid
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.db import models, transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from discussions.models import Notification
from enrollments.models import Enrollment
from payments.models import Coupon, Order, PaymentTransaction, RevenueLedger

User = get_user_model()


def get_primary_admin_account():
    """Return the primary active administrator account receiving platform revenue."""
    return (
        User.objects.filter(models.Q(role='admin') | models.Q(is_superuser=True), is_active=True)
        .order_by('id')
        .first()
    )


def get_all_admin_accounts():
    """Return all active administrator accounts."""
    return list(
        User.objects.filter(models.Q(role='admin') | models.Q(is_superuser=True), is_active=True)
        .distinct()
        .order_by('id')
    )


def notify_instructor_course_purchase(
    student,
    course,
    amount=None,
    coupon_code=None,
    instructor_share=None,
    admin_share=None,
):
    """Send in-app notifications to the course instructor (and admins on paid purchases)."""
    student_name = student.get_full_name() or student.username
    if course.instructor_id != student.id:
        if coupon_code and amount == Decimal('0.00'):
            title = f"{student_name} purchased '{course.title}' with coupon {coupon_code} ($0.00)"
        elif amount is not None and amount > Decimal('0.00'):
            if instructor_share is not None:
                title = (
                    f"{student_name} bought '{course.title}' (${amount}) — "
                    f"Your 90% share: ${instructor_share}"
                )
            else:
                title = f"{student_name} bought '{course.title}' (${amount})"
        else:
            title = f"{student_name} enrolled in '{course.title}' (Free)"
        Notification.objects.create(
            recipient=course.instructor,
            title=title[:200],
            link=reverse('courses:course_detail', kwargs={'slug': course.slug}),
        )

    if amount is not None and amount > Decimal('0.00'):
        share_i = instructor_share if instructor_share is not None else Order.compute_revenue_split(amount)[1]
        share_a = admin_share if admin_share is not None else (amount - share_i)
        admin_title = (
            f"Purchase settled: {student_name} paid ${amount} for '{course.title}' "
            f"(Admin 10%: ${share_a}, Instructor 90%: ${share_i})"
        )
        for admin_user in get_all_admin_accounts():
            if admin_user.id in {student.id, course.instructor_id}:
                continue
            Notification.objects.create(
                recipient=admin_user,
                title=admin_title[:200],
                link=reverse('dashboard:admin_dashboard'),
            )


def complete_order_from_gateway(order, gateway, transaction_ref, payload=None):
    """
    Atomically and idempotently mark an Order completed, apply the 90%/10% money distribution
    policy (student -> admin -> 90% to instructor), record ledger & transaction logs,
    increment coupon usage once, create Enrollment, and notify instructor + admins.
    Returns (order, newly_completed_bool).
    """
    with transaction.atomic():
        locked_order = (
            Order.objects.select_for_update()
            .select_related('user', 'course', 'course__instructor', 'coupon')
            .get(pk=order.pk)
        )
        if locked_order.status == Order.Status.COMPLETED:
            Enrollment.objects.get_or_create(student=locked_order.user, course=locked_order.course)
            return locked_order, False

        admin_share, instructor_share = Order.compute_revenue_split(locked_order.final_amount)
        locked_order.status = Order.Status.COMPLETED
        locked_order.transaction_id = transaction_ref
        locked_order.admin_share_amount = admin_share
        locked_order.instructor_share_amount = instructor_share
        locked_order.save(
            update_fields=[
                'status',
                'transaction_id',
                'admin_share_amount',
                'instructor_share_amount',
                'updated_at',
            ]
        )

        PaymentTransaction.objects.create(
            order=locked_order,
            gateway=gateway,
            transaction_reference=transaction_ref,
            payload=payload or {},
        )

        if locked_order.final_amount > Decimal('0.00'):
            admin_account = get_primary_admin_account()
            instructor_account = locked_order.course.instructor

            RevenueLedger.objects.create(
                order=locked_order,
                from_user=locked_order.user,
                to_user=admin_account,
                entry_type=RevenueLedger.EntryType.STUDENT_TO_ADMIN,
                amount=locked_order.final_amount,
                note=f"Student payment to Admin account ({gateway.upper()})",
            )

            if admin_account and admin_share > Decimal('0.00'):
                User.objects.filter(pk=admin_account.pk).update(
                    wallet_balance=F('wallet_balance') + admin_share
                )

            if instructor_share > Decimal('0.00'):
                RevenueLedger.objects.create(
                    order=locked_order,
                    from_user=admin_account,
                    to_user=instructor_account,
                    entry_type=RevenueLedger.EntryType.ADMIN_TO_INSTRUCTOR,
                    amount=instructor_share,
                    note="90% instructor payout split from Admin account",
                )
                User.objects.filter(pk=instructor_account.pk).update(
                    wallet_balance=F('wallet_balance') + instructor_share
                )

        if locked_order.coupon_id:
            Coupon.objects.filter(pk=locked_order.coupon_id).update(used_count=F('used_count') + 1)

        Enrollment.objects.get_or_create(student=locked_order.user, course=locked_order.course)
        notify_instructor_course_purchase(
            locked_order.user,
            locked_order.course,
            amount=locked_order.final_amount,
            instructor_share=instructor_share,
            admin_share=admin_share,
        )
        from lms_project.email_service import send_on_commit, send_purchase_receipt_email

        send_on_commit(send_purchase_receipt_email, locked_order)
        return locked_order, True


def _get_settlement_gateway(order):
    """Identify the payment gateway that settled the order (sslcommerz/mock/stripe/bkash)."""
    txs = sorted(order.transactions.all(), key=lambda t: (t.created_at, t.id), reverse=True)
    for tx in txs:
        payload = tx.payload or {}
        if payload.get('type') == 'REFUND':
            continue
        if payload.get('stage') in ('initiated', 'failed', 'cancelled'):
            continue
        return tx.gateway
    for tx in txs:
        if (tx.payload or {}).get('type') != 'REFUND':
            return tx.gateway
    return 'mock'


def remit_instructor_share_to_admin(order, withdrawal_request, approved_by=None):
    """
    Stage 1 of refund workflow: Instructor accepts the refund and pays their 90% revenue
    share back to the Admin account so Admin holds 100% ready to refund the student.
    Returns (instructor_share, admin_share).
    """
    with transaction.atomic():
        locked_order = (
            Order.objects.select_for_update()
            .select_related('course', 'course__instructor')
            .get(pk=order.pk)
        )
        instructor_share = locked_order.instructor_share_amount
        if instructor_share <= Decimal('0.00') and locked_order.final_amount > Decimal('0.00'):
            _, instructor_share = Order.compute_revenue_split(locked_order.final_amount)
        admin_share = max(Decimal('0.00'), Decimal(str(locked_order.final_amount)) - instructor_share)

        already_remitted = RevenueLedger.objects.filter(
            order=locked_order,
            withdrawal_request=withdrawal_request,
            entry_type=RevenueLedger.EntryType.INSTRUCTOR_TO_ADMIN,
        ).exists()
        if already_remitted or instructor_share <= Decimal('0.00'):
            return instructor_share, admin_share

        admin_account = get_primary_admin_account()
        instructor_account = locked_order.course.instructor

        User.objects.filter(pk=instructor_account.pk).update(
            wallet_balance=F('wallet_balance') - instructor_share
        )
        if admin_account:
            User.objects.filter(pk=admin_account.pk).update(
                wallet_balance=F('wallet_balance') + instructor_share
            )

        RevenueLedger.objects.create(
            order=locked_order,
            withdrawal_request=withdrawal_request,
            from_user=instructor_account,
            to_user=admin_account,
            entry_type=RevenueLedger.EntryType.INSTRUCTOR_TO_ADMIN,
            amount=instructor_share,
            note=f"Instructor remitted 90% share to Admin ({approved_by.username if approved_by else instructor_account.username})",
        )
        return instructor_share, admin_share


def refund_order_via_gateway(
    order,
    reason='',
    refund_amount=None,
    approved_by=None,
    withdrawal_request_id=None,
    notify_student=True,
    instructor_already_remitted=False,
):
    """
    Refund a completed order via its original payment gateway (calling SSLCommerz Refund API
    for SSLCommerz orders), update Admin/Instructor accounts via RevenueLedger, mark Order
    REFUNDED (when fully refunded), and remove student Enrollment.
    Raises SSLCommerzError if SSLCommerz rejects the refund.
    Returns (order, newly_refunded_bool, refund_transaction).
    """
    from .sslcommerz import SSLCommerzError, initiate_sslcommerz_refund

    with transaction.atomic():
        locked_order = (
            Order.objects.select_for_update()
            .select_related('user', 'course', 'course__instructor')
            .get(pk=order.pk)
        )
        if locked_order.status == Order.Status.REFUNDED:
            return locked_order, False, None
        if locked_order.status != Order.Status.COMPLETED:
            return locked_order, False, None

        already_refunded = sum(
            (
                Decimal(str((tx.payload or {}).get('amount', '0')))
                for tx in locked_order.transactions.all()
                if (tx.payload or {}).get('type') == 'REFUND'
            ),
            Decimal('0.00'),
        )
        remaining = max(Decimal('0.00'), Decimal(str(locked_order.final_amount)) - already_refunded).quantize(Decimal('0.01'))
        target_raw = remaining if refund_amount is None else refund_amount
        refund_dec = Decimal(str(target_raw)).quantize(Decimal('0.01'))
        if refund_dec <= Decimal('0.00') or refund_dec > remaining:
            raise SSLCommerzError(f"Refundable remaining amount is {remaining}.")

        gateway = _get_settlement_gateway(locked_order)
        remarks = (reason or f"Course refund for {locked_order.order_id}").strip()

        if gateway == 'sslcommerz':
            gw_res = initiate_sslcommerz_refund(
                locked_order,
                refund_amount=refund_dec,
                refund_remarks=remarks,
                refe_id=f"REF-{locked_order.order_id}-{uuid.uuid4().hex[:6].upper()}",
            )
            refund_ref = gw_res.get('refund_ref_id') or f"REFUND-{uuid.uuid4().hex[:10].upper()}"
            tx_payload = {
                'type': 'REFUND',
                'gateway': 'sslcommerz',
                'amount': gw_res['amount'],
                'currency': gw_res['currency'],
                'status': gw_res['status'].upper(),
                'refund_ref_id': gw_res.get('refund_ref_id', ''),
                'bank_tran_id': gw_res.get('bank_tran_id', ''),
                'trans_id': gw_res.get('trans_id', ''),
                'remarks': remarks,
                'sslcommerz_response': gw_res.get('raw', {}),
                'refunded_at': timezone.now().isoformat(),
                'approved_by': approved_by.username if approved_by else '',
                'withdrawal_request_id': withdrawal_request_id,
            }
        else:
            refund_ref = f"REFUND-{uuid.uuid4().hex[:10].upper()}"
            tx_payload = {
                'type': 'REFUND',
                'gateway': gateway,
                'amount': f"{refund_dec:.2f}",
                'currency': 'USD',
                'status': 'REFUNDED',
                'remarks': remarks,
                'refunded_at': timezone.now().isoformat(),
                'approved_by': approved_by.username if approved_by else '',
                'withdrawal_request_id': withdrawal_request_id,
            }

        refund_tx = PaymentTransaction.objects.create(
            order=locked_order,
            gateway=gateway,
            transaction_reference=refund_ref,
            payload=tx_payload,
        )

        # Ledger settlement for both accounts
        admin_account = get_primary_admin_account()
        instructor_account = locked_order.course.instructor
        _, inst_refund_part = Order.compute_revenue_split(refund_dec)

        if not instructor_already_remitted and inst_refund_part > Decimal('0.00'):
            User.objects.filter(pk=instructor_account.pk).update(
                wallet_balance=F('wallet_balance') - inst_refund_part
            )
            if admin_account:
                User.objects.filter(pk=admin_account.pk).update(
                    wallet_balance=F('wallet_balance') + inst_refund_part
                )
            RevenueLedger.objects.create(
                order=locked_order,
                withdrawal_request_id=withdrawal_request_id,
                from_user=instructor_account,
                to_user=admin_account,
                entry_type=RevenueLedger.EntryType.INSTRUCTOR_TO_ADMIN,
                amount=inst_refund_part,
                note="Instructor share remitted for refund",
            )

        if admin_account:
            User.objects.filter(pk=admin_account.pk).update(
                wallet_balance=F('wallet_balance') - refund_dec
            )
        RevenueLedger.objects.create(
            order=locked_order,
            withdrawal_request_id=withdrawal_request_id,
            from_user=admin_account,
            to_user=locked_order.user,
            entry_type=RevenueLedger.EntryType.ADMIN_TO_STUDENT,
            amount=refund_dec,
            note=f"Admin refunded student account ({gateway.upper()})",
        )

        is_full_refund = (already_refunded + refund_dec) >= Decimal(str(locked_order.final_amount)).quantize(Decimal('0.01'))
        if is_full_refund:
            locked_order.status = Order.Status.REFUNDED
            locked_order.save(update_fields=['status', 'updated_at'])
            Enrollment.objects.filter(student=locked_order.user, course=locked_order.course).delete()

        if notify_student:
            Notification.objects.create(
                recipient=locked_order.user,
                title=f"Refund of ${refund_dec} processed for '{locked_order.course.title}' ({refund_ref})."[:200],
                link=reverse('payments:order_history'),
            )

        return locked_order, True, refund_tx
