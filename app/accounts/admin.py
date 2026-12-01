from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    ordering = ["email"]
    list_display = ["email", "name", "is_staff", "is_active", "date_joined"]
    search_fields = ["email", "name"]
    list_filter = ["is_staff", "is_active", "groups"]
    fieldsets = [
        (None, {"fields": ["email", "name", "password"]}),
        ("権限", {"fields": ["is_active", "is_staff", "is_superuser", "groups"]}),
        ("日時", {"fields": ["last_login", "date_joined"]}),
    ]
    add_fieldsets = [(None, {"classes": ["wide"], "fields": ["email", "name", "password1", "password2", "is_staff"]})]
    readonly_fields = ["last_login", "date_joined"]


from .models import SocialIdentity  # noqa: E402


@admin.register(SocialIdentity)
class SocialIdentityAdmin(admin.ModelAdmin):
    list_display = ["user", "provider", "email", "created_at", "last_login_at"]
    search_fields = ["user__email", "email"]
    readonly_fields = ["user", "provider", "issuer", "subject", "email", "created_at", "last_login_at"]
