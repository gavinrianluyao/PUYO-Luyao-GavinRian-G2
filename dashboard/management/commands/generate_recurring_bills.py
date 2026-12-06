import calendar
from datetime import timedelta

from django.core.management import BaseCommand
from django.db import IntegrityError, transaction
from django.utils import timezone

from dashboard.models import Bill, BillItem, Tenancy


class Command(BaseCommand):
    help = "Generate the current month's recurring rent bills."

    def handle(self, *args, **options):
        today = timezone.localdate()
        month_start = today.replace(day=1)
        month_end = today.replace(
            day=calendar.monthrange(today.year, today.month)[1]
        )
        tenancy_ids = (
            Tenancy.objects.filter(
                status=Tenancy.Status.ACTIVE,
                start_date__lte=today,
            )
            .order_by("pk")
            .values_list("pk", flat=True)
        )

        generated = 0
        skipped_existing = 0
        skipped_zero_rent = 0
        skipped_ended = 0

        for tenancy_id in tenancy_ids.iterator(chunk_size=100):
            period_start = None
            period_end = None
            try:
                with transaction.atomic():
                    tenancy = (
                        Tenancy.objects.select_for_update()
                        .select_related("room__house__owner")
                        .get(pk=tenancy_id)
                    )

                    if (
                        tenancy.status != Tenancy.Status.ACTIVE
                        or tenancy.start_date > today
                    ):
                        continue
                    if tenancy.end_date and tenancy.end_date < today:
                        skipped_ended += 1
                        continue

                    period_start = max(month_start, tenancy.start_date)
                    period_end = (
                        min(month_end, tenancy.end_date)
                        if tenancy.end_date
                        else month_end
                    )
                    if period_end < period_start:
                        skipped_ended += 1
                        continue

                    if tenancy.monthly_rent <= 0:
                        skipped_zero_rent += 1
                        self.stderr.write(
                            self.style.WARNING(
                                f"Skipped tenancy {tenancy.pk}: monthly rent must be greater than zero."
                            )
                        )
                        continue

                    existing_rent = Bill.objects.filter(
                        tenancy=tenancy,
                        period_start__lte=period_end,
                        period_end__gte=period_start,
                        items__charge_type=BillItem.ChargeType.RENT,
                    )
                    if existing_rent.exists():
                        skipped_existing += 1
                        continue

                    bill = Bill.objects.create(
                        tenancy=tenancy,
                        created_by=tenancy.room.house.owner,
                        period_start=period_start,
                        period_end=period_end,
                        due_date=period_start + timedelta(days=5),
                    )
                    BillItem.objects.create(
                        bill=bill,
                        charge_type=BillItem.ChargeType.RENT,
                        description=f"Rent for {period_start.strftime('%B %Y')}",
                        amount=tenancy.monthly_rent,
                    )
                    generated += 1
            except IntegrityError:
                if (
                    period_start is None
                    or period_end is None
                    or not Bill.objects.filter(
                        tenancy_id=tenancy_id,
                        period_start=period_start,
                        period_end=period_end,
                    ).exists()
                ):
                    raise
                skipped_existing += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Generated {generated} recurring bill(s); "
                f"skipped {skipped_existing} existing period(s), "
                f"{skipped_zero_rent} zero-rent tenancy(ies), and "
                f"{skipped_ended} ended tenancy(ies)."
            )
        )
