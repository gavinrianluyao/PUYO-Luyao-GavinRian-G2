from datetime import timedelta
from decimal import Decimal
from io import BytesIO
import uuid
from xml.sax.saxutils import escape

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, DecimalField, F, Q, Sum, Value, When
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.views import View
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    ListView,
    TemplateView,
    UpdateView,
)
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from accounts.models import CustomUser, Owner, Student
from .forms import (
    AnnouncementForm,
    BillCreateForm,
    BillItemForm,
    BillUpdateForm,
    BoardingHouseForm,
    EndTenancyForm,
    PaymentForm,
    RoomManagementFilterForm,
    RoomForm,
    TenancyAssignmentForm,
    TenancyUpdateForm,
)
from .models import (
    Announcement,
    Bill,
    BillItem,
    BoardingHouse,
    Notification,
    Payment,
    Room,
    Tenancy,
    check_and_create_bill_reminders,
)


class OwnerRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    raise_exception = True

    def test_func(self):
        return self.request.user.role == CustomUser.Role.OWNER

    def get_owner_profile(self):
        owner, _ = Owner.objects.get_or_create(
            user=self.request.user,
            defaults={
                "full_name": self.request.user.get_full_name()
                or self.request.user.username,
                "contact_no": (self.request.user.contact_number or "")[:20],
            },
        )
        return owner


class StudentRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    raise_exception = True

    def test_func(self):
        return self.request.user.role == CustomUser.Role.STUDENT


def add_form_errors_as_messages(request, form):
    for errors in form.errors.values():
        for error in errors:
            messages.error(request, str(error))


def refresh_bill_status(bill):
    previous_status = bill.status
    bill.update_status(save=False)
    if bill.status != previous_status:
        bill.save(update_fields=["status", "updated_at"])
    check_and_create_bill_reminders(bill)


# ============================================================================
# Dashboard Views (Read operations for Owner & Student)
# ============================================================================


class DashboardView(LoginRequiredMixin, TemplateView):
    template_name = "dashboard/home.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context["is_admin"] = user.role == CustomUser.Role.OWNER

        if context["is_admin"]:
            owner, _ = Owner.objects.get_or_create(
                user=user,
                defaults={
                    "full_name": user.get_full_name() or user.username,
                    "contact_no": (user.contact_number or "")[:20],
                },
            )
            houses = BoardingHouse.objects.filter(owner=owner).prefetch_related(
                "rooms"
            )
            rooms = Room.objects.filter(house__owner=owner).select_related(
                "house"
            )
            active_tenancies = (
                Tenancy.objects.filter(
                    room__house__owner=owner, status=Tenancy.Status.ACTIVE
                )
                .select_related("student", "student__user", "room", "room__house")
                .order_by("-start_date")
            )
            bills = Bill.objects.filter(
                tenancy__room__house__owner=owner
            ).select_related("tenancy", "tenancy__student").prefetch_related(
                "payments"
            )

            # Update statuses
            for b in bills:
                refresh_bill_status(b)

            context["houses"] = houses
            context["rooms"] = rooms
            context["houses_count"] = houses.count()
            context["rooms_count"] = rooms.count()
            context["available_rooms_count"] = rooms.filter(
                status=Room.Status.AVAILABLE
            ).count()
            context["occupied_rooms_count"] = rooms.filter(
                status=Room.Status.OCCUPIED
            ).count()
            context["maintenance_rooms_count"] = rooms.filter(
                status=Room.Status.MAINTENANCE
            ).count()
            context["active_tenancies_count"] = active_tenancies.count()
            context["active_tenancies"] = active_tenancies[:5]
            context["total_bills_count"] = bills.count()
            context["unpaid_bills_count"] = bills.filter(
                status__in=[Bill.Status.UNPAID, Bill.Status.PARTIAL, Bill.Status.OVERDUE]
            ).count()
            context["recent_bills"] = bills.order_by("-due_date")[:5]
        else:
            student, _ = Student.objects.get_or_create(
                user=user,
                defaults={
                    "full_name": user.get_full_name() or user.username,
                    "contact_no": (user.contact_number or "")[:20],
                },
            )
            active_tenancy = (
                Tenancy.objects.filter(
                    student=student, status=Tenancy.Status.ACTIVE
                )
                .select_related("room", "room__house")
                .first()
            )
            past_tenancies = (
                Tenancy.objects.filter(
                    student=student, status=Tenancy.Status.ENDED
                )
                .select_related("room", "room__house")
                .order_by("-end_date")
            )

            # Check student bills and reminders
            student_bills = (
                Bill.objects.filter(tenancy__student=student)
                .select_related(
                    "tenancy__student",
                    "tenancy__room",
                    "tenancy__room__house",
                )
                .prefetch_related("payments")
                .order_by("-due_date")
            )
            for b in student_bills:
                refresh_bill_status(b)

            unread_notifications = Notification.objects.filter(
                student=student, is_read=False
            ).count()

            context["active_tenancy"] = active_tenancy
            context["past_tenancies"] = past_tenancies
            context["student_bills"] = student_bills[:5]
            context["recent_announcements"] = (
                active_tenancy.room.house.announcements.all()[:3]
                if active_tenancy
                else Announcement.objects.none()
            )
            context["active_bills_count"] = student_bills.filter(
                status__in=[Bill.Status.UNPAID, Bill.Status.PARTIAL, Bill.Status.OVERDUE]
            ).count()
            context["unread_notifications"] = unread_notifications
            if active_tenancy and active_tenancy.room.house.house_rules:
                context["house_rules"] = active_tenancy.room.house.house_rules
            else:
                context["house_rules"] = None

        return context


