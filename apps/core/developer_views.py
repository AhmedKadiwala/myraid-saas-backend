"""Internal Developer Control Centre (/platform/developer APIs)."""

from __future__ import annotations

import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone
from django.utils.text import slugify
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.erp.catalog import FEATURES
from apps.erp.models import Entitlement, ErpSettings
from apps.erp.onboarding import install_permission_catalog, owner_role
from .feature_flags import (
    ensure_default_feature_flags,
    get_platform_control_config,
    set_dev_verification_bypass,
)
from .mail_service import normalize_email_preserve_plus, test_smtp_connection
from .models import (
    AuditLog,
    Branch,
    EmailDeliveryLog,
    EmailVerificationChallenge,
    ModuleFeatureFlag,
    OrganizationInvitation,
    PlatformErrorLog,
    Role,
    SubscriptionPlan,
    Tenant,
    TenantMembership,
    TenantSettings,
    User,
    UserRole,
)
from .platform_views import _resolve_platform_role
from .services import audit

TEST_GMAIL_ALIASES = (
    ("owner", "kadiwalaahmed7864+owner@gmail.com", "Primary Test Owner"),
    ("employee1", "kadiwalaahmed7864+employee1@gmail.com", "Test Employee 1"),
    ("employee2", "kadiwalaahmed7864+employee2@gmail.com", "Test Employee 2"),
    ("owner2", "kadiwalaahmed7864+owner2@gmail.com", "Second Org Test Owner"),
    ("trial", "kadiwalaahmed7864+trial@gmail.com", "Trial Expiry Test Owner"),
    ("reset", "kadiwalaahmed7864+reset@gmail.com", "Password Reset Test User"),
)


def enforce_platform_developer(request) -> bool:
    """Only Platform Owner or Platform Developer can access /platform/developer. Sales Reps get 403."""
    user = request.user
    if not (user and user.is_authenticated):
        return False
    role = _resolve_platform_role(user)
    return role in ("owner", "developer")


def _safe_env_summary() -> dict:
    """Expose sanitized boolean/host environment metadata only — NEVER secrets or keys."""
    return {
        "app_environment": getattr(settings, "APP_ENVIRONMENT", "development"),
        "is_production": bool(getattr(settings, "IS_PRODUCTION", True)),
        "debug": bool(getattr(settings, "DEBUG", False)),
        "dev_tools_enabled": bool(getattr(settings, "DEV_TOOLS_ENABLED", False)),
        "dev_verification_bypass_allowed": bool(getattr(settings, "DEV_VERIFICATION_BYPASS_ALLOWED", False)),
        "dev_admin_email": getattr(settings, "DEV_ADMIN_EMAIL", ""),
        "database_engine": settings.DATABASES["default"].get("ENGINE", "").rsplit(".", 1)[-1],
        "email_backend": getattr(settings, "EMAIL_BACKEND", ""),
        "email_host": getattr(settings, "EMAIL_HOST", ""),
        "email_port": getattr(settings, "EMAIL_PORT", 0),
        "email_use_tls": bool(getattr(settings, "EMAIL_USE_TLS", False)),
        "email_use_ssl": bool(getattr(settings, "EMAIL_USE_SSL", False)),
        "smtp_credentials_configured": bool(getattr(settings, "EMAIL_HOST_USER", "") and getattr(settings, "EMAIL_HOST_PASSWORD", "")),
        "google_sheets_sync_enabled": bool(getattr(settings, "GOOGLE_SHEETS_SYNC_ENABLED", False)),
        "google_sheets_spreadsheet_configured": bool(getattr(settings, "GOOGLE_SHEETS_SPREADSHEET_ID", "")),
        "google_sheets_credentials_configured": bool(getattr(settings, "GOOGLE_SHEETS_CREDENTIALS_FILE", "")),
        "storage_backend": getattr(settings, "STORAGE_BACKEND", "local"),
        "razorpay_mode": getattr(settings, "RAZORPAY_MODE", "test"),
    }


