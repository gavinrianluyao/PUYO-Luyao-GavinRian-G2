from django.urls import path
from .views import (
    OwnerSignUpView,
    ProfileUpdateView,
    ProfileView,
    SignUpView,
)

urlpatterns = [
    path('signup/', SignUpView.as_view(), name='signup'),
    path("owner-signup/", OwnerSignUpView.as_view(), name="owner_signup"),
    path("profile/", ProfileView.as_view(), name="profile"),
    path("profile/edit/", ProfileUpdateView.as_view(), name="profile_edit"),
]