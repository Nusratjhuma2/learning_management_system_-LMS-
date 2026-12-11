import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db.models import Q

from payments.models import Order, PaymentTransaction
from .orders import complete_order_from_gateway


class SSLCommerzError(Exception):
    """Raised when SSLCommerz session initiation or validation fails."""


def get_sslcommerz_config():
    """Return active SSLCommerz configuration dictionary from Django settings."""
    is_sandbox = bool(getattr(settings, 'SSLCOMMERZ_IS_SANDBOX', True))
    base_url = 'https://sandbox.sslcommerz.com' if is_sandbox else 'https://securepay.sslcommerz.com'
    return {
        'store_id': (getattr(settings, 'SSLCOMMERZ_STORE_ID', '') or '').strip(),
        'store_passwd': (getattr(settings, 'SSLCOMMERZ_STORE_PASSWD', '') or '').strip(),
        'is_sandbox': is_sandbox,
        'currency': (getattr(settings, 'SSLCOMMERZ_CURRENCY', 'BDT') or 'BDT').strip().upper(),
        'init_url': getattr(settings, 'SSLCOMMERZ_INIT_URL', f'{base_url}/gwprocess/v4/api.php'),
        'validation_url': getattr(
            settings,
            'SSLCOMMERZ_VALIDATION_URL',
            f'{base_url}/validator/api/validationserverAPI.php',
        ),
        'merchant_api_url': getattr(
            settings,
            'SSLCOMMERZ_MERCHANT_API_URL',
            f'{base_url}/validator/api/merchantTransIDvalidationAPI.php',
        ),
    }


def is_sslcommerz_configured(config=None):
    """Return True if valid Store ID and non-placeholder Store Password are configured."""
    cfg = config or get_sslcommerz_config()
    passwd = cfg.get('store_passwd') or ''
    return bool(cfg.get('store_id') and passwd and passwd != 'YOUR_STORE_PASSWORD')


def build_sslcommerz_payload(order, callback_urls, tran_id=None, config=None):
    """Build SSLCommerz v4 session initiation POST payload for an Order."""
    cfg = config or get_sslcommerz_config()
    user = order.user
    course = order.course
    tx_ref = tran_id or order.transaction_id or order.order_id

    customer_name = (user.get_full_name() or user.username or 'Customer Name').strip()
    customer_email = (user.email or 'customer@example.com').strip()
    customer_add1 = (getattr(user, 'address', '') or 'Dhaka').strip()
    customer_city = (getattr(user, 'city', '') or 'Dhaka').strip()
    customer_state = (getattr(user, 'state', '') or customer_city or 'Dhaka').strip()
    customer_postcode = (getattr(user, 'postal_code', '') or '1000').strip()
    customer_country = (getattr(user, 'country', '') or 'Bangladesh').strip()
    customer_phone = (getattr(user, 'phone_number', '') or '01711111111').strip()
    product_category = (course.category.name if getattr(course, 'category', None) else 'Education')

    return {
        'store_id': cfg['store_id'],
        'store_passwd': cfg['store_passwd'],
        'total_amount': f"{order.final_amount:.2f}",
        'currency': cfg['currency'],
        'tran_id': tx_ref,
        'success_url': callback_urls['success_url'],
        'fail_url': callback_urls['fail_url'],
        'cancel_url': callback_urls['cancel_url'],
        'ipn_url': callback_urls['ipn_url'],
        'cus_name': customer_name[:50],
        'cus_email': customer_email[:50],
        'cus_add1': customer_add1[:50],
        'cus_city': customer_city[:50],
        'cus_state': customer_state[:50],
        'cus_postcode': customer_postcode[:30],
        'cus_country': customer_country[:50],
        'cus_phone': customer_phone[:20],
        'shipping_method': 'NO',
        'num_of_item': '1',
        'product_name': (course.title or 'Course Enrollment')[:255],
        'product_category': (product_category or 'Education')[:100],
        'product_profile': 'general',
        'value_a': order.order_id,
        'value_b': str(user.id),
        'value_c': course.slug,
    }


