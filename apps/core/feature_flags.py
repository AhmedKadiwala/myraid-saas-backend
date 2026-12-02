"""Developer verification bypass gates and safe module feature-flag management."""

from __future__ import annotations

from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import APIException

from .mail_service import normalize_email_preserve_plus
from .models import AuditLog, ModuleFeatureFlag, PlatformControlConfig, Tenant

# Immutable Core Security Foundation: these can NEVER be disabled globally.
CORE_PROTECTED_MODULES = (
    ("auth", "Authentication & Identity", ["core_rbac"]),
    ("session_management", "JWT & Session Management", ["auth"]),
    ("tenant_isolation", "Multi-Tenant Data Isolation", []),
    ("core_rbac", "Granular 4-Table RBAC", ["tenant_isolation"]),
    ("security_enforcement", "API & CSRF Security Controls", ["auth"]),
    ("data_integrity", "Transactional & Ledger Integrity", []),
    ("audit_logging", "Immutable Audit Logging", []),
    ("organization_access", "Essential Organization Access", ["tenant_isolation"]),
    ("billing_access", "Subscription & Billing Access Checks", ["organization_access"]),
)

CONFIGURABLE_MODULES = (
    ("crm_advanced", "Advanced CRM & Pipeline Automation", "optional", ["organization_access"], ["/api/v1/erp/leads/", "/api/v1/erp/opportunities/", "/api/v1/erp/crm-activities/"]),
    ("sales_forecasting", "Sales Targets & Revenue Forecasting", "beta", ["crm_advanced"], ["/api/v1/erp/sales-targets/", "/api/v1/analytics/dashboards/"]),
    ("advanced_reporting", "Management P&L & GST Summaries", "optional", ["billing_access"], ["/api/v1/erp/profitability/", "/api/v1/erp/gst-summary/"]),
    ("analytics_warehouse", "PostgreSQL Analytics Star Schema & KPIs", "optional", ["advanced_reporting"], ["/api/v1/analytics/dashboards/", "/api/v1/analytics/etl/run/"]),
    ("bulk_import_export", "Bulk CSV/Excel Import & Export", "optional", ["data_integrity"], ["/api/v1/erp/imports/", "/api/v1/erp/export/"]),
    ("google_sheets_sync", "Google Sheets QA & Module Sync", "experimental", ["audit_logging"], ["/api/v1/platform/developer/sheets-sync/"]),
    ("smart_notifications", "SMTP & In-App Smart Notifications", "optional", ["auth"], ["/api/v1/erp/communications/", "/api/v1/notifications/"]),
    ("document_processing", "PDF Quotations, Invoices & R2 Presign", "optional", ["organization_access"], ["/api/v1/erp/print/", "/api/v1/storage/presign-upload/"]),
    ("production_dashboards", "Shop-Floor Production & Delay Dashboards", "beta", ["bom_routing"], ["/api/v1/erp/jobs/", "/api/v1/analytics/dashboards/"]),
    ("workflow_automation", "Custom Approval Rules & Scheduled Outbox", "optional", ["core_rbac"], ["/api/v1/erp/approvals/", "/api/v1/erp/approval-rules/"]),
    ("bom_routing", "BOM, Work Centres, Machines & Routing", "optional", ["organization_access"], ["/api/v1/erp/boms/", "/api/v1/erp/work-centers/", "/api/v1/erp/machines/"]),
    ("quality_assurance", "QA Inspections, Hydro-Test & NCR", "optional", ["bom_routing"], ["/api/v1/erp/quality-inspections/"]),
    ("dispatch_ewaybill", "Dispatch Challans, E-Way Bill & Gate Passes", "optional", ["organization_access"], ["/api/v1/erp/gate-passes/", "/api/v1/erp/documents/"]),
    ("hr_payroll", "HRMS, Attendance, Shifts & Payroll Runs", "optional", ["organization_access"], ["/api/v1/erp/employees/", "/api/v1/erp/payroll/"]),
    ("api_webhooks", "External API Keys & Signed Webhooks", "optional", ["security_enforcement"], ["/api/v1/erp/api-credentials/", "/api/v1/erp/webhooks/"]),
)


class FeatureDisabledException(APIException):
    status_code = 403
    default_code = "FEATURE_DISABLED"

    def __init__(self, module_key: str, reason: str = "", read_only_preserved: bool = True):
        detail = {
            "code": "FEATURE_DISABLED",
            "module": module_key,
            "read_only_preserved": read_only_preserved,
            "message": f"Module '{module_key}' is currently disabled by platform administration."
            + (f" Reason: {reason}" if reason else ""),
        }
        super().__init__(detail=detail, code="FEATURE_DISABLED")


