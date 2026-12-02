"""Email-verification-first owner signup, 14-day free trial activation, and password reset."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.text import slugify
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework_simplejwt.tokens import RefreshToken

from apps.erp.catalog import FEATURES
from apps.erp.models import Entitlement, ErpSettings
from apps.erp.onboarding import install_permission_catalog, owner_role
from .api import APIView
from .auth_views import set_auth_cookies
from .branding import get_brand_context
from .feature_flags import is_dev_verification_bypass_active_for
from .mail_service import normalize_email_preserve_plus, send_transactional_email
from .models import (
    AuditLog,
    Branch,
    EmailDeliveryLog,
    EmailVerificationChallenge,
    PasswordResetToken,
    SubscriptionPlan,
    Tenant,
    TenantMembership,
    TenantSettings,
    User,
)
from .services import audit


def _client_ip(request) -> str:
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "") or "0.0.0.0"


def _hash_code(code: str, salt: str) -> str:
    secret = settings.SECRET_KEY.encode("utf-8")
    msg = f"{salt}:{code}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _rate_limit_check(key: str, limit: int, window_seconds: int) -> bool:
    """Return True if under limit, False if rate limit exceeded."""
    current = cache.get(key)
    if current is None:
        cache.set(key, 1, timeout=window_seconds)
        return True
    if int(current) >= limit:
        return False
    try:
        cache.incr(key)
    except Exception:
        cache.set(key, int(current) + 1, timeout=window_seconds)
    return True


class VerificationRequestThrottle(AnonRateThrottle):
    rate = "20/hour"


class RequestEmailVerificationView(APIView):
    """
    POST /api/v1/auth/register/request-verification
    Collects company_name, full_name, email, phone (optional).
    Generates a cryptographically secure 6-digit single-use code, stores only its HMAC hash,
    and sends via central Gmail SMTP (unless allowlisted dev bypass is explicitly active).
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [VerificationRequestThrottle]

    def post(self, request):
        company_name = str(request.data.get("company_name", "")).strip()
        full_name = str(request.data.get("full_name", "")).strip()
        raw_email = str(request.data.get("email", "")).strip()
        phone = str(request.data.get("phone", "")).strip()

        errors = {}
        if not company_name or len(company_name) < 2:
            errors["company_name"] = "Company name is required (at least 2 characters)."
        elif len(company_name) > 200:
            errors["company_name"] = "Company name cannot exceed 200 characters."

        if not full_name or len(full_name) < 2:
            errors["full_name"] = "Your full name is required."
        elif len(full_name) > 150:
            errors["full_name"] = "Full name cannot exceed 150 characters."

        if not raw_email:
            errors["email"] = "Email address is required."
        else:
            try:
                validate_email(raw_email)
            except DjangoValidationError:
                errors["email"] = "Please enter a valid email address."

        if errors:
            return Response(
                {"errors": errors, "message": "Please correct the highlighted registration fields."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        email = normalize_email_preserve_plus(raw_email)
        ip_addr = _client_ip(request)

        # IP & per-email rate limits
        if not _rate_limit_check(f"signup_ip:{ip_addr}", limit=15, window_seconds=3600):
            return Response(
                {"message": "Too many verification requests from this network. Please wait and try again."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        if not _rate_limit_check(f"signup_email:{email}", limit=6, window_seconds=3600):
            return Response(
                {"message": "Too many verification requests for this email. Please wait before trying again."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        cooldown = int(getattr(settings, "EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", 60))
        recent = EmailVerificationChallenge.objects.filter(
            email=email, consumed_at__isnull=True
        ).order_by("-created_at").first()
        if recent and (timezone.now() - recent.last_sent_at).total_seconds() < cooldown:
            remaining = int(cooldown - (timezone.now() - recent.last_sent_at).total_seconds())
            return Response(
                {
                    "message": f"Please wait {max(1, remaining)} seconds before requesting another verification code.",
                    "retry_after_seconds": max(1, remaining),
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        # Prevent duplicate users cleanly without enumerating existing accounts on invalid attempts
        if User.objects.filter(email__iexact=email).exists():
            return Response(
                {
                    "message": "If this email is eligible for a new workspace, a verification code has been sent. "
                    "If you already have an account, please sign in instead.",
                    "already_registered_hint": True,
                },
                status=status.HTTP_200_OK,
            )

        expiry_minutes = int(getattr(settings, "EMAIL_VERIFICATION_EXPIRY_MINUTES", 10))
        max_attempts = int(getattr(settings, "EMAIL_VERIFICATION_MAX_ATTEMPTS", 5))
        code = f"{secrets.randbelow(1000000):06d}"
        salt = secrets.token_hex(16)
        code_hash = _hash_code(code, salt)
        challenge_token = secrets.token_urlsafe(32)

        bypass_active = is_dev_verification_bypass_active_for(email)
        challenge = EmailVerificationChallenge.objects.create(
            challenge_token=challenge_token,
            email=email,
            company_name=company_name,
            full_name=full_name,
            phone=phone[:20],
            code_salt=salt,
            code_hash=code_hash,
            expires_at=timezone.now() + timedelta(minutes=expiry_minutes),
            max_attempts=max_attempts,
            last_sent_at=timezone.now(),
            verified_at=timezone.now() if bypass_active else None,
            verification_token=secrets.token_urlsafe(32) if bypass_active else None,
            used_dev_bypass=bypass_active,
            ip_address=ip_addr,
        )

        if bypass_active:
            AuditLog.objects.create(
                tenant=None,
                actor=None,
                action="auth.dev_verification_bypass.used",
                resource_type="EmailVerificationChallenge",
                resource_id=str(challenge.pk),
                after={"email": email, "company_name": company_name},
                ip_address=ip_addr,
                metadata={"note": "Allowlisted developer email verification bypass applied."},
            )
            return Response(
                {
                    "message": "Developer email verification bypass applied for allowlisted test identity. Proceed to set your password.",
                    "challenge_token": challenge.challenge_token,
                    "verification_token": challenge.verification_token,
                    "bypass_applied": True,
                    "email": email,
                    "expires_in_minutes": expiry_minutes,
                },
                status=status.HTTP_200_OK,
            )

        brand = get_brand_context()
        sent, _, err = send_transactional_email(
            category=EmailDeliveryLog.Category.VERIFICATION_CODE,
            recipient_email=email,
            subject=f"Your {brand['brand_name']} verification code: {code}",
            template_prefix="verification_code",
            context={
                "full_name": full_name,
                "company_name": company_name,
                "code": code,
                "expiry_minutes": expiry_minutes,
            },
        )
        if not sent:
            return Response(
                {
                    "message": err or "We could not send the verification email right now. Please try again later.",
                    "email_sent": False,
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response(
            {
                "message": "A 6-digit verification code has been sent to your email address.",
                "challenge_token": challenge.challenge_token,
                "email": email,
                "bypass_applied": False,
                "expires_in_minutes": expiry_minutes,
                "resend_cooldown_seconds": cooldown,
            },
            status=status.HTTP_200_OK,
        )


class ResendVerificationCodeView(APIView):
    """POST /api/v1/auth/register/resend-verification"""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [VerificationRequestThrottle]

    def post(self, request):
        challenge_token = str(request.data.get("challenge_token", "")).strip()
        challenge = EmailVerificationChallenge.objects.filter(
            challenge_token=challenge_token,
            consumed_at__isnull=True,
        ).first()
        if not challenge:
            return Response(
                {"message": "Verification session not found or already completed."},
                status=status.HTTP_404_NOT_FOUND,
            )

        cooldown = int(getattr(settings, "EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", 60))
        elapsed = (timezone.now() - challenge.last_sent_at).total_seconds()
        if elapsed < cooldown:
            remaining = max(1, int(cooldown - elapsed))
            return Response(
                {
                    "message": f"Please wait {remaining} seconds before resending.",
                    "retry_after_seconds": remaining,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        if challenge.resend_count >= 5:
            return Response(
                {"message": "Maximum resend limit reached. Please start registration again."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        expiry_minutes = int(getattr(settings, "EMAIL_VERIFICATION_EXPIRY_MINUTES", 10))
        code = f"{secrets.randbelow(1000000):06d}"
        salt = secrets.token_hex(16)
        challenge.code_salt = salt
        challenge.code_hash = _hash_code(code, salt)
        challenge.attempts = 0
        challenge.resend_count += 1
        challenge.last_sent_at = timezone.now()
        challenge.expires_at = timezone.now() + timedelta(minutes=expiry_minutes)
        challenge.save(
            update_fields=[
                "code_salt",
                "code_hash",
                "attempts",
                "resend_count",
                "last_sent_at",
                "expires_at",
                "updated_at",
            ]
        )

        brand = get_brand_context()
        sent, _, err = send_transactional_email(
            category=EmailDeliveryLog.Category.VERIFICATION_CODE,
            recipient_email=challenge.email,
            subject=f"Your {brand['brand_name']} verification code: {code}",
            template_prefix="verification_code",
            context={
                "full_name": challenge.full_name,
                "company_name": challenge.company_name,
                "code": code,
                "expiry_minutes": expiry_minutes,
            },
        )
        if not sent:
            return Response(
                {"message": err or "Could not resend verification email.", "email_sent": False},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(
            {
                "message": "A new 6-digit verification code has been sent.",
                "expires_in_minutes": expiry_minutes,
                "resend_cooldown_seconds": cooldown,
            }
        )


class VerifyEmailCodeView(APIView):
    """
    POST /api/v1/auth/register/verify-code
    Validates 6-digit code against stored HMAC hash. Enforces expiry, single-use, and brute-force lockout.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        challenge_token = str(request.data.get("challenge_token", "")).strip()
        email = normalize_email_preserve_plus(request.data.get("email", ""))
        code = str(request.data.get("code", "")).strip()
        ip_addr = _client_ip(request)

        if not _rate_limit_check(f"verify_ip:{ip_addr}", limit=30, window_seconds=900):
            return Response(
                {"message": "Too many verification attempts. Please wait 15 minutes."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        challenge = EmailVerificationChallenge.objects.filter(
            challenge_token=challenge_token,
            email=email,
            consumed_at__isnull=True,
        ).first()
        if not challenge:
            return Response(
                {"message": "Invalid or expired verification session."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if challenge.verified_at and challenge.verification_token:
            return Response(
                {
                    "message": "Email already verified. Proceed to set your password.",
                    "verification_token": challenge.verification_token,
                }
            )

        if challenge.expires_at <= timezone.now():
            return Response(
                {"message": "Verification code has expired. Please request a new code."},
                status=status.HTTP_410_GONE,
            )

        if challenge.attempts >= challenge.max_attempts:
            return Response(
                {"message": "Maximum verification attempts exceeded. Please request a new verification code."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        expected = challenge.code_hash
        candidate = _hash_code(code, challenge.code_salt)
        if not code.isdigit() or len(code) != 6 or not hmac.compare_digest(expected, candidate):
            challenge.attempts += 1
            challenge.save(update_fields=["attempts", "updated_at"])
            remaining = max(0, challenge.max_attempts - challenge.attempts)
            return Response(
                {
                    "message": f"Incorrect verification code. {remaining} attempts remaining.",
                    "attempts_remaining": remaining,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        challenge.verified_at = timezone.now()
        challenge.verification_token = secrets.token_urlsafe(32)
        challenge.save(update_fields=["verified_at", "verification_token", "updated_at"])

        return Response(
            {
                "message": "Email verified successfully. Please set your password to launch your 14-day free trial.",
                "verification_token": challenge.verification_token,
                "email": challenge.email,
                "company_name": challenge.company_name,
            }
        )


class CompleteVerifiedRegistrationView(APIView):
    """
    POST /api/v1/auth/register/complete
    Atomically verifies the challenge, creates global User, Organization (Tenant), Branch,
    TenantMembership, Owner Role (164+ permissions), 14-day free trial (no card required),
    dispatches idempotent Owner Welcome Email, and logs the owner in.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    @transaction.atomic
    def post(self, request):
        challenge_token = str(request.data.get("challenge_token", "")).strip()
        verification_token = str(request.data.get("verification_token", "")).strip()
        password = str(request.data.get("password", ""))
        confirm_password = str(request.data.get("confirm_password", ""))

        if len(password) < 8:
            return Response(
                {"message": "Password must be at least 8 characters long."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if password != confirm_password:
            return Response(
                {"message": "Password and confirmation password do not match."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        challenge = (
            EmailVerificationChallenge.objects.select_for_update()
            .filter(
                challenge_token=challenge_token,
                verification_token=verification_token,
                verified_at__isnull=False,
                consumed_at__isnull=True,
            )
            .first()
        )
        if not challenge:
            return Response(
                {"message": "Invalid, unverified, or already used registration session."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        email = normalize_email_preserve_plus(challenge.email)
        if User.objects.filter(email__iexact=email).exists():
            return Response(
                {"message": "An account with this email already exists. Please sign in."},
                status=status.HTTP_409_CONFLICT,
            )

        first_name, _, last_name = challenge.full_name.partition(" ")
        phone_val = None
        if challenge.phone:
            digits = "".join(ch for ch in challenge.phone if ch.isdigit())
            if len(digits) >= 8:
                phone_candidate = challenge.phone if challenge.phone.startswith("+") else (f"+91{digits}" if len(digits) == 10 else f"+{digits}")
                if not User.objects.filter(phone_e164=phone_candidate).exists():
                    phone_val = phone_candidate

        user = User.objects.create_user(
            email=email,
            username=email,
            password=password,
            first_name=first_name or "Owner",
            last_name=last_name,
            phone=phone_val,
            department=User.Department.ADMIN,
            email_verified_at=challenge.verified_at,
        )

        trial_days = int(getattr(settings, "ERP_TRIAL_DAYS", 14))
        trial_ends_at = timezone.now() + timedelta(days=trial_days)

        plan, _ = SubscriptionPlan.objects.get_or_create(
            code="starter",
            defaults={
                "name": "Starter",
                "price_monthly": 2999,
                "price_yearly": 29990,
                "user_limit": 10,
                "branch_limit": 2,
                "storage_limit_mb": 5120,
                "feature_flags": {"trial_all_modules": True},
            },
        )
        slug = f"{slugify(challenge.company_name)[:45] or 'company'}-{uuid.uuid4().hex[:8]}"
        tenant = Tenant.objects.create(
            name=challenge.company_name,
            slug=slug,
            owner=user,
            status=Tenant.Status.TRIAL,
            plan=plan,
            trial_ends_at=trial_ends_at,
        )
        branch = Branch.objects.create(tenant=tenant, name="Main Plant", code="main")
        TenantMembership.objects.create(
            tenant=tenant,
            user=user,
            is_tenant_admin=True,
            default_branch=branch,
        )
        TenantSettings.objects.create(tenant=tenant)
        ErpSettings.objects.create(tenant=tenant, legal_name=challenge.company_name)
        install_permission_catalog()
        owner_role(tenant, user)

        for feature_key in FEATURES:
            if feature_key == "gst_integrations":
                continue
            Entitlement.objects.create(
                tenant=tenant,
                feature=feature_key,
                enabled=True,
                expires_at=trial_ends_at,
                reason=f"{trial_days}-day free trial activation",
                changed_by=user,
            )

        challenge.consumed_at = timezone.now()
        challenge.save(update_fields=["consumed_at", "updated_at"])

        audit(
            actor=user,
            action="tenant.trial.activated",
            resource=tenant,
            tenant=tenant,
            request=request,
            after={
                "company_name": tenant.name,
                "owner_email": email,
                "trial_days": trial_days,
                "trial_ends_at": trial_ends_at.isoformat(),
                "used_dev_bypass": challenge.used_dev_bypass,
            },
        )

        # Idempotent Owner Welcome Email (sent once)
        brand = get_brand_context()
        welcome_sent, _, _ = send_transactional_email(
            category=EmailDeliveryLog.Category.OWNER_WELCOME,
            recipient_email=user.email,
            subject=f"Welcome to {brand['brand_name']} — {tenant.name} is ready",
            template_prefix="owner_welcome",
            idempotency_key=f"welcome:tenant:{tenant.pk}:user:{user.pk}",
            actor=user,
            tenant=tenant,
            context={
                "owner_name": user.get_full_name() or user.email,
                "company_name": tenant.name,
                "tenant_slug": tenant.slug,
                "trial_days": trial_days,
                "trial_ends_at": trial_ends_at.strftime("%d %b %Y, %H:%M %Z"),
                "login_url": brand["login_url"],
            },
        )

        refresh = RefreshToken.for_user(user)
        memberships = list(
            TenantMembership.objects.filter(user=user, is_active=True)
            .values("tenant_id", "tenant__name", "is_tenant_admin")
        )
        response = Response(
            {
                "message": f"Welcome! Your {trial_days}-day free trial for {tenant.name} is active.",
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "welcome_email_sent": welcome_sent,
                "tenant": {
                    "id": tenant.id,
                    "name": tenant.name,
                    "slug": tenant.slug,
                    "status": tenant.status,
                    "trial_days": trial_days,
                    "trial_ends_at": trial_ends_at,
                },
                "userData": {
                    "id": user.id,
                    "name": user.get_full_name() or user.email,
                    "email": user.email,
                    "username": user.username,
                    "department": user.department,
                    "platform_admin": bool(user.platform_admin or user.is_superuser),
                    "is_superuser": bool(user.is_superuser),
                    "platform_role": user.platform_role,
                    "is_platform_staff": bool(user.is_platform_staff),
                    "memberships": memberships,
                },
            },
            status=status.HTTP_201_CREATED,
        )
        set_auth_cookies(response, refresh)
        get_token(request)
        return response


class PasswordResetRequestView(APIView):
    """
    POST /api/v1/auth/password-reset/request
    Generates a single-use expiring password reset token and emails it via central SMTP.
    Always returns a safe generic response.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        raw_email = str(request.data.get("email", "")).strip()
        ip_addr = _client_ip(request)
        if not _rate_limit_check(f"pwd_reset_ip:{ip_addr}", limit=10, window_seconds=3600):
            return Response(
                {"message": "Too many password reset requests. Please try again later."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        email = normalize_email_preserve_plus(raw_email)
        generic_msg = "If an active account exists for that email address, a password reset link has been sent."
        if not email or "@" not in email:
            return Response({"message": generic_msg})

        user = (
            User.objects.filter(email__iexact=email, is_active=True)
            .exclude(email__endswith=".myraid.invalid")
            .first()
        )
        if user:
            raw_token = secrets.token_urlsafe(32)
            expiry_minutes = int(getattr(settings, "PASSWORD_RESET_EXPIRY_MINUTES", 60))
            PasswordResetToken.objects.create(
                user=user,
                token_hash=_hash_token(raw_token),
                expires_at=timezone.now() + timedelta(minutes=expiry_minutes),
                ip_address=ip_addr,
            )
            brand = get_brand_context()
            reset_url = f"{brand['public_url']}/reset-password?token={raw_token}"
            send_transactional_email(
                category=EmailDeliveryLog.Category.PASSWORD_RESET,
                recipient_email=user.email,
                subject=f"Reset your {brand['brand_name']} password",
                template_prefix="password_reset",
                actor=user,
                context={
                    "reset_url": reset_url,
                    "expiry_minutes": expiry_minutes,
                },
            )
        return Response({"message": generic_msg})


class PasswordResetConfirmView(APIView):
    """
    POST /api/v1/auth/password-reset/confirm
    Consumes a single-use expiring password reset token and sets the new password.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    @transaction.atomic
    def post(self, request):
        raw_token = str(request.data.get("token", "")).strip()
        password = str(request.data.get("password", ""))
        confirm_password = str(request.data.get("confirm_password", password))

        if len(password) < 8:
            return Response(
                {"message": "Password must be at least 8 characters long."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if password != confirm_password:
            return Response(
                {"message": "Passwords do not match."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not raw_token:
            return Response(
                {"message": "Reset token is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        token_obj = (
            PasswordResetToken.objects.select_for_update()
            .select_related("user")
            .filter(token_hash=_hash_token(raw_token))
            .first()
        )
        if not token_obj or token_obj.used_at is not None:
            return Response(
                {"message": "This password reset link is invalid or has already been used."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if token_obj.expires_at <= timezone.now():
            return Response(
                {"message": "This password reset link has expired. Please request a new one."},
                status=status.HTTP_410_GONE,
            )

        user = token_obj.user
        user.set_password(password)
        user.save(update_fields=["password"])
        token_obj.used_at = timezone.now()
        token_obj.save(update_fields=["used_at", "updated_at"])

        AuditLog.objects.create(
            tenant=None,
            actor=user,
            action="auth.password_reset.completed",
            resource_type="User",
            resource_id=str(user.pk),
            ip_address=_client_ip(request),
        )
        return Response({"message": "Your password has been updated. You can now sign in."})