def _build_ssl_context():
    """Return a verified SSLContext populated with certifi's CA bundle when available."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _http_post_form(url, payload, timeout=20):
    encoded = urllib.parse.urlencode(payload).encode('utf-8')
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={'Content-Type': 'application/x-www-form-urlencoded'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
            body = resp.read().decode('utf-8')
            return json.loads(body)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise SSLCommerzError(f"Could not communicate with SSLCommerz gateway: {exc}") from exc


def _http_get_json(url, params, timeout=20):
    query = urllib.parse.urlencode(params)
    full_url = f"{url}?{query}"
    req = urllib.request.Request(full_url, method='GET')
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
            body = resp.read().decode('utf-8')
            return json.loads(body)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise SSLCommerzError(f"Could not validate SSLCommerz transaction: {exc}") from exc


def initiate_sslcommerz_session(order, callback_urls, config=None):
    """
    Create an SSLCommerz checkout session via v4 API and return the gateway redirect URL.
    """
    cfg = config or get_sslcommerz_config()
    if not is_sslcommerz_configured(cfg):
        raise SSLCommerzError(
            "SSLCommerz Store Password is not configured. Set SSLCOMMERZ_STORE_PASSWD in your .env file."
        )

    tran_id = f"TXN_{uuid.uuid4().hex[:10].upper()}"
    payload = build_sslcommerz_payload(order, callback_urls, tran_id=tran_id, config=cfg)
    data = _http_post_form(cfg['init_url'], payload)

    if str(data.get('status', '')).upper() != 'SUCCESS' or not data.get('GatewayPageURL'):
        reason = data.get('failedreason') or 'SSLCommerz rejected the session request.'
        raise SSLCommerzError(reason)

    order.transaction_id = tran_id
    order.save(update_fields=['transaction_id', 'updated_at'])

    PaymentTransaction.objects.create(
        order=order,
        gateway='sslcommerz',
        transaction_reference=tran_id,
        payload={
            'stage': 'initiated',
            'tran_id': tran_id,
            'sessionkey': data.get('sessionkey', ''),
            'currency': cfg['currency'],
            'amount': f"{order.final_amount:.2f}",
        },
    )

    return {
        'gateway_url': data['GatewayPageURL'],
        'sessionkey': data.get('sessionkey', ''),
        'tran_id': tran_id,
        'raw': data,
    }


def validate_sslcommerz_transaction(val_id, config=None):
    """Verify transaction status with SSLCommerz validationserverAPI.php."""
    cfg = config or get_sslcommerz_config()
    if not is_sslcommerz_configured(cfg):
        raise SSLCommerzError("SSLCommerz credentials are not configured.")
    if not val_id:
        raise SSLCommerzError("Missing SSLCommerz validation ID (val_id).")

    return _http_get_json(
        cfg['validation_url'],
        {
            'val_id': val_id,
            'store_id': cfg['store_id'],
            'store_passwd': cfg['store_passwd'],
            'format': 'json',
        },
    )


def find_order_by_tran_id(tran_id, order_id_hint=''):
    """Locate the Order matching an SSLCommerz `tran_id`, PaymentTransaction, or `value_a`."""
    qs = Order.objects.select_related('user', 'course', 'course__instructor', 'coupon')
    if tran_id:
        order = qs.filter(Q(transaction_id=tran_id) | Q(order_id=tran_id)).first()
        if order:
            return order
        tx = (
            PaymentTransaction.objects.select_related(
                'order', 'order__user', 'order__course', 'order__course__instructor', 'order__coupon'
            )
            .filter(gateway='sslcommerz', transaction_reference=tran_id)
            .first()
        )
        if tx:
            return tx.order
    if order_id_hint:
        return qs.filter(order_id=order_id_hint).first()
    return None


def verify_and_complete_sslcommerz_order(order, tran_id, val_id, callback_payload=None, config=None):
    """
    Validate an SSLCommerz callback via the Validator API and fulfill the order if valid.
    Raises SSLCommerzError if validation fails or amounts/tran_id mismatch.
    """
    cfg = config or get_sslcommerz_config()
    validation = validate_sslcommerz_transaction(val_id, config=cfg)
    status = str(validation.get('status', '')).upper()
    if status not in ('VALID', 'VALIDATED'):
        raise SSLCommerzError(f"SSLCommerz transaction status is '{status or 'INVALID'}'.")

    validated_tran_id = (validation.get('tran_id') or '').strip()
    if tran_id and validated_tran_id != tran_id:
        raise SSLCommerzError("Transaction ID mismatch during SSLCommerz validation.")

    belongs_to_order = (
        validated_tran_id in {order.order_id, order.transaction_id}
        or PaymentTransaction.objects.filter(
            order=order,
            gateway='sslcommerz',
            transaction_reference=validated_tran_id,
        ).exists()
    )
    if not belongs_to_order:
        raise SSLCommerzError("Validated transaction does not belong to this order.")

    validated_currency = (validation.get('currency') or '').strip().upper()
    validated_currency_type = (validation.get('currency_type') or '').strip().upper()
    if validated_currency and validated_currency != cfg['currency']:
        if validated_currency_type == cfg['currency'] and validation.get('currency_amount'):
            raw_amount = validation.get('currency_amount')
        else:
            raise SSLCommerzError("Currency mismatch during SSLCommerz validation.")
    else:
        raw_amount = validation.get('amount', '0')

    try:
        paid_amount = Decimal(str(raw_amount)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError) as exc:
        raise SSLCommerzError("Invalid transaction amount returned by SSLCommerz.") from exc

    expected_amount = Decimal(str(order.final_amount)).quantize(Decimal('0.01'))
    if paid_amount < expected_amount:
        raise SSLCommerzError("Validated payment amount is less than the order total.")

    combined_payload = {
        'stage': 'validated',
        'tran_id': validated_tran_id or tran_id,
        'val_id': val_id,
        'bank_tran_id': validation.get('bank_tran_id') or (callback_payload or {}).get('bank_tran_id', ''),
        'validation': validation,
        'callback': callback_payload or {},
    }
    return complete_order_from_gateway(
        order=order,
        gateway='sslcommerz',
        transaction_ref=val_id,
        payload=combined_payload,
    )


def extract_bank_tran_id(order):
    """Return the SSLCommerz bank_tran_id stored in the order's PaymentTransaction payloads."""
    txs = order.transactions.filter(gateway='sslcommerz').order_by('-created_at')
    for tx in txs:
        payload = tx.payload or {}
        if payload.get('type') == 'REFUND':
            continue
        for candidate in (
            payload.get('bank_tran_id'),
            (payload.get('validation') or {}).get('bank_tran_id'),
            (payload.get('callback') or {}).get('bank_tran_id'),
        ):
            if candidate:
                return str(candidate).strip()
    return ''


