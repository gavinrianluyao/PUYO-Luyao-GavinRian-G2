from datetime import timedelta

from django.core.management import BaseCommand
from django.utils import timezone

from dashboard.models import (
    Bill,
    PAYMENT_REMINDER_LEAD_DAYS,
    check_and_create_bill_reminders,
)


class Command(BaseCommand):
    help = "Create upcoming and overdue in-app payment reminders."

    def handle(self, *args, **options):
        today = timezone.localdate()
        cutoff_date = today + timedelta(days=PAYMENT_REMINDER_LEAD_DAYS)
        bills = (
            Bill.objects.filter(due_date__lte=cutoff_date)
            .exclude(status__in=[Bill.Status.PAID, Bill.Status.VOID])
            .select_related("tenancy__student", "tenancy__room__house")
            .prefetch_related("payments")
        )

        processed_bills = 0
        for bill in bills.iterator(chunk_size=100):
            previous_status = bill.status
            bill.update_status(save=False)
            if bill.status != previous_status:
                bill.save(update_fields=["status", "updated_at"])
            check_and_create_bill_reminders(bill)
            processed_bills += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Processed {processed_bills} bill(s) for in-app reminders."
            )
        )
