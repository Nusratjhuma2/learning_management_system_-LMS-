import json
import urllib.error
import urllib.request
import uuid
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db.models import Q

from payments.models import Order, PaymentTransaction
from .orders import complete_order_from_gateway
from .sslcommerz import _build_ssl_context


class ShurjoPayError(Exception):
    """Raised when shurjoPay authentication, initiation, or verification fails."""

    def __init__(self, message, *, is_cancelled=False):
        super().__init__(message)
        self.is_cancelled = is_cancelled


def get_shurjopay_config():
    """Return active shurjoPay configuration dictionary from Django settings."""
    is_sandbox = bool(getattr(settings, 'SHURJOPAY_IS_SANDBOX', True))
    base_url = 'https://sandbox.shurjopayment.com/api' if is_sandbox else 'https://engine.shurjopayment.com/api'
    return {
        'username': (getattr(settings, 'SHURJOPAY_USERNAME', '') or '').strip(),
        'password': (getattr(settings, 'SHURJOPAY_PASSWORD', '') or '').strip(),
        'prefix': (getattr(settings, 'SHURJOPAY_PREFIX', 'NOK') or 'NOK').strip(),
        'is_sandbox': is_sandbox,
        'currency': (getattr(settings, 'SHURJOPAY_CURRENCY', 'BDT') or 'BDT').strip().upper(),
        'token_url': getattr(settings, 'SHURJOPAY_TOKEN_URL', f'{base_url}/get_token'),
        'secret_pay_url': getattr(settings, 'SHURJOPAY_SECRET_PAY_URL', f'{base_url}/secret-pay'),
        'verification_url': getattr(settings, 'SHURJOPAY_VERIFICATION_URL', f'{base_url}/verification'),
    }


def is_shurjopay_configured(config=None):
    """Return True when shurjoPay merchant credentials and prefix are configured."""
    cfg = config or get_shurjopay_config()
    return bool(cfg.get('username') and cfg.get('password') and cfg.get('prefix'))