def initiate_sslcommerz_refund(order, refund_amount=None, refund_remarks='', refe_id='', config=None):
    """
    Call SSLCommerz Merchant Refund API (merchantTransIDvalidationAPI.php)
    to initiate a full or partial refund for an SSLCommerz transaction.
    """
    cfg = config or get_sslcommerz_config()
    if not is_sslcommerz_configured(cfg):
        raise SSLCommerzError(
            "SSLCommerz credentials are not configured. Set SSLCOMMERZ_STORE_PASSWD in your .env file."
        )

    bank_tran_id = extract_bank_tran_id(order)
    if not bank_tran_id:
        raise SSLCommerzError(
            "SSLCommerz bank_tran_id is missing for this order, so gateway refund cannot be requested."
        )

    raw_amount = refund_amount if refund_amount is not None else order.final_amount
    try:
        amount_dec = Decimal(str(raw_amount)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError) as exc:
        raise SSLCommerzError("Invalid refund amount specified.") from exc

    max_amount = Decimal(str(order.final_amount)).quantize(Decimal('0.01'))
    if amount_dec <= Decimal('0.00') or amount_dec > max_amount:
        raise SSLCommerzError(f"Refund amount must be between 0.01 and {max_amount}.")

    remarks = (refund_remarks or f"Refund for order {order.order_id}").strip()[:255]
    ref_tracking = (refe_id or f"REF-{order.order_id}").strip()[:50]

    data = _http_get_json(
        cfg['merchant_api_url'],
        {
            'store_id': cfg['store_id'],
            'store_passwd': cfg['store_passwd'],
            'bank_tran_id': bank_tran_id,
            'refund_amount': f"{amount_dec:.2f}",
            'refund_remarks': remarks,
            'refe_id': ref_tracking,
            'format': 'json',
            'v': '1',
        },
    )

    api_connect = str(data.get('APIConnect', '')).strip().upper()
    status = str(data.get('status', '')).strip().lower()
    if api_connect in ('FAILED', 'INVALID_REQUEST') or status not in ('success', 'processing'):
        reason = data.get('errorReason') or f"SSLCommerz refund failed (status={status or 'unknown'})."
        raise SSLCommerzError(reason)

    return {
        'status': status,
        'refund_ref_id': (data.get('refund_ref_id') or '').strip(),
        'bank_tran_id': (data.get('bank_tran_id') or bank_tran_id).strip(),
        'trans_id': (data.get('trans_id') or '').strip(),
        'amount': f"{amount_dec:.2f}",
        'currency': cfg['currency'],
        'raw': data,
    }


def query_sslcommerz_refund_status(refund_ref_id, config=None):
    """Query SSLCommerz Merchant API for live status of a previously initiated refund."""
    cfg = config or get_sslcommerz_config()
    if not is_sslcommerz_configured(cfg):
        raise SSLCommerzError("SSLCommerz credentials are not configured.")
    ref_id = (refund_ref_id or '').strip()
    if not ref_id:
        raise SSLCommerzError("Missing SSLCommerz refund_ref_id.")

    data = _http_get_json(
        cfg['merchant_api_url'],
        {
            'refund_ref_id': ref_id,
            'store_id': cfg['store_id'],
            'store_passwd': cfg['store_passwd'],
            'v': '1',
            'format': 'json',
        },
    )
    api_connect = str(data.get('APIConnect', '')).strip().upper()
    if api_connect in ('FAILED', 'INVALID_REQUEST'):
        raise SSLCommerzError(data.get('errorReason') or f"SSLCommerz status query error ({api_connect}).")
    return data