class AdminPanelView(OwnerRequiredMixin, TemplateView):
    template_name = "dashboard/admin_panel.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        owner = self.get_owner_profile()
        tenancies = (
            Tenancy.objects.filter(room__house__owner=owner)
            .select_related("student", "student__user", "room", "room__house")
            .order_by("-status", "-start_date")
        )
        context["tenancies"] = tenancies
        context["active_count"] = tenancies.filter(
            status=Tenancy.Status.ACTIVE
        ).count()
        context["available_rooms"] = Room.objects.filter(
            house__owner=owner, status=Room.Status.AVAILABLE
        ).select_related("house")
        return context


class BoardingHouseDetailView(LoginRequiredMixin, DetailView):
    model = BoardingHouse
    template_name = "dashboard/boarding_house_detail.html"
    context_object_name = "house"

    def get_queryset(self):
        user = self.request.user
        if user.role == CustomUser.Role.OWNER:
            owner = Owner.objects.filter(user=user).first()
            if owner is None:
                return BoardingHouse.objects.none()
            return BoardingHouse.objects.filter(owner=owner)

        if user.role == CustomUser.Role.STUDENT:
            student = Student.objects.filter(user=user).first()
            if student is None:
                return BoardingHouse.objects.none()
            return BoardingHouse.objects.filter(
                rooms__tenancies__student=student,
                rooms__tenancies__status=Tenancy.Status.ACTIVE,
            ).distinct()

        return BoardingHouse.objects.none()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["is_owner"] = self.request.user.role == CustomUser.Role.OWNER
        context["announcements"] = self.object.announcements.select_related(
            "posted_by"
        )[:5]
        return context


class AnnouncementListView(LoginRequiredMixin, ListView):
    model = Announcement
    template_name = "dashboard/announcement_list.html"
    context_object_name = "announcements"
    paginate_by = 20

    def get_queryset(self):
        user = self.request.user
        announcements = Announcement.objects.select_related("house", "posted_by")
        if user.role == CustomUser.Role.OWNER:
            owner = Owner.objects.filter(user=user).first()
            if owner is None:
                return announcements.none()
            return announcements.filter(house__owner=owner)

        if user.role == CustomUser.Role.STUDENT:
            student = Student.objects.filter(user=user).first()
            if student is None:
                return announcements.none()
            return announcements.filter(
                house__rooms__tenancies__student=student,
                house__rooms__tenancies__status=Tenancy.Status.ACTIVE,
            ).distinct()

        return announcements.none()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["is_owner"] = self.request.user.role == CustomUser.Role.OWNER
        return context


class AnnouncementCreateView(
    OwnerRequiredMixin, SuccessMessageMixin, CreateView
):
    model = Announcement
    form_class = AnnouncementForm
    template_name = "dashboard/announcement_form.html"
    success_url = reverse_lazy("announcement_list")
    success_message = "Announcement posted successfully."

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["owner"] = self.get_owner_profile()
        return kwargs

    def form_valid(self, form):
        form.instance.posted_by = self.get_owner_profile()
        return super().form_valid(form)


class AnnouncementUpdateView(
    OwnerRequiredMixin, SuccessMessageMixin, UpdateView
):
    model = Announcement
    form_class = AnnouncementForm
    template_name = "dashboard/announcement_form.html"
    success_url = reverse_lazy("announcement_list")
    success_message = "Announcement updated successfully."

    def get_queryset(self):
        return Announcement.objects.filter(house__owner=self.get_owner_profile())

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["owner"] = self.get_owner_profile()
        return kwargs


