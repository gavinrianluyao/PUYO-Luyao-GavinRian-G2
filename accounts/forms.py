from django import forms
from django.core.exceptions import ValidationError
from django.contrib.auth.forms import UserCreationForm
from .models import CustomUser, Owner, Student


class CustomUserCreationForm(UserCreationForm):
    email = forms.EmailField(required=True)

    class Meta(UserCreationForm.Meta):
        model = CustomUser
        fields = ("username", "email")

    def clean_email(self):
        email = self.cleaned_data.get("email")
        if not email:
            raise ValidationError("An email address is required.")
        email = email.lower().strip()
        if CustomUser.objects.filter(email__iexact=email).exists():
            raise ValidationError("An account with this email already exists.")
        return email


class OwnerCreationForm(CustomUserCreationForm):
    first_name = forms.CharField(max_length=150, required=True)
    last_name = forms.CharField(max_length=150, required=True)
    contact_number = forms.CharField(max_length=20, required=True)

    class Meta(CustomUserCreationForm.Meta):
        fields = (
            "username",
            "first_name",
            "last_name",
            "email",
            "contact_number",
        )

    def clean(self):
        cleaned_data = super().clean()
        first_name = cleaned_data.get("first_name", "")
        last_name = cleaned_data.get("last_name", "")
        if len(f"{first_name} {last_name}".strip()) > 100:
            self.add_error(
                "last_name",
                "The combined owner name cannot exceed 100 characters.",
            )
        return cleaned_data

    def save(self, commit=True):
        user = super().save(commit=False)
        user.role = CustomUser.Role.OWNER
        if commit:
            user.save()
            self.save_m2m()
        return user


class UserProfileForm(forms.ModelForm):
    email = forms.EmailField(required=True)
    contact_number = forms.CharField(max_length=20, required=False)

    class Meta:
        model = CustomUser
        fields = ("first_name", "last_name", "email", "contact_number")

    def clean_email(self):
        email = self.cleaned_data.get("email")
        if not email:
            raise ValidationError("An email address is required.")
        email = email.lower().strip()
        if CustomUser.objects.filter(email__iexact=email).exclude(
            pk=self.instance.pk
        ).exists():
            raise ValidationError("An account with this email already exists.")
        return email

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            full_name = (user.get_full_name() or user.username)[:100]
            contact_no = (user.contact_number or "")[:20]
            if user.role == CustomUser.Role.OWNER:
                Owner.objects.update_or_create(
                    user=user,
                    defaults={
                        "full_name": full_name,
                        "contact_no": contact_no,
                    },
                )
            elif user.role == CustomUser.Role.STUDENT:
                Student.objects.update_or_create(
                    user=user,
                    defaults={
                        "full_name": full_name,
                        "contact_no": contact_no,
                    },
                )
        return user