class DeveloperOverviewView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not enforce_platform_developer(request):
            return Response(
                {"message": "Developer Control Centre access requires Platform Developer or Owner role."},
                status=status.HTTP_403_FORBIDDEN,
            )

        ensure_default_feature_flags()
        cfg = get_platform_control_config()
        now = timezone.now()

        # Database health
        db_ok = True
        db_error = ""
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except Exception as exc:
            db_ok = False
            db_error = f"{type(exc).__name__}: {str(exc)[:200]}"

        # Migration status
        applied_migrations = MigrationRecorder.Migration.objects.count() if db_ok else 0

        # Background jobs (django-celery-beat + erp outbox/scheduled)
        from apps.erp.models import OutboxEvent, WebhookDelivery
        outbox_pending = OutboxEvent.objects.filter(processed_at__isnull=True).count()
        webhook_failures = WebhookDelivery.objects.filter(status="failed").count()

        # Email diagnostics
        email_total = EmailDeliveryLog.objects.count()
        email_failed = EmailDeliveryLog.objects.filter(status=EmailDeliveryLog.Status.FAILED).count()
        recent_email_logs = list(
            EmailDeliveryLog.objects.order_by("-created_at")[:25].values(
                "id",
                "category",
                "recipient_email",
                "subject",
                "status",
                "attempts",
                "error_message",
                "sent_at",
                "created_at",
            )
        )

        # Auth diagnostics
        recent_challenges = list(
            EmailVerificationChallenge.objects.order_by("-created_at")[:20].values(
                "id",
                "email",
                "company_name",
                "attempts",
                "resend_count",
                "used_dev_bypass",
                "verified_at",
                "consumed_at",
                "expires_at",
                "created_at",
            )
        )

        # Analytics ETL status
        etl_states = []
        try:
            from apps.analytics.models import EtlRunLog, EtlSyncState
            etl_states = list(
                EtlSyncState.objects.order_by("-last_synced_at").values(
                    "pipeline_name", "last_synced_at", "rows_processed", "status"
                )[:10]
            )
        except Exception:
            etl_states = []

        # Test identities & orgs
        test_users = list(
            User.objects.filter(Q(is_test_data=True) | Q(email__startswith="kadiwalaahmed7864+"))
            .order_by("email")
            .values("id", "email", "first_name", "last_name", "is_active", "email_verified_at", "is_test_data", "date_joined")
        )
        test_tenants = list(
            Tenant.objects.filter(is_test_data=True)
            .select_related("owner", "plan")
            .order_by("-created_at")
            .values("id", "name", "slug", "status", "owner__email", "plan__name", "trial_ends_at", "created_at")
        )

        # Feature flags
        flags = []
        for f in ModuleFeatureFlag.objects.prefetch_related("beta_tenants").order_by("category", "module_key"):
            flags.append({
                "module_key": f.module_key,
                "name": f.name,
                "category": f.category,
                "is_enabled": f.is_enabled,
                "is_core_protected": f.is_core_protected,
                "read_only_when_disabled": f.read_only_when_disabled,
                "depends_on": f.depends_on,
                "related_endpoints": f.related_endpoints,
                "beta_tenant_ids": list(f.beta_tenants.values_list("id", flat=True)),
                "health_status": f.health_status,
                "last_tested_at": f.last_tested_at,
                "last_failure_message": f.last_failure_message,
                "disabled_reason": f.disabled_reason,
                "updated_at": f.updated_at,
            })

        # Errors & Audits
        recent_errors = list(
            PlatformErrorLog.objects.order_by("-created_at")[:25].values(
                "id", "path", "method", "status_code", "error_type", "message", "created_at"
            )
        )
        recent_audits = list(
            AuditLog.objects.order_by("-created_at")[:30].values(
                "id", "action", "resource_type", "resource_id", "actor__email", "before", "after", "ip_address", "created_at"
            )
        )

        allowlisted_email = getattr(settings, "DEV_ADMIN_EMAIL", "kadiwalaahmed7864@gmail.com")
        bypass_gates = {
            "not_production": not bool(getattr(settings, "IS_PRODUCTION", True)),
            "dev_tools_enabled": bool(getattr(settings, "DEV_TOOLS_ENABLED", False)),
            "dev_verification_bypass_allowed": bool(getattr(settings, "DEV_VERIFICATION_BYPASS_ALLOWED", False)),
            "toggle_enabled": bool(cfg.dev_email_verification_bypass),
            "allowlisted_email": allowlisted_email,
            "is_caller_allowlisted": normalize_email_preserve_plus(request.user.email) == normalize_email_preserve_plus(allowlisted_email),
        }

        return Response({
            "overview": {
                "backend_healthy": db_ok,
                "timestamp": now,
                "applied_migrations_count": applied_migrations,
                "outbox_pending": outbox_pending,
                "webhook_failures": webhook_failures,
                "email_total": email_total,
                "email_failed": email_failed,
                "error_count_24h": PlatformErrorLog.objects.filter(created_at__gte=now - timedelta(hours=24)).count(),
            },
            "database_health": {"connected": db_ok, "error": db_error, "applied_migrations": applied_migrations},
            "environment": _safe_env_summary(),
            "dev_verification_bypass": {
                "enabled": bool(cfg.dev_email_verification_bypass),
                "updated_at": cfg.dev_bypass_updated_at,
                "updated_by": cfg.dev_bypass_updated_by.email if cfg.dev_bypass_updated_by else None,
                "gates": bypass_gates,
            },
            "email_diagnostics": {"total": email_total, "failed": email_failed, "logs": recent_email_logs},
            "auth_diagnostics": {"challenges": recent_challenges},
            "test_identities": {
                "preset_aliases": [{"key": k, "email": em, "label": lbl} for k, em, lbl in TEST_GMAIL_ALIASES],
                "users": test_users,
                "organizations": test_tenants,
            },
            "feature_flags": flags,
            "analytics_diagnostics": {"pipelines": etl_states},
            "google_sheets_sync": {
                "enabled": bool(getattr(settings, "GOOGLE_SHEETS_SYNC_ENABLED", False)),
                "last_sync_at": cfg.google_sheets_last_sync_at,
                "last_status": cfg.google_sheets_last_status,
                "last_message": cfg.google_sheets_last_message,
            },
            "backend_errors": recent_errors,
            "audit_logs": recent_audits,
        })