class AnnouncementDeleteView(
    OwnerRequiredMixin, SuccessMessageMixin, DeleteView
):
    model = Announcement
    template_name = "dashboard/confirm_delete.html"
    success_url = reverse_lazy("announcement_list")
    success_message = "Announcement deleted successfully."

    def get_queryset(self):
        return Announcement.objects.filter(house__owner=self.get_owner_profile())


# ============================================================================
# Boarding House CRUD Views
# ============================================================================


class BoardingHouseCreateView(
    OwnerRequiredMixin, SuccessMessageMixin, CreateView
):
    model = BoardingHouse
    form_class = BoardingHouseForm
    template_name = "dashboard/boarding_house_form.html"
    success_url = reverse_lazy("dashboard")
    success_message = "Boarding house added successfully."

    def form_valid(self, form):
        form.instance.owner = self.get_owner_profile()
        return super().form_valid(form)


class BoardingHouseUpdateView(
    OwnerRequiredMixin, SuccessMessageMixin, UpdateView
):
    model = BoardingHouse
    form_class = BoardingHouseForm
    template_name = "dashboard/boarding_house_form.html"
    success_url = reverse_lazy("dashboard")
    success_message = "Boarding house updated successfully."

    def get_queryset(self):
        return BoardingHouse.objects.filter(owner=self.get_owner_profile())


class BoardingHouseDeleteView(
    OwnerRequiredMixin, SuccessMessageMixin, DeleteView
):
    model = BoardingHouse
    template_name = "dashboard/confirm_delete.html"
    success_url = reverse_lazy("dashboard")
    success_message = "Boarding house deleted successfully."

    def get_queryset(self):
        return BoardingHouse.objects.filter(owner=self.get_owner_profile())

    def form_valid(self, form):
        if self.object.rooms.exists():
            messages.error(
                self.request,
                "Cannot delete a boarding house while it has rooms.",
            )
            return redirect(self.success_url)
        return super().form_valid(form)


# ============================================================================
# Room CRUD Views
# ============================================================================

class RoomListView(OwnerRequiredMixin, ListView):
    model = Room
    template_name = "dashboard/room_list.html"
    context_object_name = "rooms"
    paginate_by = 20

    def get_owner(self):
        if not hasattr(self, "_room_owner"):
            self._room_owner = self.get_owner_profile()
        return self._room_owner

    def get_filter_form(self):
        if not hasattr(self, "_room_filter_form"):
            self._room_filter_form = RoomManagementFilterForm(
                self.request.GET, owner=self.get_owner()
            )
        return self._room_filter_form

    def get_queryset(self):
        queryset = (
            Room.objects.filter(house__owner=self.get_owner())
            .select_related("house")
            .annotate(
                active_tenant_count=Count(
                    "tenancies",
                    filter=Q(tenancies__status=Tenancy.Status.ACTIVE),
                )
            )
            .order_by("house__name", "room_number", "room_id")
        )
        filters = self.get_filter_form()
        if not filters.is_valid():
            return queryset.none()

        house = filters.cleaned_data.get("house")
        status = filters.cleaned_data.get("status")
        if house:
            queryset = queryset.filter(house=house)
        if status:
            queryset = queryset.filter(status=status)
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["filter_form"] = self.get_filter_form()
        query_params = self.request.GET.copy()
        query_params.pop("page", None)
        context["pagination_query"] = query_params.urlencode()
        return context


class RoomCreateView(OwnerRequiredMixin, SuccessMessageMixin, CreateView):
    model = Room
    form_class = RoomForm
    template_name = "dashboard/room_form.html"
    success_url = reverse_lazy("room_list")
    success_message = "Room added successfully."

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["owner"] = self.get_owner_profile()
        return kwargs

    def form_valid(self, form):
        if form.instance.house.owner != self.get_owner_profile():
            raise PermissionDenied(
                "You can only add rooms to boarding houses you own."
            )
        return super().form_valid(form)


class RoomUpdateView(OwnerRequiredMixin, SuccessMessageMixin, UpdateView):
    model = Room
    form_class = RoomForm
    template_name = "dashboard/room_form.html"
    success_url = reverse_lazy("room_list")
    success_message = "Room updated successfully."

    def get_queryset(self):
        return Room.objects.filter(house__owner=self.get_owner_profile())

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["owner"] = self.get_owner_profile()
        return kwargs


