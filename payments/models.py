import uuid
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from django.utils import timezone


class Coupon(models.Model):
    """Discount coupon code for course purchases."""

    code = models.CharField(max_length=50, unique=True)
    discount_percent = models.PositiveIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text='Percentage discount (1 - 100)',
    )
    course = models.ForeignKey(
        'courses.Course',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='coupons',
        help_text="Course this coupon applies to. Leave blank for all courses (Admin only).",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='created_coupons',
    )
    valid_until = models.DateTimeField(null=True, blank=True)
    max_uses = models.PositiveIntegerField(default=100)
    used_count = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def is_valid(self, course=None):
        """Validates whether the coupon can be applied."""
        if not self.is_active:
            return False, "This coupon code is deactivated."
        if self.valid_until and timezone.now() > self.valid_until:
            return False, "This coupon has expired."
        if self.used_count >= self.max_uses:
            return False, "This coupon has reached its maximum redemption limit."
        if self.course and course and self.course != course:
            return False, f"This coupon is only valid for '{self.course.title}'."
        return True, "Coupon is valid."

    @property
    def is_site_wide(self):
        return self.course is None

    @property
    def is_expired(self):
        return bool(self.valid_until and timezone.now() > self.valid_until)

    @property
    def status_label(self):
        if not self.is_active:
            return "Deactivated"
        if self.is_expired:
            return "Expired"
        if self.used_count >= self.max_uses:
            return "Limit Reached"
        return "Active"

    def __str__(self):
        scope = self.course.title if self.course else "All Courses"
        return f"{self.code} (-{self.discount_percent}% on {scope})"


class Order(models.Model):
    """Financial order record for a course purchase."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        COMPLETED = 'completed', 'Completed'
        FAILED = 'failed', 'Failed'
        EXPIRED = 'expired', 'Expired'
        REFUNDED = 'refunded', 'Refunded'

    order_id = models.CharField(max_length=64, unique=True, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='orders',
    )
    course = models.ForeignKey(
        'courses.Course',
        on_delete=models.CASCADE,
        related_name='orders',
    )
    coupon = models.ForeignKey(
        Coupon,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='orders',
    )
    original_amount = models.DecimalField(max_digits=10, decimal_places=2)
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    final_amount = models.DecimalField(max_digits=10, decimal_places=2)
    admin_share_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    instructor_share_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    transaction_id = models.CharField(max_length=100, blank=True)
    session_expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    @staticmethod
    def get_session_timeout_seconds():
        """Return configured payment session lifetime in seconds (default 600s / 10 min)."""
        try:
            return max(1, int(getattr(settings, 'PAYMENT_SESSION_TIMEOUT_SECONDS', 600)))
        except (TypeError, ValueError):
            return 600

    @property
    def is_session_expired(self):
        """Return True if the payment session window has elapsed or been marked expired."""
        if self.status == self.Status.EXPIRED:
            return True
        if self.session_expires_at is None:
            return False
        return timezone.now() >= self.session_expires_at

    @property
    def remaining_session_seconds(self):
        """Return whole seconds left before the checkout session expires."""
        if self.status != self.Status.PENDING or self.session_expires_at is None:
            return 0
        delta = (self.session_expires_at - timezone.now()).total_seconds()
        return max(0, int(delta))

    @staticmethod
    def compute_revenue_split(amount):
        """Split gross payment: 90% sent to instructor account, 10% kept in admin account."""
        gross = Decimal(str(amount or '0.00')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if gross <= Decimal('0.00'):
            return Decimal('0.00'), Decimal('0.00')
        instructor_share = (gross * Decimal('0.90')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        admin_share = (gross - instructor_share).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        return admin_share, instructor_share

    def save(self, *args, **kwargs):
        if not self.order_id:
            self.order_id = f"ORD-{uuid.uuid4().hex[:12].upper()}"
        if self.status == self.Status.PENDING and self.session_expires_at is None:
            self.session_expires_at = timezone.now() + timedelta(
                seconds=self.get_session_timeout_seconds()
            )
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.order_id} - {self.user.username} (${self.final_amount})"


class PaymentTransaction(models.Model):
    """Detailed gateway transaction log for an order."""

    GATEWAY_CHOICES = [
        ('mock', 'Mock / Direct Sandbox'),
        ('stripe', 'Stripe'),
        ('bkash', 'bKash'),
        ('sslcommerz', 'SSLCommerz'),
        ('shurjopay', 'shurjoPay'),
    ]

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='transactions',
    )
    gateway = models.CharField(max_length=20, choices=GATEWAY_CHOICES, default='mock')
    transaction_reference = models.CharField(max_length=128)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.gateway.upper()} - {self.transaction_reference} ({self.order.order_id})"


class RevenueLedger(models.Model):
    """Account-level ledger recording 90/10 purchase distributions and two-step refund transfers."""

    class EntryType(models.TextChoices):
        STUDENT_TO_ADMIN = 'student_to_admin', 'Student Paid Admin Account (100%)'
        ADMIN_TO_INSTRUCTOR = 'admin_to_instructor', 'Admin Sent 90% to Instructor Account'
        INSTRUCTOR_TO_ADMIN = 'instructor_to_admin', 'Instructor Paid Refund Share to Admin'
        ADMIN_TO_STUDENT = 'admin_to_student', 'Admin Refunded Student Account'

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='ledger_entries',
    )
    withdrawal_request = models.ForeignKey(
        'enrollments.WithdrawalRequest',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='ledger_entries',
    )
    from_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='outgoing_ledger_entries',
    )
    to_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='incoming_ledger_entries',
    )
    entry_type = models.CharField(max_length=32, choices=EntryType.choices)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"{self.get_entry_type_display()}: ${self.amount} ({self.order.order_id})"
