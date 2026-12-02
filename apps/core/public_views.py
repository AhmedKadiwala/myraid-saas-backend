"""Public unauthenticated endpoints for centralized branding, pricing plans, and contact inquiries."""

from __future__ import annotations

from django.conf import settings
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle

from .api import APIView
from .branding import get_brand_context
from .mail_service import normalize_email_preserve_plus, send_transactional_email
from .models import EmailDeliveryLog, SubscriptionPlan


PUBLIC_PRICING_TIERS = (
    {
        "code": "starter",
        "name": "Starter",
        "price_monthly_inr": 2999,
        "price_yearly_inr": 25188,
        "launch_discount_pct": 10,
        "semi_annual_discount_pct": 20,
        "annual_discount_pct": 30,
        "tagline": "For small workshops & fabricators digitizing quotes, orders, and GST billing.",
        "user_limit": 5,
        "branch_limit": 1,
        "warehouse_limit": 1,
        "storage_limit_gb": 5,
        "support_level": "Email & Help Centre",
        "modules": [
            "Customers & CRM",
            "GST-Inclusive Quotations & PDFs",
            "Sales Orders & Invoices",
            "Payment Receipts & Receivables",
            "Audit Log & CSV/Excel Export",
        ],
    },
    {
        "code": "growth",
        "name": "Growth",
        "price_monthly_inr": 5999,
        "price_yearly_inr": 50388,
        "launch_discount_pct": 10,
        "semi_annual_discount_pct": 20,
        "annual_discount_pct": 30,
        "tagline": "For growing manufacturers connecting procurement, stock, and factory job cards.",
        "user_limit": 15,
        "branch_limit": 3,
        "warehouse_limit": 3,
        "storage_limit_gb": 25,
        "support_level": "Priority Email & Onboarding",
        "popular": True,
        "modules": [
            "Everything in Starter",
            "Purchase Requisitions, POs & GRN",
            "Multi-Warehouse Inventory & Stock Ledger",
            "Production Job Cards & Stage Tracking",
            "Dispatch Challans & Gate Passes",
            "Expense & Recurring Cost Tracking",
        ],
    },
    {
        "code": "business",
        "name": "Business",
        "price_monthly_inr": 8999,
        "price_yearly_inr": 75588,
        "launch_discount_pct": 10,
        "semi_annual_discount_pct": 20,
        "annual_discount_pct": 30,
        "tagline": "For multi-plant engineering firms needing QA, HRMS, payroll, and job profitability.",
        "user_limit": 50,
        "branch_limit": 10,
        "warehouse_limit": 10,
        "storage_limit_gb": 100,
        "support_level": "Dedicated Onboarding Specialist",
        "modules": [
            "Everything in Growth",
            "BOM, Work Centres, Machines & Routing",
            "Quality Assurance, Hydro-Test & NCR",
            "HRMS, Shifts, Attendance & Payroll",
            "Job Costing & Management P&L",
            "Analytics Star Schema Dashboards",
        ],
    },
    {
        "code": "enterprise",
        "name": "Enterprise",
        "price_monthly_inr": 11999,
        "price_yearly_inr": 100788,
        "launch_discount_pct": 10,
        "semi_annual_discount_pct": 20,
        "annual_discount_pct": 30,
        "tagline": "Full Phase-1 ERP price cap — unlimited modules, API/webhooks, and multi-plant scale.",
        "user_limit": 200,
        "branch_limit": 25,
        "warehouse_limit": 50,
        "storage_limit_gb": 500,
        "support_level": "Dedicated Account & Technical Support",
        "modules": [
            "All Phase-1 ERP Modules Unlocked (Price Capped)",
            "Custom Roles & Granular Permissions",
            "Approval Workflows & Custom Fields",
            "API Keys & Signed Webhooks",
            "Tally Accounting Exports & Custom Print Templates",
        ],
    },
)

_DEFAULT_TIER_BY_CODE = {tier["code"]: tier for tier in PUBLIC_PRICING_TIERS}


def ensure_public_subscription_plans():
    """Idempotently seed the 4 public Indian-market plans without overwriting manual price edits."""
    for tier in PUBLIC_PRICING_TIERS:
        plan, created = SubscriptionPlan.objects.get_or_create(
            code=tier["code"],
            defaults={
                "name": tier["name"],
                "price_monthly": tier["price_monthly_inr"],
                "price_yearly": tier["price_yearly_inr"],
                "currency": "INR",
                "user_limit": tier["user_limit"],
                "branch_limit": tier["branch_limit"],
                "storage_limit_mb": tier["storage_limit_gb"] * 1024,
                "feature_flags": {
                    "tagline": tier["tagline"],
                    "popular": bool(tier.get("popular", False)),
                    "launch_discount_pct": tier.get("launch_discount_pct", 10),
                    "semi_annual_discount_pct": tier.get("semi_annual_discount_pct", 20),
                    "annual_discount_pct": tier.get("annual_discount_pct", 30),
                    "warehouse_limit": tier["warehouse_limit"],
                    "support_level": tier["support_level"],
                    "modules": tier["modules"],
                },
                "is_active": True,
            },
        )
        if not created:
            flags = dict(plan.feature_flags or {})
            changed = False
            for k, v in (
                ("tagline", tier["tagline"]),
                ("popular", bool(tier.get("popular", False))),
                ("launch_discount_pct", tier.get("launch_discount_pct", 10)),
                ("semi_annual_discount_pct", tier.get("semi_annual_discount_pct", 20)),
                ("annual_discount_pct", tier.get("annual_discount_pct", 30)),
                ("warehouse_limit", tier["warehouse_limit"]),
                ("support_level", tier["support_level"]),
                ("modules", tier["modules"]),
            ):
                if k not in flags:
                    flags[k] = v
                    changed = True
            # Remove hardcoded permission count if present in previously seeded plans
            mods = flags.get("modules")
            if isinstance(mods, list) and any("164+" in str(m) for m in mods):
                flags["modules"] = [str(m).replace("Granular 164+ Permissions", "Granular Permissions").replace("164+ ", "") for m in mods]
                changed = True
            if changed:
                plan.feature_flags = flags
                plan.save(update_fields=["feature_flags", "updated_at"])