class RoomDeleteView(OwnerRequiredMixin, SuccessMessageMixin, DeleteView):
    model = Room
    template_name = "dashboard/confirm_delete.html"
    success_url = reverse_lazy("room_list")
    success_message = "Room deleted successfully."

    def get_queryset(self):
        return Room.objects.filter(house__owner=self.get_owner_profile())

    def form_valid(self, form):
        if self.object.tenancies.exists():
            messages.error(
                self.request,
                "Cannot delete a room with tenancy records.",
            )
            return redirect(self.success_url)
        return super().form_valid(form)


# ============================================================================
# Tenancy / Room Assignment CRUD Views
# ============================================================================


class RoomAssignmentView(OwnerRequiredMixin, SuccessMessageMixin, CreateView):
    model = Tenancy
    form_class = TenancyAssignmentForm
    template_name = "dashboard/room_assignment_form.html"
    success_url = reverse_lazy("admin_panel")
    success_message = "Student assigned to room successfully."

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["owner"] = self.get_owner_profile()
        return kwargs

    def form_valid(self, form):
        if form.instance.room.house.owner != self.get_owner_profile():
            raise PermissionDenied(
                "You can only assign students to rooms in boarding houses you own."
            )
        return super().form_valid(form)


class TenancyUpdateView(OwnerRequiredMixin, SuccessMessageMixin, UpdateView):
    model = Tenancy
    form_class = TenancyUpdateForm
    template_name = "dashboard/tenancy_form.html"
    success_url = reverse_lazy("admin_panel")
    success_message = "Tenancy updated successfully."

    def get_queryset(self):
        return Tenancy.objects.filter(
            room__house__owner=self.get_owner_profile()
        )

    def form_valid(self, form):
        response = super().form_valid(form)
        form.instance.room.update_occupancy_status(save=True)
        return response


class TenancyDeleteView(OwnerRequiredMixin, SuccessMessageMixin, DeleteView):
    model = Tenancy
    template_name = "dashboard/confirm_delete.html"
    success_url = reverse_lazy("admin_panel")
    success_message = "Tenancy record deleted successfully."

    def get_queryset(self):
        return Tenancy.objects.filter(
            room__house__owner=self.get_owner_profile()
        )

    def form_valid(self, form):
        tenancy = self.get_object()
        if tenancy.bills.exists():
            messages.error(
                self.request,
                "Cannot delete a tenancy with billing history. End the tenancy instead.",
            )
            return redirect(self.success_url)
        room = tenancy.room
        response = super().form_valid(form)
        room.update_occupancy_status(save=True)
        return response


class EndTenancyView(OwnerRequiredMixin, View):
    template_name = "dashboard/end_tenancy_confirm.html"

    def get_tenancy(self, pk):
        owner = self.get_owner_profile()
        tenancy = get_object_or_404(
            Tenancy.objects.select_related(
                "student", "student__user", "room", "room__house"
            ),
            pk=pk,
        )
        if tenancy.room.house.owner != owner:
            raise PermissionDenied(
                "You can only manage tenancies for boarding houses you own."
            )
        return tenancy

    def get(self, request, pk):
        tenancy = self.get_tenancy(pk)
        if tenancy.status == Tenancy.Status.ENDED:
            messages.info(request, "This tenancy has already ended.")
            return redirect("admin_panel")
        form = EndTenancyForm(
            tenancy=tenancy, initial={"end_date": timezone.localdate()}
        )
        return render(
            request,
            self.template_name,
            {"tenancy": tenancy, "form": form},
        )

    def post(self, request, pk):
        tenancy = self.get_tenancy(pk)
        if tenancy.status == Tenancy.Status.ENDED:
            messages.info(request, "This tenancy has already ended.")
            return redirect("admin_panel")
        form = EndTenancyForm(request.POST, tenancy=tenancy)
        if form.is_valid():
            end_date = form.cleaned_data["end_date"]
            tenancy.end_tenancy(end_date=end_date)
            messages.success(
                request,
                f"Tenancy for {tenancy.student.full_name} in Room {tenancy.room.room_number} has been ended.",
            )
            return redirect("admin_panel")
        return render(
            request,
            self.template_name,
            {"tenancy": tenancy, "form": form},
        )


# ============================================================================
# Billing CRUD Views (Owner Management)
# ============================================================================


