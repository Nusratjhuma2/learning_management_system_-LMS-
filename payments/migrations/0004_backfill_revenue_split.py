from decimal import Decimal, ROUND_HALF_UP
from django.db import migrations


def backfill_order_revenue_splits(apps, schema_editor):
    Order = apps.get_model('payments', 'Order')
    User = apps.get_model('accounts', 'User')
    admin_user = (
        User.objects.filter(role='admin', is_active=True).order_by('id').first()
        or User.objects.filter(is_superuser=True, is_active=True).order_by('id').first()
    )

    for order in Order.objects.select_related('course', 'course__instructor').filter(final_amount__gt=Decimal('0.00')):
        gross = Decimal(str(order.final_amount)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        inst_share = (gross * Decimal('0.90')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        admin_share = (gross - inst_share).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        Order.objects.filter(pk=order.pk).update(
            admin_share_amount=admin_share,
            instructor_share_amount=inst_share,
        )
        if order.status == 'completed':
            if admin_user:
                admin_user.wallet_balance = (admin_user.wallet_balance or Decimal('0.00')) + admin_share
                admin_user.save(update_fields=['wallet_balance'])
            inst = order.course.instructor
            inst.wallet_balance = (inst.wallet_balance or Decimal('0.00')) + inst_share
            inst.save(update_fields=['wallet_balance'])


class Migration(migrations.Migration):

    dependencies = [
        ('payments', '0003_order_admin_share_amount_and_more'),
        ('accounts', '0005_user_wallet_balance'),
    ]

    operations = [
        migrations.RunPython(backfill_order_revenue_splits, migrations.RunPython.noop),
    ]
