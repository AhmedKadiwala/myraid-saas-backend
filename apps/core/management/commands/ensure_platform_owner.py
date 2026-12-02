"""Idempotently ensure the designated Platform Owner account exists with owner privileges."""

from __future__ import annotations

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.core.models import User


class Command(BaseCommand):
    help = "Create or promote the designated Platform Owner user account."

    def add_arguments(self, parser):
        parser.add_argument(
            "--email",
            default=getattr(settings, "DEV_ADMIN_EMAIL", "kadiwalaahmed7864@gmail.com"),
            help="Email address of the Platform Owner.",
        )
        parser.add_argument(
            "--password",
            default="",
            help="Optional password to set for email/password sign-in.",
        )
        parser.add_argument(
            "--name",
            default="Ahmed Kadiwala",
            help="Full name for the Platform Owner.",
        )

    def handle(self, *args, **options):
        email = User.objects.normalize_email(str(options["email"]).strip()).lower()
        first_name, _, last_name = str(options["name"]).strip().partition(" ")

        user, created = User.objects.get_or_create(
            email=email,
            defaults={
                "username": email,
                "first_name": first_name or "Platform",
                "last_name": last_name or "Owner",
                "department": User.Department.ADMIN,
                "is_active": True,
                "is_staff": True,
                "is_superuser": True,
                "platform_admin": True,
                "platform_role": User.PlatformRole.OWNER,
                "email_verified_at": timezone.now(),
            },
        )
        if not created:
            user.is_active = True
            user.is_staff = True
            user.is_superuser = True
            user.platform_admin = True
            user.platform_role = User.PlatformRole.OWNER
            if not user.email_verified_at:
                user.email_verified_at = timezone.now()
            if not user.first_name and first_name:
                user.first_name = first_name
                user.last_name = last_name

        password = str(options.get("password") or "")
        if password:
            user.set_password(password)
        elif created:
            user.set_unusable_password()

        user.save()
        action = "Created" if created else "Updated"
        self.stdout.write(self.style.SUCCESS(f"{action} Platform Owner '{user.email}' (id={user.id})."))