class BillListView(OwnerRequiredMixin, TemplateView):
    template_name = "dashboard/bill_list.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        owner = self.get_owner_profile()
        bills = (
            Bill.objects.filter(tenancy__room__house__owner=owner)
            .select_related(
                "tenancy",
                "tenancy__student",
                "tenancy__room",
                "tenancy__room__house",
            )
            .prefetch_related("items", "payments")
        )

        for bill in bills:
            refresh_bill_status(bill)

        status_filter = self.request.GET.get("status")
        if status_filter and status_filter in Bill.Status.values:
            filtered_bills = [b for b in bills if b.status == status_filter]
        else:
            filtered_bills = list(bills)

        total_billed = sum(
            b.total_amount for b in bills if b.status != Bill.Status.VOID
        )
        total_collected = sum(
            b.total_payments for b in bills if b.status != Bill.Status.VOID
        )
        total_outstanding = sum(
            b.balance_remaining for b in bills if b.status != Bill.Status.VOID
        )
        overdue_count = sum(
            1 for b in bills if b.status == Bill.Status.OVERDUE
        )

        context["bills"] = filtered_bills
        context["status_filter"] = status_filter
        context["statuses"] = Bill.Status.choices
        context["total_billed"] = total_billed
        context["total_collected"] = total_collected
        context["total_outstanding"] = total_outstanding
        context["overdue_count"] = overdue_count
        return context


class BillCreateView(OwnerRequiredMixin, SuccessMessageMixin, CreateView):
    model = Bill
    form_class = BillCreateForm
    template_name = "dashboard/bill_form.html"
    success_message = "Bill issued successfully."

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["owner"] = self.get_owner_profile()
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        owner = self.get_owner_profile()
        tenancy = form.cleaned_data["tenancy"]

        if tenancy.room.house.owner != owner:
            raise PermissionDenied(
                "You can only issue bills for boarding houses you own (BR-008)."
            )

        form.instance.created_by = owner
        response = super().form_valid(form)
        bill = self.object

        # Create the initial required bill item (BR-023, BR-025)
        BillItem.objects.create(
            bill=bill,
            charge_type=form.cleaned_data["charge_type"],
            description=form.cleaned_data.get("charge_description")
            or "Monthly Rent",
            amount=form.cleaned_data["charge_amount"],
        )
        bill.update_total_amount(save=True)
        check_and_create_bill_reminders(bill)
        return response

    def get_success_url(self):
        return reverse_lazy("bill_detail", kwargs={"pk": self.object.pk})


class BillDetailView(OwnerRequiredMixin, DetailView):
    model = Bill
    template_name = "dashboard/bill_detail.html"
    context_object_name = "bill"

    def get_queryset(self):
        return (
            Bill.objects.filter(
                tenancy__room__house__owner=self.get_owner_profile()
            )
            .select_related(
                "tenancy",
                "tenancy__student",
                "tenancy__room",
                "tenancy__room__house",
                "created_by",
            )
            .prefetch_related("items", "payments", "payments__recorded_by")
        )

    def get_object(self, queryset=None):
        bill = super().get_object(queryset)
        refresh_bill_status(bill)
        return bill

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["item_form"] = BillItemForm()
        context["payment_form"] = PaymentForm(
            bill=self.object,
            initial={"idempotency_key": uuid.uuid4().hex},
        )
        return context


class BillUpdateView(OwnerRequiredMixin, SuccessMessageMixin, UpdateView):
    model = Bill
    form_class = BillUpdateForm
    template_name = "dashboard/bill_edit_form.html"
    success_message = "Bill updated successfully."

    def get_queryset(self):
        return Bill.objects.filter(
            tenancy__room__house__owner=self.get_owner_profile()
        )

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not self.test_func():
            return self.handle_no_permission()

        bill = self.get_object()
        # BR-028: a bill can be edited only while it is not fully paid
        if not bill.can_edit:
            messages.error(
                request,
                "A fully paid or void bill cannot be edited (BR-028).",
            )
            return redirect("bill_detail", pk=bill.pk)
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        response = super().form_valid(form)
        refresh_bill_status(self.object)
        return response

    def get_success_url(self):
        return reverse_lazy("bill_detail", kwargs={"pk": self.object.pk})


class BillVoidView(OwnerRequiredMixin, View):
    template_name = "dashboard/bill_void_confirm.html"

    def get_bill(self, pk):
        return get_object_or_404(
            Bill.objects.filter(
                tenancy__room__house__owner=self.get_owner_profile()
            ),
            pk=pk,
        )

    def get(self, request, pk):
        bill = self.get_bill(pk)
        return render(request, self.template_name, {"bill": bill})

    def post(self, request, pk):
        bill = self.get_bill(pk)
        bill.void_bill()  # BR-029: mistaken bill marked void
        messages.success(
            request, f"Bill #{bill.bill_id} has been marked as Void (BR-029)."
        )
        return redirect("bill_detail", pk=bill.pk)


