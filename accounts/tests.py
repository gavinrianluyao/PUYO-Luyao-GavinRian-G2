from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from .models import CustomUser, Owner, Student


class ProfileRoleConsistencyTests(TestCase):
    def test_account_role_cannot_be_changed_after_registration(self):
        user = CustomUser.objects.create_user(
            username="student",
            email="student@example.com",
            password="PuyoStrongPass!2468",
        )
        student_profile = Student.objects.get(user=user)
        user.role = CustomUser.Role.OWNER

        with self.assertRaises(ValidationError) as error:
            user.save()

        self.assertIn("role", error.exception.message_dict)
        user.refresh_from_db()
        self.assertEqual(user.role, CustomUser.Role.STUDENT)
        self.assertTrue(Student.objects.filter(pk=student_profile.pk).exists())
        self.assertFalse(Owner.objects.filter(user=user).exists())

    def test_save_rejects_accounts_with_conflicting_profiles(self):
        user = CustomUser.objects.create_user(
            username="conflicted",
            email="conflicted@example.com",
            password="PuyoStrongPass!2468",
        )
        Owner.objects.create(user=user, full_name="Conflicted", contact_no="")
        user.first_name = "Updated"

        with self.assertRaises(ValidationError):
            user.save()

        user.refresh_from_db()
        self.assertEqual(user.first_name, "")
        self.assertTrue(Student.objects.filter(user=user).exists())
        self.assertTrue(Owner.objects.filter(user=user).exists())


class SignUpViewTests(TestCase):
    def test_registration_creates_hashed_student_and_shows_success_message(self):
        response = self.client.post(
            reverse("signup"),
            {
                "username": "newstudent",
                "email": "newstudent@example.com",
                "password1": "PuyoStrongPass!2468",
                "password2": "PuyoStrongPass!2468",
                "role": CustomUser.Role.OWNER,
            },
            follow=True,
        )

        self.assertContains(
            response, "Your account has been created. You can now log in."
        )
        user = CustomUser.objects.get(username="newstudent")
        self.assertEqual(user.role, CustomUser.Role.STUDENT)
        self.assertTrue(user.check_password("PuyoStrongPass!2468"))
        self.assertTrue(Student.objects.filter(user=user).exists())
        self.assertFalse(Owner.objects.filter(user=user).exists())

    def test_owner_registration_creates_owner_role_and_profile(self):
        response = self.client.post(
            reverse("owner_signup"),
            {
                "username": "newowner",
                "first_name": "Avery",
                "last_name": "Owner",
                "email": "newowner@example.com",
                "contact_number": "09171234567",
                "password1": "PuyoStrongPass!2468",
                "password2": "PuyoStrongPass!2468",
                "role": CustomUser.Role.STUDENT,
            },
            follow=True,
        )

        self.assertContains(
            response, "Your owner account has been created. You can now log in."
        )
        user = CustomUser.objects.get(username="newowner")
        self.assertEqual(user.role, CustomUser.Role.OWNER)
        self.assertTrue(user.check_password("PuyoStrongPass!2468"))
        self.assertFalse(Student.objects.filter(user=user).exists())
        owner = Owner.objects.get(user=user)
        self.assertEqual(owner.full_name, "Avery Owner")
        self.assertEqual(owner.contact_no, "09171234567")
 
    def test_profile_update_syncs_student_and_owner_profiles(self):
        student_user = CustomUser.objects.create_user(
            username="syncstudent",
            email="syncstudent@example.com",
            password="PuyoStrongPass!2468",
            role=CustomUser.Role.STUDENT,
        )
        self.client.force_login(student_user)
        response = self.client.post(
            reverse("profile_edit"),
            {
                "first_name": "Maya",
                "last_name": "Santos",
                "email": "syncstudent@example.com",
                "contact_number": "09181112222",
            },
            follow=True,
        )
        self.assertContains(response, "Your profile has been updated.")
        student_profile = Student.objects.get(user=student_user)
        self.assertEqual(student_profile.full_name, "Maya Santos")
        self.assertEqual(student_profile.contact_no, "09181112222")

        owner_user = CustomUser.objects.create_user(
            username="syncowner",
            email="syncowner@example.com",
            password="PuyoStrongPass!2468",
            role=CustomUser.Role.OWNER,
        )
        self.client.force_login(owner_user)
        self.client.post(
            reverse("profile_edit"),
            {
                "first_name": "Carlos",
                "last_name": "Reyes",
                "email": "syncowner@example.com",
                "contact_number": "09193334444",
            },
            follow=True,
        )
        owner_profile = Owner.objects.get(user=owner_user)
        self.assertEqual(owner_profile.full_name, "Carlos Reyes")
        self.assertEqual(owner_profile.contact_no, "09193334444")