def serialize_public_plan(plan: SubscriptionPlan) -> dict:
    """Serialize a SubscriptionPlan row into the public pricing payload."""
    default_tier = _DEFAULT_TIER_BY_CODE.get(plan.code, {})
    flags = plan.feature_flags or {}
    price_monthly = int(round(float(plan.price_monthly or default_tier.get("price_monthly_inr", 0))))
    discount_pct = max(0, min(80, int(flags.get("launch_discount_pct", default_tier.get("launch_discount_pct", 10)) or 0)))
    semi_annual_discount_pct = max(0, min(80, int(flags.get("semi_annual_discount_pct", default_tier.get("semi_annual_discount_pct", 20)) or 0)))
    annual_discount_pct = max(0, min(80, int(flags.get("annual_discount_pct", default_tier.get("annual_discount_pct", 30)) or 0)))

    discounted_monthly = int(round(price_monthly * (100 - discount_pct) / 100)) if discount_pct else price_monthly
    semi_annual_monthly = int(round(price_monthly * (100 - semi_annual_discount_pct) / 100)) if semi_annual_discount_pct else price_monthly
    semi_annual_total = semi_annual_monthly * 6
    annual_monthly = int(round(price_monthly * (100 - annual_discount_pct) / 100)) if annual_discount_pct else price_monthly
    annual_total = annual_monthly * 12

    price_yearly = int(round(float(plan.price_yearly or annual_total)))
    return {
        "code": plan.code,
        "name": plan.name,
        "price_monthly_inr": price_monthly,
        "price_yearly_inr": price_yearly,
        "launch_discount_pct": discount_pct,
        "semi_annual_discount_pct": semi_annual_discount_pct,
        "annual_discount_pct": annual_discount_pct,
        "discounted_monthly_inr": discounted_monthly,
        "semi_annual_monthly_inr": semi_annual_monthly,
        "semi_annual_total_inr": semi_annual_total,
        "annual_monthly_inr": annual_monthly,
        "annual_total_inr": annual_total,
        "tagline": flags.get("tagline", default_tier.get("tagline", "")),
        "user_limit": int(plan.user_limit or default_tier.get("user_limit", 5)),
        "branch_limit": int(plan.branch_limit or default_tier.get("branch_limit", 1)),
        "warehouse_limit": int(flags.get("warehouse_limit", default_tier.get("warehouse_limit", 1))),
        "storage_limit_gb": max(1, int(round((plan.storage_limit_mb or 1024) / 1024))),
        "support_level": flags.get("support_level", default_tier.get("support_level", "Email & Help Centre")),
        "popular": bool(flags.get("popular", default_tier.get("popular", False))),
        "modules": list(flags.get("modules", default_tier.get("modules", []))),
    }


class PublicConfigView(APIView):
    """GET /api/v1/public/config — Centralized brand config, DB-backed plans, and trial terms."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        ensure_public_subscription_plans()
        tier_order = {tier["code"]: idx for idx, tier in enumerate(PUBLIC_PRICING_TIERS)}
        db_plans = list(
            SubscriptionPlan.objects.filter(
                is_active=True,
                code__in=list(tier_order.keys()),
            )
        )
        db_plans.sort(key=lambda p: tier_order.get(p.code, 999))
        pricing_tiers = [serialize_public_plan(p) for p in db_plans] if db_plans else list(PUBLIC_PRICING_TIERS)
        starter_price = next((t["price_monthly_inr"] for t in pricing_tiers if t["code"] == "starter"), 2999)
        enterprise_price = next((t["price_monthly_inr"] for t in pricing_tiers if t["code"] == "enterprise"), 11999)
        brand = get_brand_context()
        return Response({
            "brand": brand,
            "trial_days": int(getattr(settings, "ERP_TRIAL_DAYS", 14)),
            "pricing_tiers": pricing_tiers,
            "modular_cap_inr": enterprise_price,
            "basic_price_inr": starter_price,
        })


class PublicContactThrottle(AnonRateThrottle):
    rate = "10/hour"


class PublicContactView(APIView):
    """POST /api/v1/public/contact — Handle marketing contact form inquiries safely."""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [PublicContactThrottle]

    def post(self, request):
        name = str(request.data.get("name", "")).strip()
        company = str(request.data.get("company", "")).strip()
        email = normalize_email_preserve_plus(request.data.get("email", ""))
        phone = str(request.data.get("phone", "")).strip()
        message = str(request.data.get("message", "")).strip()

        if not name or not email or "@" not in email or not message:
            return Response(
                {"message": "Please provide your name, a valid email address, and your inquiry message."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        brand = get_brand_context()
        support_email = brand["support_email"]
        send_transactional_email(
            category=EmailDeliveryLog.Category.NOTIFICATION,
            recipient_email=support_email,
            subject=f"[{brand['brand_name']} Contact] Inquiry from {name} ({company or 'N/A'})",
            template_prefix="notification",
            reply_to=[email],
            context={
                "heading": "New Website Contact Inquiry",
                "message": f"Name: {name}\nCompany: {company}\nEmail: {email}\nPhone: {phone}\n\nMessage:\n{message}",
            },
        )
        return Response(
            {"message": "Thank you for contacting us. Our industrial ERP team will respond shortly."},
            status=status.HTTP_201_CREATED,
        )
