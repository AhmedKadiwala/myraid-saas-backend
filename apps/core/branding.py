"""Centralized branding helpers for emails, PDFs, API metadata, and public endpoints."""

from django.conf import settings


def get_brand_context() -> dict:
    """Return consistent brand metadata driven from settings/environment."""
    public_url = getattr(settings, "ERP_PUBLIC_APP_URL", "http://localhost:5173").rstrip("/")
    return {
        "brand_name": getattr(settings, "APP_BRAND_NAME", "Myraid ERP"),
        "brand_tagline": getattr(
            settings,
            "APP_BRAND_TAGLINE",
            "One connected platform to run your manufacturing business.",
        ),
        "support_email": getattr(settings, "APP_BRAND_SUPPORT_EMAIL", "support@myraid.local"),
        "primary_color": getattr(settings, "APP_BRAND_PRIMARY_COLOR", "#0F172A"),
        "accent_color": getattr(settings, "APP_BRAND_ACCENT_COLOR", "#2563EB"),
        "public_url": public_url,
        "login_url": f"{public_url}/signin",
        "trial_url": f"{public_url}/start-trial",
    }
