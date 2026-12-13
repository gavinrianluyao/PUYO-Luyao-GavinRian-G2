from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.core import mail
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import CustomUser, Owner, Student
from dashboard.admin import BillAdmin, BillItemAdmin, BillItemInline
from dashboard.forms import TenancyUpdateForm
from dashboard.models import Announcement, BoardingHouse, Room, Tenancy


class CustomErrorPageTests(TestCase):
    @override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver"])
    def test_bad_request_uses_custom_template(self):
        response = self.client.get("/", HTTP_HOST="invalid.example")

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "400 - Bad request", status_code=400)

    @override_settings(DEBUG=False)
    def test_permission_denied_uses_custom_template(self):
        student = CustomUser.objects.create_user(
            username="errorpagestudent",
            email="errorpagestudent@example.com",
            password="StudentPassword123!",
            role=CustomUser.Role.STUDENT,
        )
        self.client.force_login(student)

        response = self.client.get(reverse("admin_panel"))

        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "403 - Access denied", status_code=403)


class AnnouncementTests(TestCase):
    def setUp(self):
        self.owner_user = CustomUser.objects.create_user(
            username="announcementowner",
            email="announcementowner@example.com",
            password="OwnerPassword123!",
            role=CustomUser.Role.OWNER,
        )
        self.owner = Owner.objects.get(user=self.owner_user)
        self.other_owner_user = CustomUser.objects.create_user(
            username="otherannouncementowner",
            email="otherannouncementowner@example.com",
            password="OwnerPassword123!",
            role=CustomUser.Role.OWNER,
        )
        self.other_owner = Owner.objects.get(user=self.other_owner_user)
        self.student_user = CustomUser.objects.create_user(
            username="announcementstudent",
            email="announcementstudent@example.com",
            password="StudentPass123!",
            role=CustomUser.Role.STUDENT,
        )
        self.student = Student.objects.get(user=self.student_user)
        self.house = BoardingHouse.objects.create(
            owner=self.owner,
            name="Owner House",
            address="100 Owner Street",
        )
        self.room = Room.objects.create(
            house=self.house,
            room_number="A1",
            capacity=2,
            monthly_rate=Decimal("2500.00"),
        )
        self.tenancy = Tenancy.objects.create(
            student=self.student,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("2500.00"),
        )
        self.other_house = BoardingHouse.objects.create(
            owner=self.other_owner,
            name="Other Owner House",
            address="200 Other Street",
        )

    def create_announcement(self, house=None, posted_by=None, **kwargs):
        return Announcement.objects.create(
            house=house or self.house,
            posted_by=posted_by or self.owner,
            title=kwargs.pop("title", "Water maintenance"),
            content=kwargs.pop("content", "Water service is unavailable at noon."),
            **kwargs,
        )

    def test_owner_can_create_edit_and_delete_announcement(self):
        self.client.force_login(self.owner_user)
        response = self.client.post(
            reverse("announcement_add"),
            {
                "house": self.house.pk,
                "title": "Water maintenance",
                "content": "Water service is unavailable at noon.",
                "posted_by": self.other_owner.pk,
            },
        )

        self.assertRedirects(response, reverse("announcement_list"))
        announcement = Announcement.objects.get()
        self.assertEqual(announcement.house, self.house)
        self.assertEqual(announcement.posted_by, self.owner)
        self.assertTrue(announcement.posted_at)

        response = self.client.post(
            reverse("announcement_edit", kwargs={"pk": announcement.pk}),
            {
                "house": self.house.pk,
                "title": "Updated maintenance",
                "content": "Service has been restored.",
            },
        )
        self.assertRedirects(response, reverse("announcement_list"))
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Updated maintenance")
        self.assertEqual(announcement.posted_by, self.owner)

        response = self.client.post(
            reverse("announcement_delete", kwargs={"pk": announcement.pk}),
            follow=True,
        )
        self.assertContains(response, "Announcement deleted successfully.")
        self.assertFalse(Announcement.objects.filter(pk=announcement.pk).exists())
        self.assertTrue(BoardingHouse.objects.filter(pk=self.house.pk).exists())

    def test_announcement_forms_restrict_houses_and_require_content(self):
        self.client.force_login(self.owner_user)

        response = self.client.post(
            reverse("announcement_add"),
            {
                "house": self.other_house.pk,
                "title": "Unauthorized house",
                "content": "This should not be saved.",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Select a valid choice")
        self.assertFalse(Announcement.objects.exists())

        response = self.client.post(
            reverse("announcement_add"),
            {"house": self.house.pk, "title": " ", "content": " "},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a title for the announcement.")
        self.assertContains(response, "Enter announcement content.")
        self.assertFalse(Announcement.objects.exists())

    def test_student_sees_only_current_house_announcements_as_read_only(self):
        announcement = self.create_announcement(
            content='<script>alert("notice")</script>'
        )
        other_announcement = self.create_announcement(
            house=self.other_house,
            posted_by=self.other_owner,
            title="Private notice",
            content="For another owner's tenants.",
        )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse("announcement_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, announcement.title)
        self.assertContains(
            response, "&lt;script&gt;alert(&quot;notice&quot;)&lt;/script&gt;"
        )
        self.assertNotContains(response, '<script>alert("notice")</script>')
        self.assertNotContains(response, other_announcement.title)
        self.assertNotContains(response, reverse("announcement_add"))

        response = self.client.get(
            reverse(
                "boarding_house_detail",
                kwargs={"pk": self.house.pk},
            )
        )
        self.assertContains(response, announcement.title)

        response = self.client.get(reverse("announcement_add"))
        self.assertEqual(response.status_code, 403)
        response = self.client.get(
            reverse("announcement_edit", kwargs={"pk": announcement.pk})
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.post(
            reverse("announcement_delete", kwargs={"pk": announcement.pk})
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            Announcement.objects.filter(pk=announcement.pk).exists()
        )

        self.tenancy.end_tenancy(end_date=date.today())
        response = self.client.get(reverse("announcement_list"))
        self.assertNotContains(response, announcement.title)

    def test_owner_announcement_list_and_mutations_are_house_scoped(self):
        own_announcement = self.create_announcement()
        other_announcement = self.create_announcement(
            house=self.other_house,
            posted_by=self.other_owner,
            title="Other owner's announcement",
        )
        self.client.force_login(self.owner_user)

        response = self.client.get(reverse("announcement_list"))
        self.assertContains(response, own_announcement.title)
        self.assertNotContains(response, other_announcement.title)

        response = self.client.get(
            reverse("announcement_edit", kwargs={"pk": other_announcement.pk})
        )
        self.assertEqual(response.status_code, 404)
        response = self.client.post(
            reverse("announcement_delete", kwargs={"pk": other_announcement.pk})
        )
        self.assertEqual(response.status_code, 404)
        self.assertTrue(
            Announcement.objects.filter(pk=other_announcement.pk).exists()
        )

    def test_model_rejects_announcement_posted_for_another_owners_house(self):
        with self.assertRaises(ValidationError):
            self.create_announcement(posted_by=self.other_owner)


class RoomAssignmentTests(TestCase):
    def setUp(self):
        # Create Owner 1
        self.owner_user = CustomUser.objects.create_user(
            username="testowner",
            email="owner@example.com",
            password="OwnerPassword123!",
            role=CustomUser.Role.OWNER,
        )
        self.owner = Owner.objects.get(user=self.owner_user)

        # Create Owner 2 (for multi-tenant isolation tests)
        self.owner_user2 = CustomUser.objects.create_user(
            username="otherowner",
            email="otherowner@example.com",
            password="OwnerPassword123!",
            role=CustomUser.Role.OWNER,
        )
        self.owner2 = Owner.objects.get(user=self.owner_user2)

        # Create Boarding House for Owner 1 (BR-010)
        self.house = BoardingHouse.objects.create(
            owner=self.owner,
            name="Sunrise Dormitory",
            address="123 University Ave",
            house_rules="No loud noise after 10 PM. No smoking inside.",
        )

        # Create Room (BR-011, BR-012)
        self.room = Room.objects.create(
            house=self.house,
            room_number="101",
            capacity=2,
            monthly_rate=Decimal("3500.00"),
            status=Room.Status.AVAILABLE,
        )

        # Create Student 1
        self.student_user1 = CustomUser.objects.create_user(
            username="student1",
            email="student1@example.com",
            password="StudentPass123!",
            role=CustomUser.Role.STUDENT,
        )
        self.student1 = Student.objects.get(user=self.student_user1)

        # Create Student 2
        self.student_user2 = CustomUser.objects.create_user(
            username="student2",
            email="student2@example.com",
            password="StudentPass123!",
            role=CustomUser.Role.STUDENT,
        )
        self.student2 = Student.objects.get(user=self.student_user2)

        # Create Student 3
        self.student_user3 = CustomUser.objects.create_user(
            username="student3",
            email="student3@example.com",
            password="StudentPass123!",
            role=CustomUser.Role.STUDENT,
        )
        self.student3 = Student.objects.get(user=self.student_user3)

    # ------------------------------------------------------------------------
    # Business Rules Tests
    # ------------------------------------------------------------------------

    def test_room_number_unique_per_house(self):
        """BR-011: Room number must be unique within a boarding house."""
        with self.assertRaises(IntegrityError):
            Room.objects.create(
                house=self.house,
                room_number="101",
                capacity=1,
                monthly_rate=Decimal("3000.00"),
            )

    def test_successful_tenancy_assignment(self):
        """BR-018: Assigning a student to an available room records start date and rent."""
        tenancy = Tenancy.objects.create(
            student=self.student1,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        self.assertEqual(tenancy.status, Tenancy.Status.ACTIVE)
        self.assertEqual(tenancy.monthly_rent, Decimal("3500.00"))
        # Room is not full yet (1/2), so still Available
        self.room.refresh_from_db()
        self.assertEqual(self.room.status, Room.Status.AVAILABLE)

    def test_room_status_becomes_occupied_when_full(self):
        """BR-015: When a room reaches capacity, status changes to Occupied."""
        Tenancy.objects.create(
            student=self.student1,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        Tenancy.objects.create(
            student=self.student2,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        self.room.refresh_from_db()
        self.assertEqual(self.room.status, Room.Status.OCCUPIED)

    def test_cannot_assign_to_occupied_or_full_room(self):
        """BR-013, BR-014: Cannot assign to a room that is not Available or exceeds capacity."""
        Tenancy.objects.create(
            student=self.student1,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        Tenancy.objects.create(
            student=self.student2,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        with self.assertRaises(ValidationError):
            tenancy3 = Tenancy(
                student=self.student3,
                room=self.room,
                start_date=date.today(),
                monthly_rent=Decimal("3500.00"),
            )
            tenancy3.clean()

    def test_cannot_assign_to_maintenance_room(self):
        """BR-013: A room can be assigned only if its status is Available."""
        maint_room = Room.objects.create(
            house=self.house,
            room_number="102",
            capacity=2,
            monthly_rate=Decimal("3000.00"),
            status=Room.Status.MAINTENANCE,
        )
        with self.assertRaises(ValidationError):
            tenancy = Tenancy(
                student=self.student1,
                room=maint_room,
                start_date=date.today(),
                monthly_rent=Decimal("3000.00"),
            )
            tenancy.clean()

    def test_cannot_reactivate_ended_tenancy_in_full_room(self):
        Tenancy.objects.create(
            student=self.student1,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        Tenancy.objects.create(
            student=self.student2,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        ended_tenancy = Tenancy.objects.create(
            student=self.student3,
            room=self.room,
            start_date=date.today(),
            end_date=date.today(),
            monthly_rent=Decimal("3500.00"),
            status=Tenancy.Status.ENDED,
        )

        form = TenancyUpdateForm(
            data={
                "monthly_rent": "3500.00",
                "start_date": str(date.today()),
                "end_date": "",
                "status": Tenancy.Status.ACTIVE,
            },
            instance=ended_tenancy,
        )
        self.assertFalse(form.is_valid())

        ended_tenancy.status = Tenancy.Status.ACTIVE
        ended_tenancy.end_date = None
        with self.assertRaises(ValidationError):
            ended_tenancy.save()

        ended_tenancy.refresh_from_db()
        self.assertEqual(ended_tenancy.status, Tenancy.Status.ENDED)

    def test_cannot_reactivate_ended_tenancy_in_unavailable_room(self):
        unavailable_room = Room.objects.create(
            house=self.house,
            room_number="105",
            capacity=2,
            monthly_rate=Decimal("3500.00"),
            status=Room.Status.MAINTENANCE,
        )
        ended_tenancy = Tenancy.objects.create(
            student=self.student1,
            room=unavailable_room,
            start_date=date.today(),
            end_date=date.today(),
            monthly_rent=Decimal("3500.00"),
            status=Tenancy.Status.ENDED,
        )

        ended_tenancy.status = Tenancy.Status.ACTIVE
        ended_tenancy.end_date = None
        with self.assertRaises(ValidationError):
            ended_tenancy.save()

    def test_can_reactivate_ended_tenancy_when_room_is_available(self):
        ended_tenancy = Tenancy.objects.create(
            student=self.student1,
            room=self.room,
            start_date=date.today(),
            end_date=date.today(),
            monthly_rent=Decimal("3500.00"),
            status=Tenancy.Status.ENDED,
        )

        ended_tenancy.status = Tenancy.Status.ACTIVE
        ended_tenancy.end_date = None
        ended_tenancy.save()

        ended_tenancy.refresh_from_db()
        self.assertEqual(ended_tenancy.status, Tenancy.Status.ACTIVE)

    def test_student_can_only_have_one_active_tenancy(self):
        """BR-017: A student can have only one active tenancy at a time."""
        Tenancy.objects.create(
            student=self.student1,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        room2 = Room.objects.create(
            house=self.house,
            room_number="103",
            capacity=1,
            monthly_rate=Decimal("4000.00"),
            status=Room.Status.AVAILABLE,
        )
        with self.assertRaises(ValidationError):
            second_tenancy = Tenancy(
                student=self.student1,
                room=room2,
                start_date=date.today(),
                monthly_rent=Decimal("4000.00"),
            )
            second_tenancy.clean()

    def test_end_date_cannot_be_earlier_than_start_date(self):
        """BR-019: End date cannot be earlier than start date."""
        with self.assertRaises(ValidationError):
            tenancy = Tenancy(
                student=self.student1,
                room=self.room,
                start_date=date.today(),
                end_date=date.today() - timedelta(days=5),
                monthly_rent=Decimal("3500.00"),
            )
            tenancy.clean()

    def test_end_tenancy_restores_room_availability(self):
        """BR-015, BR-020: Ending a tenancy sets status to Ended and updates room status."""
        single_room = Room.objects.create(
            house=self.house,
            room_number="104",
            capacity=1,
            monthly_rate=Decimal("5000.00"),
            status=Room.Status.AVAILABLE,
        )
        tenancy = Tenancy.objects.create(
            student=self.student1,
            room=single_room,
            start_date=date.today(),
            monthly_rent=Decimal("5000.00"),
        )
        single_room.refresh_from_db()
        self.assertEqual(single_room.status, Room.Status.OCCUPIED)

        # End tenancy
        tenancy.end_tenancy(end_date=date.today())
        self.assertEqual(tenancy.status, Tenancy.Status.ENDED)
        self.assertIsNotNone(tenancy.end_date)

        single_room.refresh_from_db()
        self.assertEqual(single_room.status, Room.Status.AVAILABLE)

    def test_owner_dashboard_lists_active_tenants_across_owned_houses_only(self):
        second_house = BoardingHouse.objects.create(
            owner=self.owner,
            name="Cedar House",
            address="200 Cedar Road",
        )
        second_room = Room.objects.create(
            house=second_house,
            room_number="201",
            capacity=2,
            monthly_rate=Decimal("4000.00"),
        )
        other_house = BoardingHouse.objects.create(
            owner=self.owner2,
            name="Private Other House",
            address="Other Owner Address",
        )
        other_room = Room.objects.create(
            house=other_house,
            room_number="301",
            capacity=1,
            monthly_rate=Decimal("3000.00"),
        )
        Tenancy.objects.create(
            student=self.student1,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        Tenancy.objects.create(
            student=self.student2,
            room=second_room,
            start_date=date.today(),
            monthly_rent=Decimal("4000.00"),
        )
        Tenancy.objects.create(
            student=self.student3,
            room=other_room,
            start_date=date.today(),
            monthly_rent=Decimal("3000.00"),
        )
        self.client.force_login(self.owner_user)

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["houses_count"], 2)
        self.assertEqual(response.context["active_tenancies_count"], 2)
        self.assertEqual(len(response.context["active_tenancies"]), 2)
        self.assertContains(response, self.student1.full_name)
        self.assertContains(response, self.student2.full_name)
        self.assertContains(response, "Cedar House")
        self.assertNotContains(response, self.student3.full_name)
        self.assertNotContains(response, "Private Other House")

    def test_student_dashboard_displays_room_assignment_and_rules(self):
        """BR-044, BR-045: Student can view their own room assignment and house rules."""
        Tenancy.objects.create(
            student=self.student1,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        self.client.force_login(self.student_user1)
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "Sunrise Dormitory")
        self.assertContains(response, "Room 101")
        self.assertContains(response, "3500.00")
        self.assertContains(response, "No loud noise after 10 PM")

    def test_student_dashboard_shows_only_active_house_announcements(self):
        other_house = BoardingHouse.objects.create(
            owner=self.owner2,
            name="Other Boarding House",
            address="789 Avenue",
        )
        own_announcement = Announcement.objects.create(
            house=self.house,
            posted_by=self.owner,
            title="Water maintenance",
            content='<script>alert("notice")</script>',
        )
        other_announcement = Announcement.objects.create(
            house=other_house,
            posted_by=self.owner2,
            title="Other house notice",
            content="This notice is for another house.",
        )
        tenancy = Tenancy.objects.create(
            student=self.student1,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        self.client.force_login(self.student_user1)

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, own_announcement.title)
        self.assertContains(
            response, "&lt;script&gt;alert(&quot;notice&quot;)&lt;/script&gt;"
        )
        self.assertNotContains(response, '<script>alert("notice")</script>')
        self.assertNotContains(response, other_announcement.title)

        tenancy.end_tenancy(end_date=date.today())
        response = self.client.get(reverse("dashboard"))
        self.assertNotContains(response, own_announcement.title)

    def test_student_can_view_only_their_active_boarding_house_information(self):
        unsafe_rules = '<script>alert("unsafe")</script>'
        self.house.house_rules = unsafe_rules
        self.house.save(update_fields=["house_rules"])
        tenancy = Tenancy.objects.create(
            student=self.student1,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        other_house = BoardingHouse.objects.create(
            owner=self.owner2,
            name="Other Owner's House",
            address="789 Avenue",
            house_rules="Other owner's private rules.",
        )
        other_room = Room.objects.create(
            house=other_house,
            room_number="301",
            capacity=1,
            monthly_rate=Decimal("3000.00"),
        )
        Tenancy.objects.create(
            student=self.student2,
            room=other_room,
            start_date=date.today(),
            monthly_rent=Decimal("3000.00"),
        )

        self.client.force_login(self.student_user1)
        url = reverse("boarding_house_detail", kwargs={"pk": self.house.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sunrise Dormitory")
        self.assertContains(response, "123 University Ave")
        self.assertContains(
            response, "&lt;script&gt;alert(&quot;unsafe&quot;)&lt;/script&gt;"
        )
        self.assertNotContains(response, unsafe_rules)

        response = self.client.get(
            reverse("boarding_house_detail", kwargs={"pk": other_house.pk})
        )
        self.assertEqual(response.status_code, 404)

        tenancy.end_tenancy(end_date=date.today())
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    # ------------------------------------------------------------------------
    # Full CRUD Flow Tests (Vertical Slice Requirements)
    # ------------------------------------------------------------------------

    def test_boarding_house_crud(self):
        """Requirement 3: Boarding House Create, Read, Update, Delete."""
        self.client.force_login(self.owner_user)

        # CREATE
        response = self.client.post(
            reverse("boarding_house_add"),
            {
                "name": "Moonlight Dorm",
                "address": "456 College Blvd",
                "house_rules": "Gate closes at 11 PM.",
            },
            follow=True,
        )
        self.assertContains(response, "Boarding house added successfully.")
        new_house = BoardingHouse.objects.get(name="Moonlight Dorm")
        self.assertEqual(new_house.owner, self.owner)

        # READ (on dashboard)
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "Moonlight Dorm")

        # UPDATE
        response = self.client.post(
            reverse("boarding_house_edit", kwargs={"pk": new_house.pk}),
            {
                "name": "Moonlight Dormitory Updated",
                "address": "456 College Blvd Updated",
                "house_rules": "Gate closes at midnight.",
            },
            follow=True,
        )
        self.assertContains(response, "Boarding house updated successfully.")
        new_house.refresh_from_db()
        self.assertEqual(new_house.name, "Moonlight Dormitory Updated")
        response = self.client.get(
            reverse("boarding_house_detail", kwargs={"pk": new_house.pk})
        )
        self.assertContains(response, "Moonlight Dormitory Updated")
        self.assertContains(response, "456 College Blvd Updated")
        self.assertContains(response, "Gate closes at midnight.")

        # DELETE
        response = self.client.post(
            reverse("boarding_house_delete", kwargs={"pk": new_house.pk}),
            follow=True,
        )
        self.assertContains(response, "Boarding house deleted successfully.")
        self.assertFalse(BoardingHouse.objects.filter(pk=new_house.pk).exists())

    def test_room_crud(self):
        """Requirement 3: Room Create, Read, Update, Delete."""
        self.client.force_login(self.owner_user)

        # CREATE
        response = self.client.post(
            reverse("room_add"),
            {
                "house": self.house.pk,
                "room_number": "201",
                "capacity": 3,
                "monthly_rate": "2800.00",
                "status": Room.Status.AVAILABLE,
            },
            follow=True,
        )
        self.assertContains(response, "Room added successfully.")
        new_room = Room.objects.get(house=self.house, room_number="201")
        self.assertEqual(new_room.capacity, 3)

        # READ (on the room management page)
        response = self.client.get(reverse("room_list"))
        self.assertContains(response, "Room 201")

        # UPDATE
        response = self.client.post(
            reverse("room_edit", kwargs={"pk": new_room.pk}),
            {
                "house": self.house.pk,
                "room_number": "201",
                "capacity": 4,
                "monthly_rate": "3000.00",
                "status": Room.Status.AVAILABLE,
            },
            follow=True,
        )
        self.assertContains(response, "Room updated successfully.")
        new_room.refresh_from_db()
        self.assertEqual(new_room.capacity, 4)
        self.assertEqual(new_room.monthly_rate, Decimal("3000.00"))

        # DELETE
        response = self.client.post(
            reverse("room_delete", kwargs={"pk": new_room.pk}),
            follow=True,
        )
        self.assertContains(response, "Room deleted successfully.")
        self.assertFalse(Room.objects.filter(pk=new_room.pk).exists())

    def test_room_management_lists_owned_rooms_and_validates_filters(self):
        second_house = BoardingHouse.objects.create(
            owner=self.owner,
            name="Cedar House",
            address="200 Cedar Road",
        )
        maintenance_room = Room.objects.create(
            house=second_house,
            room_number="202",
            capacity=2,
            monthly_rate=Decimal("3200.00"),
            status=Room.Status.MAINTENANCE,
        )
        other_house = BoardingHouse.objects.create(
            owner=self.owner2,
            name="Private Other House",
            address="Other Owner Address",
        )
        other_room = Room.objects.create(
            house=other_house,
            room_number="301",
            capacity=1,
            monthly_rate=Decimal("3000.00"),
        )
        self.client.force_login(self.owner_user)

        response = self.client.get(reverse("room_list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["paginator"].count, 2)
        self.assertContains(response, "Room 101")
        self.assertContains(response, "Room 202")
        self.assertNotContains(response, other_room.room_number)

        response = self.client.get(
            reverse("room_list"),
            {"house": second_house.pk, "status": Room.Status.MAINTENANCE},
        )

        self.assertEqual(response.context["paginator"].count, 1)
        self.assertContains(response, maintenance_room.room_number)
        self.assertNotContains(response, "Room 101")

        response = self.client.get(
            reverse("room_list"), {"house": other_house.pk}
        )

        self.assertEqual(response.context["paginator"].count, 0)
        self.assertContains(response, "Select a valid choice")
        self.assertNotContains(response, other_room.room_number)

    def test_room_updates_enforce_capacity_and_occupancy_status(self):
        Tenancy.objects.create(
            student=self.student1,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        Tenancy.objects.create(
            student=self.student2,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3500.00"),
        )
        self.client.force_login(self.owner_user)

        response = self.client.post(
            reverse("room_edit", kwargs={"pk": self.room.pk}),
            {
                "house": self.house.pk,
                "room_number": self.room.room_number,
                "capacity": 2,
                "monthly_rate": "3500.00",
                "status": Room.Status.AVAILABLE,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.room.refresh_from_db()
        self.assertEqual(self.room.status, Room.Status.OCCUPIED)

        response = self.client.post(
            reverse("room_edit", kwargs={"pk": self.room.pk}),
            {
                "house": self.house.pk,
                "room_number": self.room.room_number,
                "capacity": 1,
                "monthly_rate": "3500.00",
                "status": Room.Status.AVAILABLE,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Capacity cannot be lower than the number of active tenants.",
        )
        self.room.refresh_from_db()
        self.assertEqual(self.room.capacity, 2)
        self.assertEqual(self.room.status, Room.Status.OCCUPIED)

        response = self.client.post(
            reverse("room_edit", kwargs={"pk": self.room.pk}),
            {
                "house": self.house.pk,
                "room_number": self.room.room_number,
                "capacity": 2,
                "monthly_rate": "3500.00",
                "status": Room.Status.MAINTENANCE,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.room.refresh_from_db()
        self.assertEqual(self.room.status, Room.Status.MAINTENANCE)

    def test_tenancy_crud_and_end(self):
        """Requirement 3: Tenancy Create, Read, Update, End, Delete."""
        self.client.force_login(self.owner_user)

        # CREATE
        response = self.client.post(
            reverse("room_assign"),
            {
                "student": self.student1.pk,
                "room": self.room.pk,
                "start_date": str(date.today()),
                "monthly_rent": "3500.00",
            },
            follow=True,
        )
        self.assertContains(response, "Student assigned to room successfully.")
        tenancy = Tenancy.objects.get(student=self.student1, room=self.room)

        # READ (on admin panel)
        response = self.client.get(reverse("admin_panel"))
        self.assertContains(response, self.student1.full_name)
        self.assertContains(response, "Room 101")

        # UPDATE
        response = self.client.post(
            reverse("tenancy_edit", kwargs={"pk": tenancy.pk}),
            {
                "monthly_rent": "3200.00",
                "start_date": str(date.today()),
                "status": Tenancy.Status.ACTIVE,
            },
            follow=True,
        )
        self.assertContains(response, "Tenancy updated successfully.")
        tenancy.refresh_from_db()
        self.assertEqual(tenancy.monthly_rent, Decimal("3200.00"))

        # END
        response = self.client.post(
            reverse("tenancy_end", kwargs={"pk": tenancy.pk}),
            {"end_date": str(date.today())},
            follow=True,
        )
        self.assertContains(response, "has been ended.")
        tenancy.refresh_from_db()
        self.assertEqual(tenancy.status, Tenancy.Status.ENDED)

        # DELETE
        response = self.client.post(
            reverse("tenancy_delete", kwargs={"pk": tenancy.pk}),
            follow=True,
        )
        self.assertContains(response, "Tenancy record deleted successfully.")
        self.assertFalse(Tenancy.objects.filter(pk=tenancy.pk).exists())

    # ------------------------------------------------------------------------
    # Role-Based Access and Multi-Tenant Isolation Tests (Requirements 5 & 6)
    # ------------------------------------------------------------------------

    def test_student_cannot_access_owner_views(self):
        """Requirement 5 & 6: Non-owners cannot access room assignment or owner endpoints."""
        self.client.force_login(self.student_user1)

        endpoints = [
            reverse("admin_panel"),
            reverse("room_list"),
            reverse("boarding_house_add"),
            reverse("room_add"),
            reverse("room_assign"),
        ]
        for url in endpoints:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 403)

    def test_owner_cannot_modify_other_owner_records(self):
        """Requirement 5: Users can only view and modify their own records."""
        # Create house for Owner 2
        other_house = BoardingHouse.objects.create(
            owner=self.owner2,
            name="Other Dorm",
            address="789 Avenue",
        )
        other_room = Room.objects.create(
            house=other_house,
            room_number="301",
            capacity=1,
            monthly_rate=Decimal("3000.00"),
        )

        # Log in as Owner 1 and attempt to edit Owner 2's room
        self.client.force_login(self.owner_user)
        response = self.client.get(reverse("room_edit", kwargs={"pk": other_room.pk}))
        self.assertEqual(response.status_code, 404)

        # Attempt to delete Owner 2's house
        response = self.client.post(
            reverse("boarding_house_delete", kwargs={"pk": other_house.pk})
        )
        self.assertEqual(response.status_code, 404)

        response = self.client.get(
            reverse("boarding_house_detail", kwargs={"pk": other_house.pk})
        )
        self.assertEqual(response.status_code, 404)



from dashboard.models import (
    Bill,
    BillItem,
    Notification,
    Payment,
    check_and_create_bill_reminders,
)


class BillingTests(TestCase):
    def setUp(self):
        # Create Owner 1
        self.owner_user = CustomUser.objects.create_user(
            username="billowner",
            email="billowner@example.com",
            password="OwnerPassword123!",
            role=CustomUser.Role.OWNER,
        )
        self.owner = Owner.objects.get(user=self.owner_user)

        # Create Owner 2 (isolation test)
        self.owner_user2 = CustomUser.objects.create_user(
            username="otherbillowner",
            email="otherbillowner@example.com",
            password="OwnerPassword123!",
            role=CustomUser.Role.OWNER,
        )
        self.owner2 = Owner.objects.get(user=self.owner_user2)

        # Boarding House
        self.house = BoardingHouse.objects.create(
            owner=self.owner,
            name="Green Valley Dorm",
            address="100 Valley Rd",
            house_rules="Quiet hours 10 PM.",
        )
        self.room = Room.objects.create(
            house=self.house,
            room_number="101",
            capacity=1,
            monthly_rate=Decimal("3000.00"),
            status=Room.Status.AVAILABLE,
        )

        # Student
        self.student_user = CustomUser.objects.create_user(
            username="billstudent",
            email="billstudent@example.com",
            password="StudentPass123!",
            role=CustomUser.Role.STUDENT,
        )
        self.student = Student.objects.get(user=self.student_user)

        # Tenancy
        self.tenancy = Tenancy.objects.create(
            student=self.student,
            room=self.room,
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("3000.00"),
        )

    def create_bill_with_item(self, period_start=None):
        period_start = period_start or date.today() + timedelta(days=30)
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=period_start,
            period_end=period_start + timedelta(days=30),
            due_date=period_start + timedelta(days=4),
        )
        item = BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )
        return bill, item

    def test_bill_creation_and_item_summation(self):
        """BR-022, BR-025, BR-026: Bill belongs to tenancy, total equals sum of items."""
        period_start = date.today() + timedelta(days=30)
        period_end = period_start + timedelta(days=27)
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=period_start,
            period_end=period_end,
            due_date=period_start + timedelta(days=4),
        )
        BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.RENT,
            description="February Rent",
            amount=Decimal("3000.00"),
        )
        BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.ELECTRIC,
            description="Aircon Consumption",
            amount=Decimal("450.00"),
        )
        bill.refresh_from_db()
        self.assertEqual(bill.total_amount, Decimal("3450.00"))
        self.assertEqual(bill.status, Bill.Status.UNPAID)
        self.assertEqual(bill.balance_remaining, Decimal("3450.00"))

    def test_due_date_cannot_be_earlier_than_period_start(self):
        """BR-024: Due date cannot be earlier than period start."""
        with self.assertRaises(ValidationError):
            bill = Bill(
                tenancy=self.tenancy,
                created_by=self.owner,
                period_start=date(2026, 3, 1),
                period_end=date(2026, 3, 31),
                due_date=date(2026, 2, 25),
            )
            bill.clean()

    def test_duplicate_billing_period_prevented(self):
        """BR-027: A tenancy cannot have two bills for the same billing period."""
        Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date(2026, 4, 1),
            period_end=date(2026, 4, 30),
            due_date=date(2026, 4, 5),
        )
        with self.assertRaises(ValidationError):
            duplicate_bill = Bill(
                tenancy=self.tenancy,
                created_by=self.owner,
                period_start=date(2026, 4, 1),
                period_end=date(2026, 4, 30),
                due_date=date(2026, 4, 10),
            )
            duplicate_bill.clean()

    def test_voided_bill_does_not_block_reissue_for_same_period(self):
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date(2026, 4, 1),
            period_end=date(2026, 4, 30),
            due_date=date(2026, 4, 5),
        )
        bill.void_bill()

        replacement = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date(2026, 4, 1),
            period_end=date(2026, 4, 30),
            due_date=date(2026, 4, 5),
        )

        self.assertNotEqual(bill.pk, replacement.pk)

    @patch(
        "dashboard.management.commands.generate_recurring_bills.timezone.localdate",
        return_value=date(2026, 4, 10),
    )
    def test_recurring_billing_creates_current_month_rent_idempotently(self, _today):
        other_student_user = CustomUser.objects.create_user(
            username="recurringstudent2",
            email="recurringstudent2@example.com",
            password="StudentPass123!",
            role=CustomUser.Role.STUDENT,
        )
        other_student = Student.objects.get(user=other_student_user)
        other_house = BoardingHouse.objects.create(
            owner=self.owner2,
            name="Other Recurring House",
            address="200 Other Street",
        )
        other_room = Room.objects.create(
            house=other_house,
            room_number="201",
            capacity=1,
            monthly_rate=Decimal("2000.00"),
            status=Room.Status.AVAILABLE,
        )
        other_tenancy = Tenancy.objects.create(
            student=other_student,
            room=other_room,
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("2000.00"),
        )
        output = StringIO()

        call_command("generate_recurring_bills", stdout=output)

        bill = Bill.objects.get(
            tenancy=self.tenancy,
            period_start=date(2026, 4, 1),
            period_end=date(2026, 4, 30),
        )
        self.assertEqual(bill.created_by, self.owner)
        self.assertEqual(bill.due_date, date(2026, 4, 6))
        self.assertEqual(bill.total_amount, Decimal("3000.00"))
        item = bill.items.get()
        self.assertEqual(item.charge_type, BillItem.ChargeType.RENT)
        self.assertEqual(item.amount, Decimal("3000.00"))
        other_bill = Bill.objects.get(tenancy=other_tenancy)
        self.assertEqual(other_bill.created_by, self.owner2)

        call_command("generate_recurring_bills", stdout=StringIO())
        self.assertEqual(
            Bill.objects.filter(
                tenancy=self.tenancy,
                period_start=date(2026, 4, 1),
                period_end=date(2026, 4, 30),
            ).count(),
            1,
        )

    @patch(
        "dashboard.management.commands.generate_recurring_bills.timezone.localdate",
        return_value=date(2026, 4, 20),
    )
    def test_recurring_billing_charges_full_rent_for_first_partial_month(
        self, _today
    ):
        self.tenancy.start_date = date(2026, 4, 15)
        self.tenancy.save()

        call_command("generate_recurring_bills", stdout=StringIO())

        bill = Bill.objects.get(tenancy=self.tenancy)
        self.assertEqual(bill.period_start, date(2026, 4, 15))
        self.assertEqual(bill.period_end, date(2026, 4, 30))
        self.assertEqual(bill.due_date, date(2026, 4, 20))
        self.assertEqual(bill.total_amount, Decimal("3000.00"))

    @patch(
        "dashboard.management.commands.generate_recurring_bills.timezone.localdate",
        return_value=date(2026, 4, 10),
    )
    def test_recurring_billing_skips_ended_and_zero_rent_tenancies(
        self, _today
    ):
        self.tenancy.monthly_rent = Decimal("0.00")
        self.tenancy.save()
        output = StringIO()
        errors = StringIO()

        call_command("generate_recurring_bills", stdout=output, stderr=errors)

        self.assertFalse(Bill.objects.filter(tenancy=self.tenancy).exists())
        self.assertIn("monthly rent must be greater than zero", errors.getvalue())

        self.tenancy.monthly_rent = Decimal("3000.00")
        self.tenancy.save()
        self.tenancy.end_tenancy(date(2026, 4, 9))
        call_command("generate_recurring_bills", stdout=StringIO())
        self.assertFalse(Bill.objects.filter(tenancy=self.tenancy).exists())

    @patch(
        "dashboard.management.commands.generate_recurring_bills.timezone.localdate",
        return_value=date(2026, 4, 10),
    )
    def test_recurring_billing_does_not_recreate_voided_period(self, _today):
        voided_bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date(2026, 4, 1),
            period_end=date(2026, 4, 30),
            due_date=date(2026, 4, 6),
        )
        BillItem.objects.create(
            bill=voided_bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )
        voided_bill.void_bill()

        call_command("generate_recurring_bills", stdout=StringIO())

        self.assertEqual(
            Bill.objects.filter(
                tenancy=self.tenancy,
                period_start=date(2026, 4, 1),
                period_end=date(2026, 4, 30),
            ).count(),
            1,
        )
        self.assertEqual(voided_bill.items.count(), 1)

    @patch(
        "dashboard.management.commands.generate_recurring_bills.timezone.localdate",
        return_value=date(2026, 4, 10),
    )
    def test_recurring_billing_skips_overlapping_manual_rent_bill(self, _today):
        manual_bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date(2026, 4, 1),
            period_end=date(2026, 4, 15),
            due_date=date(2026, 4, 6),
        )
        BillItem.objects.create(
            bill=manual_bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("1500.00"),
        )

        call_command("generate_recurring_bills", stdout=StringIO())

        self.assertEqual(Bill.objects.filter(tenancy=self.tenancy).count(), 1)

    def test_payment_recording_and_status_transitions(self):
        """BR-030, BR-033, BR-035: Partial & Full payment updates bill status."""
        period_start = date.today() + timedelta(days=30)
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=period_start,
            period_end=period_start + timedelta(days=30),
            due_date=period_start + timedelta(days=14),
        )
        BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )
        # 1. Record Partial Payment
        Payment.objects.create(
            bill=bill,
            recorded_by=self.owner,
            amount_paid=Decimal("1500.00"),
            payment_date=date(2026, 5, 5),
            method=Payment.Method.GCASH,
            remarks="First partial payment",
        )
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.PARTIAL)
        self.assertEqual(bill.balance_remaining, Decimal("1500.00"))

        # 2. Cannot exceed bill total amount (BR-033)
        with self.assertRaises(ValidationError):
            p_excess = Payment(
                bill=bill,
                recorded_by=self.owner,
                amount_paid=Decimal("2000.00"),
                payment_date=date(2026, 5, 10),
                method=Payment.Method.CASH,
            )
            p_excess.save()
        self.assertEqual(bill.payments.count(), 1)

        # 3. Complete payment
        Payment.objects.create(
            bill=bill,
            recorded_by=self.owner,
            amount_paid=Decimal("1500.00"),
            payment_date=date(2026, 5, 10),
            method=Payment.Method.CASH,
        )
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.PAID)
        self.assertEqual(bill.balance_remaining, Decimal("0.00"))
        # Cannot edit fully paid bill (BR-028)
        self.assertFalse(bill.can_edit)

    def test_payment_is_bound_to_bill_and_its_owner(self):
        bill, _ = self.create_bill_with_item()
        payment = Payment.objects.create(
            bill=bill,
            recorded_by=self.owner,
            amount_paid=Decimal("500.00"),
            payment_date=date.today(),
            method=Payment.Method.CASH,
        )

        with self.assertRaises(ValidationError):
            Payment(
                bill=bill,
                recorded_by=self.owner2,
                amount_paid=Decimal("500.00"),
                payment_date=date.today(),
                method=Payment.Method.CASH,
            ).save()

        next_period = bill.period_end + timedelta(days=1)
        other_bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=next_period,
            period_end=next_period + timedelta(days=30),
            due_date=next_period + timedelta(days=4),
        )
        BillItem.objects.create(
            bill=other_bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )
        payment.bill = other_bill
        with self.assertRaises(ValidationError):
            payment.save()

        payment.refresh_from_db()
        self.assertEqual(payment.bill_id, bill.pk)
        self.assertEqual(bill.payments.count(), 1)
        self.assertEqual(other_bill.payments.count(), 0)

    def test_void_bill_retains_record(self):
        """BR-029: Bills are marked Void rather than deleted."""
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date(2026, 6, 1),
            period_end=date(2026, 6, 30),
            due_date=date(2026, 6, 5),
        )
        BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )
        Payment.objects.create(
            bill=bill,
            recorded_by=self.owner,
            amount_paid=Decimal("500.00"),
            payment_date=date(2026, 6, 4),
            method=Payment.Method.CASH,
        )
        bill.void_bill()
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.VOID)
        self.assertEqual(bill.total_payments, Decimal("500.00"))
        self.assertEqual(bill.balance_remaining, Decimal("0.00"))
        self.assertFalse(bill.can_edit)
        self.client.force_login(self.owner_user)
        response = self.client.get(reverse("bill_detail", kwargs={"pk": bill.pk}))
        self.assertContains(response, "Payment Status")
        self.assertContains(response, "Amount Due")
        self.assertContains(response, "₱0.00")
        self.assertNotContains(response, "Record a Payment")

        self.client.force_login(self.student_user)
        response = self.client.get(
            reverse("student_bill_detail", kwargs={"pk": bill.pk})
        )
        self.assertContains(response, "Payment Status")
        self.assertContains(response, "Amount Due")
        self.assertContains(response, "₱0.00")
        response = self.client.get(reverse("student_bill_list"))
        statement_row = next(
            listed_bill
            for listed_bill in response.context["bills"]
            if listed_bill.pk == bill.pk
        )
        self.assertEqual(statement_row.history_balance, Decimal("0.00"))
        # Cannot record payment on Void bill
        with self.assertRaises(ValidationError):
            p = Payment(
                bill=bill,
                recorded_by=self.owner,
                amount_paid=Decimal("1000.00"),
                payment_date=date(2026, 6, 6),
                method=Payment.Method.CASH,
            )
            p.clean()

    def test_payment_reminders_and_notifications(self):
        """BR-039, BR-040, BR-041, BR-042: Upcoming and overdue notifications."""
        past_due = timezone.localdate() - timedelta(days=2)
        overdue_bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=past_due - timedelta(days=30),
            period_end=past_due,
            due_date=past_due,
        )
        BillItem.objects.create(
            bill=overdue_bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )
        overdue_bill.update_status(save=True)
        self.assertEqual(overdue_bill.status, Bill.Status.OVERDUE)

        # Trigger reminders
        check_and_create_bill_reminders(overdue_bill)
        notif = Notification.objects.filter(
            bill=overdue_bill, student=self.student, type=Notification.Type.OVERDUE
        ).first()
        self.assertIsNotNone(notif)
        self.assertFalse(notif.is_read)
        check_and_create_bill_reminders(overdue_bill)
        self.assertEqual(
            Notification.objects.filter(bill=overdue_bill).count(),
            1,
        )

        # Student marks as read (BR-042)
        self.client.force_login(self.student_user)
        response = self.client.post(
            reverse("notification_read", kwargs={"pk": notif.pk}),
            follow=True,
        )
        self.assertContains(response, "Reminder marked as read.")
        self.assertContains(response, "In-app")
        notif.refresh_from_db()
        self.assertTrue(notif.is_read)

    def test_upcoming_reminder_is_idempotent_and_refreshes_unread_balance(self):
        today = timezone.localdate()
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=today,
            period_end=today + timedelta(days=30),
            due_date=today + timedelta(days=3),
        )
        BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )

        check_and_create_bill_reminders(bill)
        reminder = Notification.objects.get(
            bill=bill,
            type=Notification.Type.UPCOMING,
        )
        self.assertEqual(reminder.student, self.student)
        self.assertIn("₱3000.00", reminder.message)

        Payment.objects.create(
            bill=bill,
            recorded_by=self.owner,
            amount_paid=Decimal("500.00"),
            payment_date=today,
            method=Payment.Method.CASH,
        )
        check_and_create_bill_reminders(bill)
        reminder.refresh_from_db()
        self.assertIn("₱2500.00", reminder.message)
        self.assertEqual(Notification.objects.filter(bill=bill).count(), 1)

    def test_paid_and_void_bills_do_not_create_payment_reminders(self):
        today = timezone.localdate()
        paid_bill, _ = self.create_bill_with_item(
            period_start=today + timedelta(days=30)
        )
        Payment.objects.create(
            bill=paid_bill,
            recorded_by=self.owner,
            amount_paid=Decimal("3000.00"),
            payment_date=today,
            method=Payment.Method.CASH,
        )
        check_and_create_bill_reminders(paid_bill)

        void_bill, _ = self.create_bill_with_item(
            period_start=today + timedelta(days=60)
        )
        void_bill.void_bill()
        check_and_create_bill_reminders(void_bill)

        self.assertFalse(Notification.objects.filter(bill=paid_bill).exists())
        self.assertFalse(Notification.objects.filter(bill=void_bill).exists())

    def test_reminder_recipient_must_match_bill_and_other_students_cannot_read_it(self):
        bill, _ = self.create_bill_with_item()
        other_user = CustomUser.objects.create_user(
            username="otherreminderstudent",
            email="otherreminderstudent@example.com",
            password="StudentPass123!",
            role=CustomUser.Role.STUDENT,
        )
        other_student = Student.objects.get(user=other_user)

        with self.assertRaises(ValidationError):
            Notification.objects.create(
                student=other_student,
                bill=bill,
                type=Notification.Type.OVERDUE,
                message="Wrong-recipient reminder.",
            )

        other_room = Room.objects.create(
            house=self.house,
            room_number="103",
            capacity=1,
            monthly_rate=Decimal("3000.00"),
        )
        other_tenancy = Tenancy.objects.create(
            student=other_student,
            room=other_room,
            start_date=date.today(),
            monthly_rent=Decimal("3000.00"),
        )
        other_bill = Bill.objects.create(
            tenancy=other_tenancy,
            created_by=self.owner,
            period_start=date.today() + timedelta(days=60),
            period_end=date.today() + timedelta(days=90),
            due_date=date.today() + timedelta(days=64),
            total_amount=Decimal("3000.00"),
        )
        reminder = Notification.objects.create(
            student=other_student,
            bill=other_bill,
            type=Notification.Type.UPCOMING,
            message="Private reminder.",
        )

        self.client.force_login(self.student_user)
        response = self.client.post(
            reverse("notification_read", kwargs={"pk": reminder.pk})
        )
        self.assertEqual(response.status_code, 404)
        reminder.refresh_from_db()
        self.assertFalse(reminder.is_read)

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_reminder_command_creates_in_app_reminders_only(self):
        mail.get_connection()
        mail.outbox.clear()
        today = timezone.localdate()
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=today,
            period_end=today + timedelta(days=30),
            due_date=today + timedelta(days=3),
        )
        BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )

        call_command("process_payment_reminders")

        reminder = Notification.objects.get(
            bill=bill,
            type=Notification.Type.UPCOMING,
        )
        self.assertIsNone(reminder.sent_at)
        self.assertEqual(mail.outbox, [])

    def test_full_owner_and_student_billing_web_flow(self):
        """Full end-to-end CRUD flow through the UI."""
        self.client.force_login(self.owner_user)

        # 1. Issue Bill via UI
        response = self.client.post(
            reverse("bill_add"),
            {
                "tenancy": self.tenancy.pk,
                "period_start": "2026-07-01",
                "period_end": "2026-07-31",
                "due_date": "2026-07-05",
                "charge_type": BillItem.ChargeType.RENT,
                "charge_description": "July Monthly Rent",
                "charge_amount": "3000.00",
            },
            follow=True,
        )
        self.assertContains(response, "Bill issued successfully.")
        bill = Bill.objects.get(
            tenancy=self.tenancy,
            period_start=date(2026, 7, 1),
            period_end=date(2026, 7, 31),
        )
        self.assertEqual(bill.total_amount, Decimal("3000.00"))

        # 2. Add extra item via UI (Electricity)
        response = self.client.post(
            reverse("bill_item_add", kwargs={"pk": bill.pk}),
            {
                "charge_type": BillItem.ChargeType.ELECTRIC,
                "description": "July Utilities",
                "amount": "500.00",
            },
            follow=True,
        )
        self.assertContains(response, "Added charge")
        bill.refresh_from_db()
        self.assertEqual(bill.total_amount, Decimal("3500.00"))

        # 3. Record Payment via UI
        response = self.client.post(
            reverse("payment_add", kwargs={"pk": bill.pk}),
            {
                "amount_paid": "3500.00",
                "payment_date": "2026-07-04",
                "method": Payment.Method.GCASH,
                "remarks": "Fully paid via GCash",
            },
            follow=True,
        )
        self.assertContains(response, "Payment of ₱3500.00 recorded")
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.PAID)
        payment = Payment.objects.get(bill=bill)
        self.assertEqual(payment.amount_paid, Decimal("3500.00"))
        self.assertEqual(payment.recorded_by, self.owner)

        # Owner details expose the SDD-required statement fields.
        self.client.force_login(self.owner_user)
        response = self.client.get(reverse("bill_detail", kwargs={"pk": bill.pk}))
        self.assertContains(response, "Billing Period")
        self.assertContains(response, "July 1, 2026 to July 31, 2026")
        self.assertContains(response, "Due Date")
        self.assertContains(response, "July 5, 2026")
        self.assertContains(response, "Payment Status")
        self.assertContains(response, "Amount Due")
        self.assertContains(response, "₱0.00")

        # 4. Student views statement via UI (BR-007, BR-037)
        self.client.force_login(self.student_user)
        response = self.client.get(reverse("student_bill_detail", kwargs={"pk": bill.pk}))
        self.assertContains(response, "July Monthly Rent")
        self.assertContains(response, "July Utilities")
        self.assertContains(response, "Fully paid via GCash")
        self.assertContains(response, "Paid")
        self.assertContains(response, "Billing Period")
        self.assertContains(response, "July 1, 2026 to July 31, 2026")
        self.assertContains(response, "Due Date")
        self.assertContains(response, "July 5, 2026")
        self.assertContains(response, "Payment Status")
        self.assertContains(response, "Amount Due")
        self.assertContains(response, "₱0.00")

    def test_student_history_includes_ended_tenancies_and_their_payments(self):
        historical_bill, _ = self.create_bill_with_item(
            period_start=date(2026, 4, 1)
        )
        Payment.objects.create(
            bill=historical_bill,
            recorded_by=self.owner,
            amount_paid=Decimal("1000.00"),
            payment_date=date(2026, 4, 5),
            method=Payment.Method.CASH,
            remarks="Historical partial payment",
        )
        settled_bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date(2026, 3, 1),
            period_end=date(2026, 3, 31),
            due_date=date(2026, 3, 5),
        )
        BillItem.objects.create(
            bill=settled_bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("500.00"),
        )
        Payment.objects.create(
            bill=settled_bill,
            recorded_by=self.owner,
            amount_paid=Decimal("500.00"),
            payment_date=date(2026, 3, 5),
            method=Payment.Method.BANK,
            remarks="Historical paid receipt",
        )
        self.tenancy.end_tenancy(end_date=date.today())

        current_tenancy = Tenancy.objects.create(
            student=self.student,
            room=self.room,
            start_date=date.today(),
            monthly_rent=Decimal("3000.00"),
        )
        current_bill = Bill.objects.create(
            tenancy=current_tenancy,
            created_by=self.owner,
            period_start=date(2026, 12, 1),
            period_end=date(2026, 12, 31),
            due_date=date(2026, 12, 5),
            total_amount=Decimal("2000.00"),
        )

        other_student_user = CustomUser.objects.create_user(
            username="differentstudent",
            email="differentstudent@example.com",
            password="StudentPass123!",
            role=CustomUser.Role.STUDENT,
        )
        other_student = Student.objects.get(user=other_student_user)
        other_room = Room.objects.create(
            house=self.house,
            room_number="102",
            capacity=1,
            monthly_rate=Decimal("3000.00"),
        )
        other_tenancy = Tenancy.objects.create(
            student=other_student,
            room=other_room,
            start_date=date.today(),
            monthly_rent=Decimal("3000.00"),
        )
        other_bill = Bill.objects.create(
            tenancy=other_tenancy,
            created_by=self.owner,
            period_start=date(2026, 12, 1),
            period_end=date(2026, 12, 31),
            due_date=date(2026, 12, 5),
            total_amount=Decimal("9000.00"),
        )

        self.client.force_login(self.student_user)
        response = self.client.get(reverse("student_bill_list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["paginator"].count, 3)
        self.assertEqual(response.context["active_bills_count"], 2)
        self.assertEqual(response.context["settled_bills_count"], 1)
        self.assertEqual(response.context["total_due"], Decimal("4000.00"))
        self.assertContains(response, f"#{historical_bill.pk}")
        self.assertContains(response, f"#{settled_bill.pk}")
        self.assertContains(response, f"#{current_bill.pk}")
        self.assertContains(response, "₱1000.00")
        self.assertContains(response, "₱500.00")
        self.assertNotContains(response, f"#{other_bill.pk}")

        response = self.client.get(
            reverse("student_bill_detail", kwargs={"pk": historical_bill.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Historical partial payment")
        self.assertContains(response, "₱1000.00")
        self.assertContains(
            response,
            reverse("student_bill_statement", kwargs={"pk": historical_bill.pk}),
        )

        statement_response = self.client.get(
            reverse("student_bill_statement", kwargs={"pk": historical_bill.pk})
        )
        self.assertEqual(statement_response.status_code, 200)
        self.assertEqual(statement_response["Content-Type"], "application/pdf")
        self.assertIn(
            f'attachment; filename="puyo-bill-statement-{historical_bill.pk}.pdf"',
            statement_response["Content-Disposition"],
        )
        self.assertTrue(statement_response.content.startswith(b"%PDF-"))
        self.assertGreater(len(statement_response.content), 1000)
        self.assertEqual(
            statement_response["Cache-Control"],
            "private, no-store",
        )

        response = self.client.get(
            reverse("student_bill_detail", kwargs={"pk": settled_bill.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Historical paid receipt")
        self.assertContains(response, "Paid")

        response = self.client.get(
            reverse("student_bill_detail", kwargs={"pk": other_bill.pk})
        )
        self.assertEqual(response.status_code, 404)
        response = self.client.get(
            reverse("student_bill_statement", kwargs={"pk": other_bill.pk})
        )
        self.assertEqual(response.status_code, 404)

    def test_student_billing_history_is_paginated_without_losing_records(self):
        bills = []
        first_period = date.today() + timedelta(days=30)
        for index in range(26):
            period_start = first_period + timedelta(days=index * 35)
            bills.append(
                Bill.objects.create(
                    tenancy=self.tenancy,
                    created_by=self.owner,
                    period_start=period_start,
                    period_end=period_start + timedelta(days=30),
                    due_date=period_start + timedelta(days=4),
                    total_amount=Decimal("100.00"),
                )
            )

        self.client.force_login(self.student_user)
        first_page = self.client.get(reverse("student_bill_list"))

        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(first_page.context["paginator"].count, 26)
        self.assertEqual(len(first_page.context["bills"]), 25)
        self.assertTrue(first_page.context["is_paginated"])

        second_page = self.client.get(
            reverse("student_bill_list"), {"page": 2}
        )
        self.assertEqual(second_page.status_code, 200)
        self.assertEqual(len(second_page.context["bills"]), 1)
        displayed_ids = {
            bill.pk
            for response in (first_page, second_page)
            for bill in response.context["bills"]
        }
        self.assertEqual(displayed_ids, {bill.pk for bill in bills})
        self.assertEqual(second_page.context["total_bill_count"], 26)

    def test_student_and_cross_owner_isolation(self):
        """Security: Students cannot access owner billing views; Owner A cannot access Owner B's bills."""
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date(2026, 8, 1),
            period_end=date(2026, 8, 31),
            due_date=date(2026, 8, 5),
        )
        BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )

        # Student blocked from owner billing
        self.client.force_login(self.student_user)
        response = self.client.get(reverse("bill_list"))
        self.assertEqual(response.status_code, 403)
        response = self.client.get(reverse("bill_add"))
        self.assertEqual(response.status_code, 403)

        # Other owner blocked from viewing/managing Owner 1's bill
        self.client.force_login(self.owner_user2)
        response = self.client.get(reverse("bill_detail", kwargs={"pk": bill.pk}))
        self.assertEqual(response.status_code, 404)

    def test_student_billing_pages_require_student_role(self):
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date(2026, 9, 1),
            period_end=date(2026, 9, 30),
            due_date=date(2026, 9, 5),
        )
        BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )
        self.client.force_login(self.owner_user)

        for url in (
            reverse("student_bill_list"),
            reverse("student_bill_detail", kwargs={"pk": bill.pk}),
            reverse("student_bill_statement", kwargs={"pk": bill.pk}),
            reverse("notification_list"),
        ):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 403)

        self.client.force_login(self.student_user)
        response = self.client.get(
            reverse("student_bill_detail", kwargs={"pk": bill.pk})
        )
        self.assertEqual(response.status_code, 200)

    def test_bill_creation_rolls_back_if_initial_charge_fails(self):
        self.client.force_login(self.owner_user)
        with patch.object(
            BillItem,
            "save",
            side_effect=ValidationError("Unable to save initial charge."),
        ):
            with self.assertRaises(ValidationError):
                self.client.post(
                    reverse("bill_add"),
                    {
                        "tenancy": self.tenancy.pk,
                        "period_start": "2026-11-01",
                        "period_end": "2026-11-30",
                        "due_date": "2026-11-05",
                        "charge_type": BillItem.ChargeType.RENT,
                        "charge_description": "November Rent",
                        "charge_amount": "3000.00",
                    },
                )

        self.assertFalse(
            Bill.objects.filter(
                tenancy=self.tenancy,
                period_start=date(2026, 11, 1),
                period_end=date(2026, 11, 30),
            ).exists()
        )

    def test_billing_history_is_preserved_when_tenancy_room_or_house_delete_is_attempted(
        self,
    ):
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date(2026, 10, 1),
            period_end=date(2026, 10, 31),
            due_date=date(2026, 10, 5),
        )
        item = BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.RENT,
            description="October Rent",
            amount=Decimal("3000.00"),
        )
        payment = Payment.objects.create(
            bill=bill,
            recorded_by=self.owner,
            amount_paid=Decimal("500.00"),
            payment_date=date(2026, 10, 5),
            method=Payment.Method.CASH,
        )
        notification = Notification.objects.create(
            student=self.student,
            bill=bill,
            type=Notification.Type.OVERDUE,
            message="Payment is overdue.",
        )

        for record in (self.tenancy, self.room, self.house):
            with self.assertRaises(ProtectedError):
                record.delete()
        with self.assertRaises(ValidationError):
            bill.delete()

        self.client.force_login(self.owner_user)
        response = self.client.post(
            reverse("tenancy_delete", kwargs={"pk": self.tenancy.pk}),
            follow=True,
        )
        self.assertContains(response, "Cannot delete a tenancy with billing history")
        response = self.client.post(
            reverse("room_delete", kwargs={"pk": self.room.pk}),
            follow=True,
        )
        self.assertContains(response, "Cannot delete a room with tenancy records")
        response = self.client.post(
            reverse("boarding_house_delete", kwargs={"pk": self.house.pk}),
            follow=True,
        )
        self.assertContains(response, "Cannot delete a boarding house while it has rooms")

        self.assertTrue(Tenancy.objects.filter(pk=self.tenancy.pk).exists())
        self.assertTrue(Room.objects.filter(pk=self.room.pk).exists())
        self.assertTrue(BoardingHouse.objects.filter(pk=self.house.pk).exists())
        self.assertTrue(Bill.objects.filter(pk=bill.pk).exists())
        self.assertTrue(BillItem.objects.filter(pk=item.pk).exists())
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())
        self.assertTrue(Notification.objects.filter(pk=notification.pk).exists())

    def test_bill_update_authorization_precedes_bill_lookup(self):
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date(2026, 9, 1),
            period_end=date(2026, 9, 30),
            due_date=date(2026, 9, 5),
        )
        url = reverse("bill_edit", kwargs={"pk": bill.pk})

        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

        self.client.force_login(self.student_user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Owner.objects.filter(user=self.student_user).exists())

        self.client.force_login(self.owner_user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        self.client.force_login(self.owner_user2)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    def test_bill_create_rejects_invalid_period_and_zero_initial_charge(self):
        self.client.force_login(self.owner_user)
        today = date.today()
        start = today + timedelta(days=30)

        invalid_period_response = self.client.post(
            reverse("bill_add"),
            {
                "tenancy": self.tenancy.pk,
                "period_start": start.isoformat(),
                "period_end": (start - timedelta(days=1)).isoformat(),
                "due_date": (start + timedelta(days=4)).isoformat(),
                "charge_type": BillItem.ChargeType.RENT,
                "charge_description": "Invalid period",
                "charge_amount": "3000.00",
            },
        )
        self.assertIn("period_end", invalid_period_response.context["form"].errors)

        invalid_charge_response = self.client.post(
            reverse("bill_add"),
            {
                "tenancy": self.tenancy.pk,
                "period_start": start.isoformat(),
                "period_end": (start + timedelta(days=30)).isoformat(),
                "due_date": (start + timedelta(days=4)).isoformat(),
                "charge_type": BillItem.ChargeType.RENT,
                "charge_description": "Invalid charge",
                "charge_amount": "0.00",
            },
        )
        self.assertIn(
            "charge_amount", invalid_charge_response.context["form"].errors
        )
        self.assertFalse(Bill.objects.filter(tenancy=self.tenancy).exists())

    def test_bill_create_rejects_another_owners_tenancy_id(self):
        other_house = BoardingHouse.objects.create(
            owner=self.owner2,
            name="Other Owner House",
            address="200 Other Road",
        )
        other_room = Room.objects.create(
            house=other_house,
            room_number="201",
            capacity=1,
            monthly_rate=Decimal("2500.00"),
        )
        other_student_user = CustomUser.objects.create_user(
            username="otherbillstudent",
            email="otherbillstudent@example.com",
            password="StudentPass123!",
            role=CustomUser.Role.STUDENT,
        )
        other_student = Student.objects.get(user=other_student_user)
        other_tenancy = Tenancy.objects.create(
            student=other_student,
            room=other_room,
            start_date=date.today(),
            monthly_rent=Decimal("2500.00"),
        )

        self.client.force_login(self.owner_user)
        start = date.today() + timedelta(days=30)
        response = self.client.post(
            reverse("bill_add"),
            {
                "tenancy": other_tenancy.pk,
                "period_start": start.isoformat(),
                "period_end": (start + timedelta(days=30)).isoformat(),
                "due_date": (start + timedelta(days=4)).isoformat(),
                "charge_type": BillItem.ChargeType.RENT,
                "charge_description": "Forged tenancy",
                "charge_amount": "2500.00",
            },
        )

        self.assertIn("tenancy", response.context["form"].errors)
        self.assertFalse(Bill.objects.filter(tenancy=other_tenancy).exists())

    def test_repeated_bill_submission_creates_only_one_bill(self):
        self.client.force_login(self.owner_user)
        start = date.today() + timedelta(days=30)
        payload = {
            "tenancy": self.tenancy.pk,
            "period_start": start.isoformat(),
            "period_end": (start + timedelta(days=30)).isoformat(),
            "due_date": (start + timedelta(days=4)).isoformat(),
            "charge_type": BillItem.ChargeType.RENT,
            "charge_description": "Repeated submission",
            "charge_amount": "3000.00",
        }

        first_response = self.client.post(reverse("bill_add"), payload)
        second_response = self.client.post(reverse("bill_add"), payload)

        self.assertEqual(first_response.status_code, 302)
        self.assertIn("tenancy", second_response.context["form"].errors)
        self.assertEqual(
            Bill.objects.filter(
                tenancy=self.tenancy,
                period_start=start,
                period_end=start + timedelta(days=30),
            ).count(),
            1,
        )

    def test_database_rejects_duplicate_active_billing_period(self):
        start = date.today() + timedelta(days=30)
        Bill.objects.bulk_create(
            [
                Bill(
                    tenancy=self.tenancy,
                    created_by=self.owner,
                    period_start=start,
                    period_end=start + timedelta(days=30),
                    due_date=start + timedelta(days=4),
                )
            ]
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Bill.objects.bulk_create(
                    [
                        Bill(
                            tenancy=self.tenancy,
                            created_by=self.owner,
                            period_start=start,
                            period_end=start + timedelta(days=30),
                            due_date=start + timedelta(days=4),
                        )
                    ]
                )

    def test_bill_item_endpoint_rejects_nonpositive_charge(self):
        bill, _ = self.create_bill_with_item()
        self.client.force_login(self.owner_user)

        response = self.client.post(
            reverse("bill_item_add", kwargs={"pk": bill.pk}),
            {
                "charge_type": BillItem.ChargeType.ELECTRIC,
                "description": "Invalid electricity charge",
                "amount": "0.00",
            },
            follow=True,
        )

        bill.refresh_from_db()
        self.assertEqual(bill.items.count(), 1)
        self.assertEqual(bill.total_amount, Decimal("3000.00"))
        self.assertContains(response, "Ensure this value is greater than or equal to 0.01")

    def test_payment_endpoint_rejects_overpayment(self):
        bill, _ = self.create_bill_with_item()
        self.client.force_login(self.owner_user)

        response = self.client.post(
            reverse("payment_add", kwargs={"pk": bill.pk}),
            {
                "amount_paid": "3000.01",
                "payment_date": date.today().isoformat(),
                "method": Payment.Method.CASH,
                "remarks": "Overpayment attempt",
            },
            follow=True,
        )

        self.assertEqual(bill.payments.count(), 0)
        self.assertContains(response, "exceeds remaining balance")

    def test_void_bill_rejects_charge_and_payment_posts(self):
        bill, _ = self.create_bill_with_item()
        bill.void_bill()
        self.client.force_login(self.owner_user)

        item_response = self.client.post(
            reverse("bill_item_add", kwargs={"pk": bill.pk}),
            {
                "charge_type": BillItem.ChargeType.ELECTRIC,
                "description": "After-void charge",
                "amount": "50.00",
            },
            follow=True,
        )
        payment_response = self.client.post(
            reverse("payment_add", kwargs={"pk": bill.pk}),
            {
                "amount_paid": "50.00",
                "payment_date": date.today().isoformat(),
                "method": Payment.Method.CASH,
                "remarks": "After-void payment",
            },
            follow=True,
        )

        self.assertEqual(bill.items.count(), 1)
        self.assertEqual(bill.payments.count(), 0)
        self.assertContains(item_response, "Cannot add charges to a fully paid or void bill.")
        self.assertContains(payment_response, "Cannot record payments on a Void bill.")

    def test_students_cannot_post_to_owner_billing_mutations(self):
        bill, item = self.create_bill_with_item()
        payment = Payment.objects.create(
            bill=bill,
            recorded_by=self.owner,
            amount_paid=Decimal("500.00"),
            payment_date=date.today(),
            method=Payment.Method.CASH,
        )
        self.client.force_login(self.student_user)

        mutation_urls = (
            reverse("bill_item_add", kwargs={"pk": bill.pk}),
            reverse("bill_item_delete", kwargs={"pk": item.pk}),
            reverse("payment_add", kwargs={"pk": bill.pk}),
            reverse("payment_delete", kwargs={"pk": payment.pk}),
            reverse("bill_void", kwargs={"pk": bill.pk}),
        )
        for url in mutation_urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url).status_code, 403)

        self.assertEqual(bill.items.count(), 1)
        self.assertEqual(bill.payments.count(), 1)
        bill.refresh_from_db()
        self.assertNotEqual(bill.status, Bill.Status.VOID)

    def test_other_owner_cannot_delete_bill_items_or_payments(self):
        bill, item = self.create_bill_with_item()
        payment = Payment.objects.create(
            bill=bill,
            recorded_by=self.owner,
            amount_paid=Decimal("500.00"),
            payment_date=date.today(),
            method=Payment.Method.CASH,
        )
        self.client.force_login(self.owner_user2)

        item_response = self.client.post(
            reverse("bill_item_delete", kwargs={"pk": item.pk})
        )
        payment_response = self.client.post(
            reverse("payment_delete", kwargs={"pk": payment.pk})
        )

        self.assertEqual(item_response.status_code, 404)
        self.assertEqual(payment_response.status_code, 404)
        self.assertTrue(BillItem.objects.filter(pk=item.pk).exists())
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())

    def test_other_owner_cannot_record_payment_for_another_owners_bill(self):
        bill, _ = self.create_bill_with_item()
        self.client.force_login(self.owner_user2)

        response = self.client.post(
            reverse("payment_add", kwargs={"pk": bill.pk}),
            {
                "amount_paid": "500.00",
                "payment_date": date.today().isoformat(),
                "method": Payment.Method.CASH,
                "remarks": "Cross-owner payment attempt",
            },
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(Payment.objects.filter(bill=bill).exists())

    @override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver"])
    def test_custom_404_page_is_rendered(self):
        response = self.client.get("/this-page-does-not-exist/")

        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "Page not found", status_code=404)
        self.assertContains(response, "Return to PUYO", status_code=404)

    def test_custom_500_page_hides_exception_details(self):
        client = Client(raise_request_exception=False)
        client.force_login(self.owner_user)

        with override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver"]):
            with patch(
                "dashboard.views.BillListView.get_context_data",
                side_effect=RuntimeError("sensitive exception detail"),
            ):
                response = client.get(reverse("bill_list"))

        self.assertEqual(response.status_code, 500)
        self.assertContains(response, "Something went wrong", status_code=500)
        self.assertNotContains(
            response, "sensitive exception detail", status_code=500
        )

    def test_repeated_payment_post_with_same_idempotency_key_is_ignored(self):
        """ISS-05: Repeated partial payment submission with same key creates only one payment."""
        bill, _ = self.create_bill_with_item()
        self.client.force_login(self.owner_user)

        detail_response = self.client.get(
            reverse("bill_detail", kwargs={"pk": bill.pk})
        )
        idempotency_key = detail_response.context["payment_form"].initial[
            "idempotency_key"
        ]
        payload = {
            "amount_paid": "1000.00",
            "payment_date": date.today().isoformat(),
            "method": Payment.Method.CASH,
            "remarks": "First partial payment",
            "idempotency_key": idempotency_key,
        }

        first_response = self.client.post(
            reverse("payment_add", kwargs={"pk": bill.pk}),
            payload,
            follow=True,
        )
        second_response = self.client.post(
            reverse("payment_add", kwargs={"pk": bill.pk}),
            payload,
            follow=True,
        )

        self.assertContains(first_response, "Payment of ₱1000.00 recorded")
        self.assertContains(
            second_response, "This payment submission was already processed."
        )
        self.assertEqual(bill.payments.count(), 1)
        bill.refresh_from_db()
        self.assertEqual(bill.balance_remaining, Decimal("2000.00"))

    def test_bill_update_extending_due_date_refreshes_overdue_status(self):
        past_due = timezone.localdate() - timedelta(days=2)
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=past_due - timedelta(days=30),
            period_end=past_due,
            due_date=past_due,
        )
        BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.OVERDUE)

        future_due = timezone.localdate() + timedelta(days=10)
        self.client.force_login(self.owner_user)
        response = self.client.post(
            reverse("bill_edit", kwargs={"pk": bill.pk}),
            {
                "period_start": bill.period_start.isoformat(),
                "period_end": bill.period_end.isoformat(),
                "due_date": future_due.isoformat(),
            },
            follow=True,
        )
        self.assertContains(response, "Bill updated successfully.")
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.UNPAID)

    def test_end_tenancy_rejects_end_date_before_start_date(self):
        self.client.force_login(self.owner_user)
        response = self.client.post(
            reverse("tenancy_end", kwargs={"pk": self.tenancy.pk}),
            {"end_date": (self.tenancy.start_date - timedelta(days=1)).isoformat()},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "The end date of a tenancy cannot be earlier than its start date",
        )
        self.tenancy.refresh_from_db()
        self.assertEqual(self.tenancy.status, Tenancy.Status.ACTIVE)

    def test_student_navbar_shows_unread_notifications_on_subpages(self):
        today = timezone.localdate()
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=today,
            period_end=today + timedelta(days=30),
            due_date=today + timedelta(days=2),
        )
        BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.RENT,
            amount=Decimal("3000.00"),
        )
        check_and_create_bill_reminders(bill)

        self.client.force_login(self.student_user)
        response = self.client.get(reverse("student_bill_list"))
        self.assertContains(response, 'class="badge-unread">1</span>')

    def test_bill_creation_requires_the_tenancy_house_owner(self):
        with self.assertRaises(ValidationError):
            Bill.objects.create(
                tenancy=self.tenancy,
                created_by=self.owner2,
                period_start=date.today() + timedelta(days=30),
                period_end=date.today() + timedelta(days=60),
                due_date=date.today() + timedelta(days=35),
            )
        self.assertFalse(Bill.objects.exists())

    def test_bills_cannot_be_deleted_through_instance_or_queryset(self):
        bill = Bill.objects.create(
            tenancy=self.tenancy,
            created_by=self.owner,
            period_start=date.today() + timedelta(days=30),
            period_end=date.today() + timedelta(days=60),
            due_date=date.today() + timedelta(days=35),
        )

        with self.assertRaises(ValidationError):
            bill.delete()
        with self.assertRaises(ValidationError):
            Bill.objects.filter(pk=bill.pk).delete()

        self.assertTrue(Bill.objects.filter(pk=bill.pk).exists())

    def test_bill_item_queryset_delete_preserves_items_and_recalculates_total(self):
        bill, first_item = self.create_bill_with_item()
        second_item = BillItem.objects.create(
            bill=bill,
            charge_type=BillItem.ChargeType.WATER,
            amount=Decimal("250.00"),
        )

        with self.assertRaises(ValidationError):
            BillItem.objects.filter(bill=bill).delete()
        self.assertEqual(bill.items.count(), 2)
        bill.refresh_from_db()
        self.assertEqual(bill.total_amount, Decimal("3250.00"))

        deleted_count, _ = BillItem.objects.filter(pk=first_item.pk).delete()
        self.assertEqual(deleted_count, 1)
        bill.refresh_from_db()
        self.assertEqual(bill.total_amount, Decimal("250.00"))

        with self.assertRaises(ValidationError):
            BillItem.objects.filter(pk=second_item.pk).delete()
        bill.refresh_from_db()
        self.assertEqual(bill.items.count(), 1)
        self.assertEqual(bill.total_amount, Decimal("250.00"))

    def test_payment_queryset_delete_recalculates_bill_status(self):
        bill, _ = self.create_bill_with_item()
        first_payment = Payment.objects.create(
            bill=bill,
            recorded_by=self.owner,
            amount_paid=Decimal("1500.00"),
            payment_date=date.today(),
            method=Payment.Method.CASH,
        )
        Payment.objects.create(
            bill=bill,
            recorded_by=self.owner,
            amount_paid=Decimal("1500.00"),
            payment_date=date.today(),
            method=Payment.Method.CASH,
        )
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.PAID)

        deleted_count, _ = Payment.objects.filter(pk=first_payment.pk).delete()

        self.assertEqual(deleted_count, 1)
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.PARTIAL)
        self.assertEqual(bill.total_payments, Decimal("1500.00"))

    def test_paid_bill_cannot_be_edited_and_void_bill_cannot_be_reopened(self):
        bill, _ = self.create_bill_with_item()
        Payment.objects.create(
            bill=bill,
            recorded_by=self.owner,
            amount_paid=Decimal("3000.00"),
            payment_date=date.today(),
            method=Payment.Method.CASH,
        )
        bill.refresh_from_db()
        bill.period_end += timedelta(days=1)

        with self.assertRaises(ValidationError):
            bill.save()
        bill.refresh_from_db()
        self.assertEqual(
            bill.period_end,
            bill.period_start + timedelta(days=30),
        )

        bill.void_bill()
        bill.status = Bill.Status.UNPAID
        with self.assertRaises(ValidationError):
            bill.save()
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.VOID)

    def test_billing_admin_preserves_bill_and_item_invariants(self):
        administrator = CustomUser.objects.create_superuser(
            username="billingadmin",
            email="billingadmin@example.com",
            password="AdminPassword123!",
        )
        request = RequestFactory().get("/")
        request.user = administrator
        bill_admin = BillAdmin(Bill, admin.site)
        item_admin = BillItemAdmin(BillItem, admin.site)
        admin_bill, item = self.create_bill_with_item()

        self.assertFalse(bill_admin.has_delete_permission(request, admin_bill))
        self.assertNotIn(
            "delete_selected",
            bill_admin.get_actions(request),
        )

        self.assertFalse(item_admin.has_delete_permission(request, item))
        self.assertNotIn("delete_selected", item_admin.get_actions(request))

        inline = BillItemInline(Bill, admin.site)
        formset_class = inline.get_formset(request)
        prefix = formset_class.get_default_prefix()
        empty_formset = formset_class(
            data={
                f"{prefix}-TOTAL_FORMS": "1",
                f"{prefix}-INITIAL_FORMS": "0",
                f"{prefix}-MIN_NUM_FORMS": "1",
                f"{prefix}-MAX_NUM_FORMS": "1000",
            },
            instance=Bill.objects.create(
                tenancy=self.tenancy,
                created_by=self.owner,
                period_start=date.today() + timedelta(days=90),
                period_end=date.today() + timedelta(days=120),
                due_date=date.today() + timedelta(days=95),
            ),
        )
        self.assertFalse(empty_formset.is_valid())

        paid_bill, _ = self.create_bill_with_item(
            period_start=date.today() + timedelta(days=150)
        )
        Payment.objects.create(
            bill=paid_bill,
            recorded_by=self.owner,
            amount_paid=paid_bill.total_amount,
            payment_date=date.today(),
            method=Payment.Method.CASH,
        )
        paid_bill.refresh_from_db()
        readonly_fields = bill_admin.get_readonly_fields(request, paid_bill)
        self.assertTrue(
            {"total_amount", "status", "period_start", "period_end"}.issubset(
                readonly_fields
            )
        )