class BillItemCreateView(OwnerRequiredMixin, View):
    def post(self, request, pk):
        bill = get_object_or_404(
            Bill.objects.filter(
                tenancy__room__house__owner=self.get_owner_profile()
            ),
            pk=pk,
        )
        if not bill.can_edit:  # BR-028
            messages.error(
                request, "Cannot add charges to a fully paid or void bill."
            )
            return redirect("bill_detail", pk=bill.pk)

        form = BillItemForm(request.POST)
        if form.is_valid():
            item = form.save(commit=False)
            item.bill = bill
            try:
                item.save()  # Auto updates bill total (BR-026)
            except ValidationError as error:
                for message in error.messages:
                    messages.error(request, message)
                return redirect("bill_detail", pk=bill.pk)
            messages.success(
                request,
                f"Added charge: {item.get_charge_type_display()} of ₱{item.amount}.",
            )
        else:
            add_form_errors_as_messages(request, form)
        return redirect("bill_detail", pk=bill.pk)


class BillItemDeleteView(OwnerRequiredMixin, View):
    def post(self, request, pk):
        item = get_object_or_404(
            BillItem.objects.select_related("bill"),
            pk=pk,
            bill__tenancy__room__house__owner=self.get_owner_profile(),
        )
        bill = item.bill
        if not bill.can_edit:  # BR-028
            messages.error(
                request, "Cannot modify items on a fully paid or void bill."
            )
            return redirect("bill_detail", pk=bill.pk)

        # BR-023: At least one bill item must remain
        if bill.items.count() <= 1:
            messages.error(
                request,
                "A bill must have at least one bill item (BR-023). Cannot delete the last item.",
            )
            return redirect("bill_detail", pk=bill.pk)

        try:
            item.delete()  # Auto updates bill total (BR-026)
        except ValidationError as error:
            for message in error.messages:
                messages.error(request, message)
            return redirect("bill_detail", pk=bill.pk)
        messages.success(request, "Bill item deleted successfully.")
        return redirect("bill_detail", pk=bill.pk)


class PaymentCreateView(OwnerRequiredMixin, View):
    @transaction.atomic
    def post(self, request, pk):
        bill = get_object_or_404(
            Bill.objects.select_for_update().filter(
                tenancy__room__house__owner=self.get_owner_profile()
            ),
            pk=pk,
        )
        raw_key = (request.POST.get("idempotency_key") or "").strip()
        if raw_key and Payment.objects.filter(idempotency_key=raw_key).exists():
            messages.info(
                request, "This payment submission was already processed."
            )
            return redirect("bill_detail", pk=bill.pk)

        if bill.status == Bill.Status.VOID:
            messages.error(request, "Cannot record payments on a Void bill.")
            return redirect("bill_detail", pk=bill.pk)

        if bill.balance_remaining <= 0:
            messages.info(request, "This bill is already fully paid.")
            return redirect("bill_detail", pk=bill.pk)

        form = PaymentForm(bill=bill, data=request.POST)
        if form.is_valid():
            payment = form.save(commit=False)
            payment.bill = bill
            payment.recorded_by = self.get_owner_profile()
            payment.idempotency_key = form.cleaned_data.get("idempotency_key")
            try:
                payment.save()  # Auto updates bill status (BR-035)
            except IntegrityError:
                messages.info(
                    request, "This payment submission was already processed."
                )
                return redirect("bill_detail", pk=bill.pk)
            except ValidationError as error:
                for message in error.messages:
                    messages.error(request, message)
                return redirect("bill_detail", pk=bill.pk)
            messages.success(
                request,
                f"Payment of ₱{payment.amount_paid} recorded via {payment.get_method_display()} (BR-030).",
            )
        else:
            add_form_errors_as_messages(request, form)
        return redirect("bill_detail", pk=bill.pk)


class PaymentDeleteView(OwnerRequiredMixin, View):
    def post(self, request, pk):
        payment = get_object_or_404(
            Payment.objects.select_related("bill"),
            pk=pk,
            recorded_by=self.get_owner_profile(),
        )
        bill = payment.bill
        payment.delete()  # Recalculates bill status
        messages.success(request, "Payment record deleted.")
        return redirect("bill_detail", pk=bill.pk)


# ============================================================================
# Student Billing Views (Read-Only per BR-007, BR-037, BR-038)
# ============================================================================