def _http_post_json(url, payload, headers=None, timeout=20):
    """Execute a JSON POST request using verified CA certificates."""
    req_headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    }
    if headers:
        req_headers.update(headers)

    encoded = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=encoded, headers=req_headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
            body = resp.read().decode('utf-8')
            return json.loads(body)
    except urllib.error.HTTPError as exc:
        detail = ''
        try:
            detail = exc.read().decode('utf-8', errors='replace')
        except Exception:
            detail = str(exc)
        raise ShurjoPayError(f"shurjoPay gateway HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ShurjoPayError(f"Could not communicate with shurjoPay gateway: {exc}") from exc


def authenticate_shurjopay(config=None):
    """Obtain a short-lived Bearer token and store_id from shurjoPay /get_token."""
    cfg = config or get_shurjopay_config()
    if not is_shurjopay_configured(cfg):
        raise ShurjoPayError(
            "shurjoPay credentials are not configured. Set SHURJOPAY_USERNAME and SHURJOPAY_PASSWORD in your .env file."
        )

    data = _http_post_json(
        cfg['token_url'],
        {
            'username': cfg['username'],
            'password': cfg['password'],
        },
    )
    token = (data.get('token') or '').strip()
    sp_code = str(data.get('sp_code', '')).strip()
    if not token or (sp_code and sp_code not in ('200', '1000')):
        reason = data.get('message') or f"shurjoPay authentication failed (sp_code={sp_code or 'unknown'})."
        raise ShurjoPayError(reason)

    return {
        'token': token,
        'store_id': data.get('store_id'),
        'execute_url': (data.get('execute_url') or cfg['secret_pay_url']).strip(),
        'raw': data,
    }


def build_shurjopay_payload(
    order,
    callback_urls,
    auth_data,
    merchant_order_id=None,
    client_ip='127.0.0.1',
    config=None,
):
    """Build shurjoPay v2 /secret-pay JSON payload for an Order."""
    cfg = config or get_shurjopay_config()
    user = order.user
    course = order.course
    cust_order_id = merchant_order_id or f"{cfg['prefix']}{uuid.uuid4().hex[:10].upper()}"

    customer_name = (user.get_full_name() or user.username or 'Customer Name').strip()
    customer_email = (user.email or 'customer@example.com').strip()
    customer_address = (getattr(user, 'address', '') or 'Dhaka').strip()
    customer_city = (getattr(user, 'city', '') or 'Dhaka').strip()
    customer_postcode = (getattr(user, 'postal_code', '') or '1000').strip()
    customer_phone = (getattr(user, 'phone_number', '') or '01711111111').strip()
    disc_percent = int(order.coupon.discount_percent) if getattr(order, 'coupon_id', None) else 0

    return {
        'prefix': cfg['prefix'],
        'token': auth_data['token'],
        'store_id': auth_data['store_id'],
        'return_url': callback_urls['return_url'],
        'cancel_url': callback_urls['cancel_url'],
        'amount': f"{order.final_amount:.2f}",
        'order_id': cust_order_id,
        'currency': cfg['currency'],
        'discount_amount': f"{order.discount_amount:.2f}",
        'disc_percent': disc_percent,
        'client_ip': (client_ip or '127.0.0.1').strip()[:45],
        'customer_name': customer_name[:50],
        'customer_phone': customer_phone[:20],
        'customer_email': customer_email[:50],
        'customer_address': customer_address[:100],
        'customer_city': customer_city[:50],
        'customer_post_code': customer_postcode[:30],
        'value1': order.order_id,
        'value2': str(user.id),
        'value3': (course.slug or '')[:100],
    }


def initiate_shurjopay_session(order, callback_urls, client_ip='127.0.0.1', config=None):
    """Authenticate with shurjoPay, initiate /secret-pay, and return the checkout URL."""
    cfg = config or get_shurjopay_config()
    auth_data = authenticate_shurjopay(config=cfg)

    merchant_order_id = f"{cfg['prefix']}{uuid.uuid4().hex[:10].upper()}"
    payload = build_shurjopay_payload(
        order,
        callback_urls,
        auth_data,
        merchant_order_id=merchant_order_id,
        client_ip=client_ip,
        config=cfg,
    )
    execute_url = auth_data.get('execute_url') or cfg['secret_pay_url']
    data = _http_post_json(
        execute_url,
        payload,
        headers={'Authorization': f"Bearer {auth_data['token']}"},
    )

    checkout_url = (data.get('checkout_url') or '').strip()
    sp_order_id = (data.get('sp_order_id') or '').strip()
    if not checkout_url or not sp_order_id:
        reason = data.get('message') or 'shurjoPay rejected the checkout session request.'
        raise ShurjoPayError(reason)

    order.transaction_id = sp_order_id
    order.save(update_fields=['transaction_id', 'updated_at'])

    PaymentTransaction.objects.create(
        order=order,
        gateway='shurjopay',
        transaction_reference=sp_order_id,
        payload={
            'stage': 'initiated',
            'sp_order_id': sp_order_id,
            'customer_order_id': merchant_order_id,
            'currency': cfg['currency'],
            'amount': f"{order.final_amount:.2f}",
            'transaction_status': data.get('transactionStatus', ''),
        },
    )

    return {
        'checkout_url': checkout_url,
        'sp_order_id': sp_order_id,
        'customer_order_id': merchant_order_id,
        'raw': data,
    }


def find_order_by_shurjopay_id(sp_order_id, customer_order_id='', order_id_hint=''):
    """Locate the LMS Order associated with a shurjoPay sp_order_id or merchant reference."""
    qs = Order.objects.select_related('user', 'course', 'course__instructor', 'coupon')
    for candidate in (sp_order_id, customer_order_id):
        ref = (candidate or '').strip()
        if not ref:
            continue
        order = qs.filter(Q(transaction_id=ref) | Q(order_id=ref)).first()
        if order:
            return order
        tx = (
            PaymentTransaction.objects.select_related(
                'order', 'order__user', 'order__course', 'order__course__instructor', 'order__coupon'
            )
            .filter(gateway='shurjopay')
            .filter(Q(transaction_reference=ref) | Q(payload__customer_order_id=ref))
            .first()
        )
        if tx:
            return tx.order

    hint = (order_id_hint or '').strip()
    if hint:
        return qs.filter(order_id=hint).first()
    return None


def verify_shurjopay_payment(sp_order_id, config=None):
    """Query shurjoPay /verification API and return the first verification record."""
    cfg = config or get_shurjopay_config()
    ref = (sp_order_id or '').strip()
    if not ref:
        raise ShurjoPayError("Missing shurjoPay order_id for verification.")

    auth_data = authenticate_shurjopay(config=cfg)
    result = _http_post_json(
        cfg['verification_url'],
        {'order_id': ref},
        headers={'Authorization': f"Bearer {auth_data['token']}"},
    )
    record = result[0] if isinstance(result, list) and result else result
    if not isinstance(record, dict) or not record:
        raise ShurjoPayError("Empty or invalid response returned by shurjoPay verification API.")
    return record


def verify_and_complete_shurjopay_order(sp_order_id, order=None, callback_payload=None, config=None):
    """
    Verify a shurjoPay callback via /verification and fulfill the Order if sp_code == '1000'.
    Returns (order, newly_completed_bool, verification_record).
    """
    cfg = config or get_shurjopay_config()
    record = verify_shurjopay_payment(sp_order_id, config=cfg)

    verified_sp_id = (record.get('order_id') or sp_order_id or '').strip()
    customer_order_id = (record.get('customer_order_id') or '').strip()
    value1 = (record.get('value1') or '').strip()

    if order is None:
        order = find_order_by_shurjopay_id(
            verified_sp_id,
            customer_order_id=customer_order_id,
            order_id_hint=value1,
        )
    if order is None:
        raise ShurjoPayError("Could not locate matching LMS order for this shurjoPay transaction.")

    tx_filter = Q(transaction_reference=verified_sp_id)
    if customer_order_id:
        tx_filter |= Q(payload__customer_order_id=customer_order_id)

    belongs_to_order = (
        verified_sp_id in {order.transaction_id, order.order_id}
        or value1 == order.order_id
        or PaymentTransaction.objects.filter(order=order, gateway='shurjopay')
        .filter(tx_filter)
        .exists()
    )
    if not belongs_to_order:
        raise ShurjoPayError("Verified shurjoPay transaction does not belong to this order.")

    sp_code = str(record.get('sp_code', '')).strip()
    bank_status = str(record.get('bank_status') or '').strip()
    sp_msg = (record.get('sp_message') or record.get('sp_massage') or bank_status or '').strip()
    if sp_code != '1000':
        cancelled = sp_code == '1002' or bank_status.lower() in ('cancel', 'cancelled')
        raise ShurjoPayError(
            sp_msg or f"shurjoPay transaction was not completed (sp_code={sp_code or 'unknown'}).",
            is_cancelled=cancelled,
        )

    verified_currency = (record.get('currency') or '').strip().upper()
    if verified_currency and verified_currency != cfg['currency']:
        raise ShurjoPayError("Currency mismatch during shurjoPay verification.")

    raw_amount = record.get('recived_amount')
    if raw_amount in (None, ''):
        raw_amount = record.get('payable_amount')
    if raw_amount in (None, ''):
        raw_amount = record.get('amount', '0')

    try:
        paid_amount = Decimal(str(raw_amount)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError) as exc:
        raise ShurjoPayError("Invalid transaction amount returned by shurjoPay.") from exc

    expected_amount = Decimal(str(order.final_amount)).quantize(Decimal('0.01'))
    if paid_amount < expected_amount:
        raise ShurjoPayError("Verified payment amount is less than the order total.")

    combined_payload = {
        'stage': 'verified',
        'sp_order_id': verified_sp_id,
        'customer_order_id': customer_order_id,
        'bank_trx_id': (record.get('bank_trx_id') or '').strip(),
        'invoice_no': (record.get('invoice_no') or '').strip(),
        'method': (record.get('method') or '').strip(),
        'currency': verified_currency or cfg['currency'],
        'amount': f"{paid_amount:.2f}",
        'verification': record,
        'callback': callback_payload or {},
    }
    completed_order, newly_completed = complete_order_from_gateway(
        order=order,
        gateway='shurjopay',
        transaction_ref=verified_sp_id,
        payload=combined_payload,
    )
    return completed_order, newly_completed, record
