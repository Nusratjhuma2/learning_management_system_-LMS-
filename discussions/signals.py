from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Notification


@receiver(post_save, sender=Notification)
def email_new_notification(sender, instance, created, **kwargs):
    """Email the recipient on commit whenever a new in-app Notification is created."""
    if not created or kwargs.get('raw'):
        return

    from lms_project.email_service import send_notification_email

    notif_pk = instance.pk

    def _send():
        notif = Notification.objects.select_related('recipient').filter(pk=notif_pk).first()
        if notif:
            send_notification_email(notif)

    transaction.on_commit(_send)
