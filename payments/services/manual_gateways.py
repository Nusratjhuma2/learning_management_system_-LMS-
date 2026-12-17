import re
from django.conf import settings

from payments.models import Order
from payments.services.orders import get_primary_admin_account

MANUAL_GATEWAY_CODES = ('bkash', 'stripe', 'mock')
DEFAULT_SEND_MONEY_NUMBER = '01711-000000'

_SENDER_NUMBER_RE = re.compile(r'^[0-9+\-\s]{6,30}$')
_TRANSACTION_ID_RE = re.compile(r'^[A-Za-z0-9\-_]{4,100}$')

_GATEWAY_DEFINITIONS = {
    'bkash': {
        'code': 'bkash',
        'name': 'bKash Mobile Wallet',
        'badge': 'bKash Send Money',
        'accent_color': '#e2136e',
        'account_type': 'Personal (Send Money)',
        'number_label': 'bKash Send Money Number',
        'sender_label': 'Your bKash Number',
        'sender_placeholder': 'e.g. 017XXXXXXXX',
        'trx_label': 'bKash Transaction ID (TrxID)',
        'trx_placeholder': 'e.g. 9G8H7J6K5L',
        'setting_key': 'BKASH_SEND_MONEY_NUMBER',
        'steps': [
            'Open your bKash app or dial *247# and select Send Money.',
            'Enter the Send Money Number shown above and transfer the exact payable amount.',
            'Copy your Transaction ID (TrxID) and enter both your bKash number and TrxID below.',
        ],
    },
    'stripe': {
        'code': 'stripe',
        'name': 'Stripe Credit / Debit Card',
        'badge': 'Send Money / Card Transfer',
        'accent_color': '#635bff',
        'account_type': 'Merchant / Send Money Account',
        'number_label': 'Send Money Number',
        'sender_label': 'Your Payment / Account Number',
        'sender_placeholder': 'e.g. 017XXXXXXXX or account number',
        'trx_label': 'Transaction ID',
        'trx_placeholder': 'e.g. TXN-STRP-123456',
        'setting_key': 'STRIPE_SEND_MONEY_NUMBER',
        'steps': [
            'Initiate a Send Money or transfer to the designated Send Money Number shown above.',
            'Complete the exact payable amount authorization from your card or linked wallet.',
            'Enter your payment/account number and the generated Transaction ID below to confirm.',
        ],
    },
    'mock': {
        'code': 'mock',
        'name': 'Direct Instant Sandbox (Simulated)',
        'badge': 'Sandbox Send Money',
        'accent_color': '#0d6efd',
        'account_type': 'Sandbox Send Money Account',
        'number_label': 'Sandbox Send Money Number',
        'sender_label': 'Your Sender Number',
        'sender_placeholder': 'e.g. 017XXXXXXXX',
        'trx_label': 'Transaction ID (TrxID)',
        'trx_placeholder': 'e.g. SANDBOX-TRX-1001',
        'setting_key': 'MOCK_SEND_MONEY_NUMBER',
        'steps': [
            'Note the Sandbox Send Money Number displayed above.',
            'Simulate sending the exact payable amount for this order reference.',
            'Enter your sender phone/account number and a Transaction ID below to complete enrollment.',
        ],
    },
}


def resolve_send_money_number(setting_key):
    """
    Resolve the recipient Send Money number for a manual payment portal.
    Checks gateway-specific setting, global PAYMENT_SEND_MONEY_NUMBER,
    primary admin phone_number, and finally DEFAULT_SEND_MONEY_NUMBER.
    """
    gateway_number = str(getattr(settings, setting_key, '') or '').strip()
    if gateway_number:
        return gateway_number

    global_number = str(getattr(settings, 'PAYMENT_SEND_MONEY_NUMBER', '') or '').strip()
    if global_number:
        return global_number

    admin_account = get_primary_admin_account()
    if admin_account:
        admin_phone = str(getattr(admin_account, 'phone_number', '') or '').strip()
        if admin_phone:
            return admin_phone

    return DEFAULT_SEND_MONEY_NUMBER


def get_manual_gateway_config(gateway):
    """Return metadata + resolved Send Money Number for supported manual gateways, else None."""
    code = str(gateway or '').strip().lower()
    definition = _GATEWAY_DEFINITIONS.get(code)
    if not definition:
        return None
    config = dict(definition)
    config['steps'] = list(definition['steps'])
    config['send_money_number'] = resolve_send_money_number(definition['setting_key'])
    return config


def validate_manual_payment_submission(sender_number, transaction_id, exclude_order_pk=None):
    """
    Validate Sender Number and Transaction ID submitted on a manual gateway portal.
    Returns (cleaned_sender, cleaned_trx, errors_dict).
    """
    cleaned_sender = ' '.join(str(sender_number or '').split())
    cleaned_trx = str(transaction_id or '').strip()
    errors = {}

    digits_only = ''.join(ch for ch in cleaned_sender if ch.isdigit())
    if not cleaned_sender:
        errors['sender_number'] = 'Please enter your sender phone or account number.'
    elif not _SENDER_NUMBER_RE.match(cleaned_sender) or len(digits_only) < 6:
        errors['sender_number'] = (
            'Enter a valid sender number (at least 6 digits; only digits, spaces, +, or - allowed).'
        )

    if not cleaned_trx:
        errors['transaction_id'] = 'Please enter your Transaction ID (TrxID).'
    elif not _TRANSACTION_ID_RE.match(cleaned_trx):
        errors['transaction_id'] = (
            'Transaction ID must be 4-100 characters using letters, numbers, hyphens, or underscores.'
        )
    else:
        duplicate_qs = Order.objects.filter(
            status=Order.Status.COMPLETED,
            transaction_id__iexact=cleaned_trx,
        )
        if exclude_order_pk is not None:
            duplicate_qs = duplicate_qs.exclude(pk=exclude_order_pk)
        if duplicate_qs.exists():
            errors['transaction_id'] = (
                'This Transaction ID has already been used for a completed order.'
            )

    return cleaned_sender, cleaned_trx, errors
