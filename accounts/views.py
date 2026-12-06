from django.shortcuts import render
from django.urls import reverse_lazy
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.views.generic import CreateView, DetailView, UpdateView
from .forms import CustomUserCreationForm, OwnerCreationForm, UserProfileForm
from .models import CustomUser

# Create your views here.


class SignUpView(SuccessMessageMixin, CreateView):
    form_class = CustomUserCreationForm
    success_url = reverse_lazy('login')
    template_name = 'registration/signup.html'
    success_message = "Your account has been created. You can now log in."


class OwnerSignUpView(SuccessMessageMixin, CreateView):
    form_class = OwnerCreationForm
    success_url = reverse_lazy("login")
    template_name = "registration/owner_signup.html"
    success_message = "Your owner account has been created. You can now log in."


class ProfileView(LoginRequiredMixin, DetailView):
    model = CustomUser
    context_object_name = "profile"
    template_name = "accounts/profile.html"

    def get_object(self, queryset=None):
        return self.request.user


class ProfileUpdateView(
    LoginRequiredMixin, SuccessMessageMixin, UpdateView
):
    model = CustomUser
    form_class = UserProfileForm
    context_object_name = "profile"
    template_name = "accounts/profile_edit.html"
    success_url = reverse_lazy("profile")
    success_message = "Your profile has been updated."

    def get_object(self, queryset=None):
        return self.request.user