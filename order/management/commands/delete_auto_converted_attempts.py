from django.core.management.base import BaseCommand

from order.models import OrderAttempt


class Command(BaseCommand):
    help = "Delete order attempts that were auto-marked converted when the customer placed an order."

    def handle(self, *args, **options):
        qs = OrderAttempt.objects.filter(status="converted", note__startswith="Auto: customer placed order")
        total = qs.count()
        qs.delete()
        self.stdout.write(self.style.SUCCESS(f"Deleted {total} auto-converted attempt(s)."))