def ensure_default_feature_flags() -> list[ModuleFeatureFlag]:
    """Idempotently seed all Core and configurable ModuleFeatureFlag records."""
    flags = []
    for key, name, deps in CORE_PROTECTED_MODULES:
        flag, created = ModuleFeatureFlag.objects.get_or_create(
            module_key=key,
            defaults={
                "name": name,
                "category": ModuleFeatureFlag.Classification.CORE,
                "is_enabled": True,
                "is_core_protected": True,
                "read_only_when_disabled": True,
                "depends_on": deps,
                "related_endpoints": [],
                "health_status": "healthy",
            },
        )
        if not flag.is_core_protected or not flag.is_enabled:
            flag.is_core_protected = True
            flag.is_enabled = True
            flag.category = ModuleFeatureFlag.Classification.CORE
            flag.save(update_fields=["is_core_protected", "is_enabled", "category", "updated_at"])
        flags.append(flag)

    for key, name, category, deps, endpoints in CONFIGURABLE_MODULES:
        flag, _ = ModuleFeatureFlag.objects.get_or_create(
            module_key=key,
            defaults={
                "name": name,
                "category": category,
                "is_enabled": True,
                "is_core_protected": False,
                "read_only_when_disabled": True,
                "depends_on": deps,
                "related_endpoints": endpoints,
                "health_status": "healthy",
            },
        )
        flags.append(flag)
    return flags


def is_module_enabled(module_key: str, tenant: Tenant | None = None, is_write: bool = True) -> tuple[bool, ModuleFeatureFlag | None]:
    """
    Evaluate module state following precedence:
    1. Core security controls are ALWAYS enabled.
    2. Platform-level ModuleFeatureFlag (if disabled globally, check beta_tenants or read-only preservation).
    3. Tenant-level entitlement/settings (handled separately by apps.erp.security).
    """
    if module_key in {k for k, _, _ in CORE_PROTECTED_MODULES}:
        return True, None
    flag = ModuleFeatureFlag.objects.filter(module_key=module_key).first()
    if flag is None:
        return True, None
    if flag.is_core_protected:
        return True, flag
    if flag.is_enabled:
        return True, flag
    if tenant and flag.category == ModuleFeatureFlag.Classification.BETA and flag.beta_tenants.filter(pk=tenant.pk).exists():
        return True, flag
    if not is_write and flag.read_only_when_disabled:
        return True, flag
    return False, flag


def require_module_flag(module_key: str, tenant: Tenant | None = None, is_write: bool = True) -> None:
    enabled, flag = is_module_enabled(module_key, tenant=tenant, is_write=is_write)
    if not enabled:
        raise FeatureDisabledException(
            module_key=module_key,
            reason=flag.disabled_reason if flag else "",
            read_only_preserved=flag.read_only_when_disabled if flag else True,
        )


def get_platform_control_config() -> PlatformControlConfig:
    cfg, _ = PlatformControlConfig.objects.get_or_create(key="default")
    return cfg


def is_dev_verification_bypass_active_for(email: str) -> bool:
    """
    Strict 6-gate check for Developer Email Verification Bypass:
      1. Not in production (IS_PRODUCTION is False)
      2. DEV_TOOLS_ENABLED is True
      3. DEV_VERIFICATION_BYPASS_ALLOWED is True
      4. DB PlatformControlConfig toggle is ON
      5. Exact email allowlist match against DEV_ADMIN_EMAIL (no +tag stripping)
    """
    if getattr(settings, "IS_PRODUCTION", True):
        return False
    if not getattr(settings, "DEV_TOOLS_ENABLED", False):
        return False
    if not getattr(settings, "DEV_VERIFICATION_BYPASS_ALLOWED", False):
        return False
    allowlisted = normalize_email_preserve_plus(getattr(settings, "DEV_ADMIN_EMAIL", ""))
    candidate = normalize_email_preserve_plus(email)
    if not allowlisted or candidate != allowlisted:
        return False
    cfg = get_platform_control_config()
    return bool(cfg.dev_email_verification_bypass)


def set_dev_verification_bypass(enabled: bool, actor, ip_address: str | None = None) -> PlatformControlConfig:
    """Toggle developer verification bypass with full server-side environment & audit enforcement."""
    if getattr(settings, "IS_PRODUCTION", True):
        raise PermissionError("Developer verification bypass is permanently disabled in production.")
    if not getattr(settings, "DEV_TOOLS_ENABLED", False) or not getattr(settings, "DEV_VERIFICATION_BYPASS_ALLOWED", False):
        raise PermissionError("Developer verification bypass is disabled by server configuration.")

    cfg = get_platform_control_config()
    previous = bool(cfg.dev_email_verification_bypass)
    cfg.dev_email_verification_bypass = bool(enabled)
    cfg.dev_bypass_updated_by = actor
    cfg.dev_bypass_updated_at = timezone.now()
    cfg.save(update_fields=["dev_email_verification_bypass", "dev_bypass_updated_by", "dev_bypass_updated_at", "updated_at"])

    AuditLog.objects.create(
        tenant=None,
        actor=actor,
        action="platform.dev_bypass.toggle",
        resource_type="PlatformControlConfig",
        resource_id=str(cfg.pk),
        before={"dev_email_verification_bypass": previous},
        after={"dev_email_verification_bypass": bool(enabled)},
        ip_address=ip_address,
        metadata={"allowlisted_email": getattr(settings, "DEV_ADMIN_EMAIL", "")},
    )
    return cfg