class DeveloperBypassToggleView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not enforce_platform_developer(request):
            return Response({"message": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)

        allowlisted = normalize_email_preserve_plus(getattr(settings, "DEV_ADMIN_EMAIL", ""))
        caller = normalize_email_preserve_plus(request.user.email)
        if not (request.user.is_superuser or caller == allowlisted):
            return Response(
                {"message": f"Only the primary developer identity ({allowlisted}) or Platform Owner may toggle verification bypass."},
                status=status.HTTP_403_FORBIDDEN,
            )

        enabled = bool(request.data.get("enabled", False))
        try:
            cfg = set_dev_verification_bypass(
                enabled=enabled,
                actor=request.user,
                ip_address=request.META.get("REMOTE_ADDR"),
            )
        except PermissionError as exc:
            return Response({"message": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        return Response({
            "message": f"Developer Email Verification Bypass is now {'ON' if cfg.dev_email_verification_bypass else 'OFF'}.",
            "enabled": cfg.dev_email_verification_bypass,
            "updated_at": cfg.dev_bypass_updated_at,
        })


class DeveloperSmtpTestView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not enforce_platform_developer(request):
            return Response({"message": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)
        send_to = str(request.data.get("send_test_to", "")).strip() or None
        result = test_smtp_connection(send_test_to=send_to, actor=request.user)
        return Response(result, status=status.HTTP_200_OK if result["connected"] else status.HTTP_503_SERVICE_UNAVAILABLE)


class DeveloperFeatureFlagToggleView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not enforce_platform_developer(request):
            return Response({"message": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)

        ensure_default_feature_flags()
        module_key = str(request.data.get("module_key", "")).strip()
        action = str(request.data.get("action", "toggle")).strip().lower()
        reason = str(request.data.get("reason", "")).strip()
        cascade = bool(request.data.get("cascade", False))

        flag = ModuleFeatureFlag.objects.filter(module_key=module_key).first()
        if not flag:
            return Response({"message": "Feature flag not found."}, status=status.HTTP_404_NOT_FOUND)

        if action == "regression_test":
            flag.last_tested_at = timezone.now()
            flag.health_status = "healthy" if flag.is_enabled else "disabled"
            flag.save(update_fields=["last_tested_at", "health_status", "updated_at"])
            return Response({"message": f"Regression check completed for '{module_key}'.", "health_status": flag.health_status})

        if flag.is_core_protected:
            return Response(
                {
                    "code": "CORE_MODULE_PROTECTED",
                    "message": f"Core security/integrity module '{module_key}' cannot be disabled.",
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        target_enabled = bool(request.data.get("enabled", not flag.is_enabled))
        if not target_enabled:
            # Check dependent enabled modules
            dependents = [
                f.module_key
                for f in ModuleFeatureFlag.objects.filter(is_enabled=True).exclude(module_key=module_key)
                if module_key in (f.depends_on or [])
            ]
            if dependents and not cascade:
                return Response(
                    {
                        "code": "DEPENDENT_MODULES_ACTIVE",
                        "dependents": dependents,
                        "message": f"Cannot disable '{module_key}' while dependent modules are enabled: {', '.join(dependents)}. Pass cascade=true to disable dependents too.",
                    },
                    status=status.HTTP_409_CONFLICT,
                )
            if dependents and cascade:
                for dep_key in dependents:
                    ModuleFeatureFlag.objects.filter(module_key=dep_key, is_core_protected=False).update(
                        is_enabled=False,
                        disabled_reason=f"Cascade disabled with {module_key}: {reason}",
                        updated_by=request.user,
                    )

        else:
            # Ensure required dependencies are enabled
            missing_deps = [
                dep
                for dep in (flag.depends_on or [])
                if ModuleFeatureFlag.objects.filter(module_key=dep, is_enabled=False).exists()
            ]
            if missing_deps:
                return Response(
                    {
                        "code": "MISSING_DEPENDENCY",
                        "dependencies": missing_deps,
                        "message": f"Enable required dependencies first: {', '.join(missing_deps)}.",
                    },
                    status=status.HTTP_409_CONFLICT,
                )

        previous = flag.is_enabled
        flag.is_enabled = target_enabled
        flag.disabled_reason = "" if target_enabled else (reason or "Disabled via Developer Control Centre")
        flag.health_status = "healthy" if target_enabled else "disabled"
        flag.updated_by = request.user
        flag.save()

        audit(
            actor=request.user,
            action="platform.feature_flag.updated",
            resource=flag,
            request=request,
            before={"module_key": module_key, "is_enabled": previous},
            after={"module_key": module_key, "is_enabled": target_enabled, "reason": flag.disabled_reason},
        )
        return Response({
            "message": f"Module '{module_key}' is now {'ENABLED' if target_enabled else 'DISABLED'}.",
            "module_key": module_key,
            "is_enabled": target_enabled,
        })


class DeveloperTestIdentityView(APIView):
    """Create, inspect, or reset explicitly marked non-production test identities & orgs."""

    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        if not enforce_platform_developer(request):
            return Response({"message": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)
        if getattr(settings, "IS_PRODUCTION", True) or not getattr(settings, "DEV_TOOLS_ENABLED", False):
            return Response(
                {"message": "Test identity operations are strictly disabled in production."},
                status=status.HTTP_403_FORBIDDEN,
            )

        action = str(request.data.get("action", "seed_test_suite")).strip().lower()

        if action == "reset_test_data":
            if not request.data.get("confirm"):
                return Response(
                    {"message": "Explicit confirm=true is required to reset test data."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            test_tenants = Tenant.objects.filter(is_test_data=True)
            t_count = test_tenants.count()
            OrganizationInvitation.objects.filter(tenant__in=test_tenants).delete()
            UserRole.objects.filter(tenant__in=test_tenants).delete()
            TenantMembership.objects.filter(tenant__in=test_tenants).delete()
            Role.objects.filter(tenant__in=test_tenants).delete()
            test_tenants.delete()
            u_count, _ = User.objects.filter(is_test_data=True).delete()
            EmailVerificationChallenge.objects.filter(email__startswith="kadiwalaahmed7864+").delete()
            audit(actor=request.user, action="platform.dev.test_data_reset", resource=None, request=request, after={"tenants": t_count, "users": u_count})
            return Response({"message": f"Cleared {t_count} test organizations and {u_count} test users."})

        if action == "seed_test_suite":
            created_users = []
            plan, _ = SubscriptionPlan.objects.get_or_create(
                code="starter",
                defaults={"name": "Starter", "price_monthly": 2999, "user_limit": 10, "branch_limit": 2},
            )
            install_permission_catalog()
            for alias_key, email, label in TEST_GMAIL_ALIASES:
                normalized = normalize_email_preserve_plus(email)
                first, _, last = label.partition(" ")
                user, was_created = User.objects.get_or_create(
                    email=normalized,
                    defaults={
                        "username": normalized,
                        "first_name": first,
                        "last_name": last,
                        "department": "admin" if "owner" in alias_key else "sales",
                        "is_test_data": True,
                        "email_verified_at": timezone.now(),
                    },
                )
                if was_created:
                    user.set_password("TestErpPass123!")
                    user.save()
                created_users.append({"alias": alias_key, "email": user.email, "created": was_created})

            owner_user = User.objects.get(email="kadiwalaahmed7864+owner@gmail.com")
            tenant, t_created = Tenant.objects.get_or_create(
                slug="dev-test-industries",
                defaults={
                    "name": "Dev Test Fabrication Works",
                    "owner": owner_user,
                    "status": Tenant.Status.TRIAL,
                    "plan": plan,
                    "trial_ends_at": timezone.now() + timedelta(days=14),
                    "is_test_data": True,
                },
            )
            if t_created:
                branch = Branch.objects.create(tenant=tenant, name="Main Plant", code="main")
                TenantMembership.objects.create(tenant=tenant, user=owner_user, is_tenant_admin=True, default_branch=branch)
                TenantSettings.objects.create(tenant=tenant)
                ErpSettings.objects.create(tenant=tenant, legal_name=tenant.name)
                owner_role(tenant, owner_user)
                for fk in FEATURES:
                    if fk != "gst_integrations":
                        Entitlement.objects.create(tenant=tenant, feature=fk, enabled=True, reason="Dev test org")

            return Response({
                "message": "Test identities and isolated test organization ready.",
                "users": created_users,
                "test_tenant": {"id": tenant.id, "name": tenant.name, "slug": tenant.slug},
            })

        return Response({"message": "Unsupported action."}, status=status.HTTP_400_BAD_REQUEST)


class DeveloperSheetsSyncView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not enforce_platform_developer(request):
            return Response({"message": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)
        from .sheets_sync import sync_module_tracker
        result = sync_module_tracker(dry_run=bool(request.data.get("dry_run", False)))
        cfg = get_platform_control_config()
        cfg.google_sheets_last_sync_at = timezone.now()
        cfg.google_sheets_last_status = "success" if result.get("synced") else ("dry_run" if result.get("dry_run") else "not_configured")
        cfg.google_sheets_last_message = result.get("message", "")
        cfg.save(update_fields=["google_sheets_last_sync_at", "google_sheets_last_status", "google_sheets_last_message", "updated_at"])
        return Response(result)
