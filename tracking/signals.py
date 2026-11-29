from datetime import timedelta

from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from authentication.utils import phone_lookup_variants
from order.models import Order

from .models import OTPAction


@receiver(post_save, sender=Order, dispatch_uid="otp_action_link_order")
def link_order_to_otp_action(sender, instance, created, raw=False, **kwargs):
    if not created or raw:
        return
    phone = getattr(getattr(instance, "customer", None), "phone", None)
    variants = phone_lookup_variants(phone) if phone else []
    if not variants:
        return
    action = (
        OTPAction.objects.filter(
            phone__in=variants,
            is_verified=True,
            order__isnull=True,
            created_at__gte=timezone.now() - timedelta(hours=24),
        )
        .order_by("-created_at")
        .first()
    )
    if action:
        action.order = instance
        action.save(update_fields=["order", "updated_at"])