class StudentBillListView(StudentRequiredMixin, ListView):
    template_name = "dashboard/student_bill_list.html"
    context_object_name = "bills"
    paginate_by = 25

    def get_student_profile(self):
        return getattr(self.request.user, "student_profile", None)

    def get_student_bills(self):
        student = self.get_student_profile()
        if student is None:
            return Bill.objects.none()
        return Bill.objects.filter(tenancy__student=student)

    def get_queryset(self):
        student_bills = self.get_student_bills()
        refresh_cutoff = timezone.now().date() + timedelta(days=3)
        for bill in (
            student_bills.exclude(
                status__in=[Bill.Status.PAID, Bill.Status.VOID]
            )
            .filter(due_date__lte=refresh_cutoff)
            .select_related(
                "tenancy__student", "tenancy__room", "tenancy__room__house"
            )
            .prefetch_related("payments")
            .iterator(chunk_size=100)
        ):
            refresh_bill_status(bill)

        payment_total = Coalesce(
            Sum("payments__amount_paid"),
            Value(Decimal("0.00")),
            output_field=DecimalField(max_digits=10, decimal_places=2),
        )
        return (
            student_bills.select_related(
                "tenancy",
                "tenancy__room",
                "tenancy__room__house",
            )
            .annotate(
                history_total_paid=payment_total,
                history_balance=Case(
                    When(
                        status=Bill.Status.VOID,
                        then=Value(Decimal("0.00")),
                    ),
                    default=F("total_amount") - F("history_total_paid"),
                    output_field=DecimalField(
                        max_digits=10,
                        decimal_places=2,
                    ),
                ),
            )
            .order_by("-period_start", "-bill_id")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        summary = {
            "active_count": 0,
            "settled_count": 0,
            "total_due": Decimal("0.00"),
        }
        active_statuses = {
            Bill.Status.UNPAID,
            Bill.Status.PARTIAL,
            Bill.Status.OVERDUE,
        }
        settled_statuses = {Bill.Status.PAID, Bill.Status.VOID}
        payment_total = Coalesce(
            Sum("payments__amount_paid"),
            Value(Decimal("0.00")),
            output_field=DecimalField(max_digits=10, decimal_places=2),
        )
        for row in (
            self.get_student_bills()
            .values("bill_id", "status", "total_amount")
            .annotate(total_paid=payment_total)
            .iterator(chunk_size=500)
        ):
            if row["status"] in active_statuses:
                summary["active_count"] += 1
                summary["total_due"] += max(
                    0, row["total_amount"] - row["total_paid"]
                )
            elif row["status"] in settled_statuses:
                summary["settled_count"] += 1

        context["active_bills_count"] = summary["active_count"]
        context["settled_bills_count"] = summary["settled_count"]
        context["total_bill_count"] = (
            summary["active_count"] + summary["settled_count"]
        )
        context["total_due"] = summary["total_due"]
        return context


class StudentBillDetailView(StudentRequiredMixin, DetailView):
    model = Bill
    template_name = "dashboard/student_bill_detail.html"
    context_object_name = "bill"

    def get_queryset(self):
        # BR-006: Student can view only their own bills
        student = getattr(self.request.user, "student_profile", None)
        if not student:
            return Bill.objects.none()
        return (
            Bill.objects.filter(tenancy__student=student)
            .select_related(
                "tenancy",
                "tenancy__student",
                "tenancy__student__user",
                "tenancy__room",
                "tenancy__room__house",
                "created_by",
            )
            .prefetch_related("items", "payments")
        )

    def get_object(self, queryset=None):
        bill = super().get_object(queryset)
        refresh_bill_status(bill)
        return bill


class StudentBillStatementDownloadView(StudentBillDetailView):
    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        bill = self.object
        styles = getSampleStyleSheet()
        buffer = BytesIO()
        document = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            leftMargin=15 * mm,
            rightMargin=15 * mm,
            topMargin=15 * mm,
            bottomMargin=15 * mm,
            title=f"PUYO Bill Statement #{bill.bill_id}",
            author="PUYO",
        )
        story = [
            Paragraph("PUYO - Statement of Account", styles["Title"]),
            Spacer(1, 4 * mm),
            Paragraph(f"Bill #{bill.bill_id}", styles["Heading2"]),
        ]

        statement_details = [
            ("Student", bill.tenancy.student.full_name),
            ("Email", bill.tenancy.student.user.email),
            ("Property", bill.tenancy.room.house.name),
            ("Room", bill.tenancy.room.room_number),
            (
                "Billing Period",
                f"{bill.period_start.isoformat()} to {bill.period_end.isoformat()}",
            ),
            ("Due Date", bill.due_date.isoformat()),
            ("Payment Status", bill.get_status_display()),
            ("Total Amount", f"PHP {bill.total_amount:,.2f}"),
            ("Total Paid", f"PHP {bill.total_payments:,.2f}"),
            ("Amount Due", f"PHP {bill.balance_remaining:,.2f}"),
        ]
        detail_rows = [
            [
                Paragraph(f"<b>{escape(label)}</b>", styles["BodyText"]),
                Paragraph(escape(str(value)), styles["BodyText"]),
            ]
            for label, value in statement_details
        ]
        story.extend(
            [
                Table(
                    detail_rows,
                    colWidths=[38 * mm, 142 * mm],
                    style=TableStyle(
                        [
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                        ]
                    ),
                ),
                Spacer(1, 6 * mm),
                Paragraph("Itemized Charges", styles["Heading2"]),
            ]
        )

        charge_rows = [["Category", "Description", "Amount (PHP)"]]
        charge_rows.extend(
            [
                [
                    Paragraph(
                        escape(item.get_charge_type_display()),
                        styles["BodyText"],
                    ),
                    Paragraph(escape(item.description or "-"), styles["BodyText"]),
                    f"{item.amount:,.2f}",
                ]
                for item in bill.items.all()
            ]
        )
        story.extend(
            [
                Table(
                    charge_rows,
                    colWidths=[35 * mm, 100 * mm, 45 * mm],
                    repeatRows=1,
                    style=TableStyle(
                        [
                            (
                                "BACKGROUND",
                                (0, 0),
                                (-1, 0),
                                colors.HexColor("#e2e8f0"),
                            ),
                            (
                                "GRID",
                                (0, 0),
                                (-1, -1),
                                0.5,
                                colors.HexColor("#cbd5e1"),
                            ),
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("ALIGN", (2, 1), (2, -1), "RIGHT"),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                            ("TOPPADDING", (0, 0), (-1, -1), 6),
                        ]
                    ),
                ),
                Spacer(1, 6 * mm),
                Paragraph("Payment Records", styles["Heading2"]),
            ]
        )

        payment_rows = [
            ["Receipt #", "Date Paid", "Method", "Remarks", "Amount (PHP)"]
        ]
        payment_rows.extend(
            [
                [
                    f"#{payment.payment_id}",
                    payment.payment_date.isoformat(),
                    Paragraph(
                        escape(payment.get_method_display()),
                        styles["BodyText"],
                    ),
                    Paragraph(escape(payment.remarks or "-"), styles["BodyText"]),
                    f"{payment.amount_paid:,.2f}",
                ]
                for payment in bill.payments.all()
            ]
        )
        if len(payment_rows) == 1:
            payment_rows.append(["", "", "", "No payments recorded", ""])
        story.append(
            Table(
                payment_rows,
                colWidths=[20 * mm, 32 * mm, 32 * mm, 64 * mm, 32 * mm],
                repeatRows=1,
                style=TableStyle(
                    [
                        (
                            "BACKGROUND",
                            (0, 0),
                            (-1, 0),
                            colors.HexColor("#e2e8f0"),
                        ),
                        (
                            "GRID",
                            (0, 0),
                            (-1, -1),
                            0.5,
                            colors.HexColor("#cbd5e1"),
                        ),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("ALIGN", (4, 1), (4, -1), "RIGHT"),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                        ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ]
                ),
            )
        )

        document.build(story)
        response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
        response["Content-Disposition"] = (
            f'attachment; filename="puyo-bill-statement-{bill.bill_id}.pdf"'
        )
        response["Cache-Control"] = "private, no-store"
        return response


class NotificationListView(StudentRequiredMixin, TemplateView):
    template_name = "dashboard/notification_list.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        student = getattr(self.request.user, "student_profile", None)
        if student:
            notifications = (
                Notification.objects.filter(student=student)
                .select_related(
                    "bill",
                    "bill__tenancy__room",
                    "bill__tenancy__room__house",
                )
                .order_by("-scheduled_at")
            )
        else:
            notifications = Notification.objects.none()
        context["notifications"] = notifications
        context["unread_count"] = notifications.filter(is_read=False).count()
        return context


class NotificationMarkReadView(StudentRequiredMixin, View):
    def post(self, request, pk):
        student = getattr(request.user, "student_profile", None)
        notification = get_object_or_404(
            Notification,
            pk=pk,
            student=student,
        )
        notification.is_read = True
        notification.save(update_fields=["is_read"])
        messages.success(request, "Reminder marked as read.")
        return redirect("notification_list")
