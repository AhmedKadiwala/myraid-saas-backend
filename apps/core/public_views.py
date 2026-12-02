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
        "price_yearly_inr": 29990,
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
        "price_yearly_inr": 59990,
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
        "price_yearly_inr": 89990,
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
        "price_yearly_inr": 119990,
        "tagline": "Full Phase-1 ERP price cap — unlimited modules, API/webhooks, and multi-plant scale.",
        "user_limit": 200,
        "branch_limit": 25,
        "warehouse_limit": 50,
        "storage_limit_gb": 500,
        "support_level": "Dedicated Account & Technical Support",
        "modules": [
            "All Phase-1 ERP Modules Unlocked (Price Capped)",
            "Custom Roles & Granular 164+ Permissions",
            "Approval Workflows & Custom Fields",
            "API Keys & Signed Webhooks",
            "Tally Accounting Exports & Custom Print Templates",
        ],
    },
)


def ensure_public_subscription_plans():
    """Idempotently ensure the 4 public Indian-market plans exist in SubscriptionPlan."""
    for tier in PUBLIC_PRICING_TIERS:
        SubscriptionPlan.objects.update_or_create(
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
                    "warehouse_limit": tier["warehouse_limit"],
                    "support_level": tier["support_level"],
                    "modules": tier["modules"],
                },
                "is_active": True,
            },
        )


class PublicConfigView(APIView):
    """GET /api/v1/public/config — Centralized brand config, public plans, and trial terms."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        brand = get_brand_context()
        return Response({
            "brand": brand,
            "trial_days": int(getattr(settings, "ERP_TRIAL_DAYS", 14)),
            "pricing_tiers": list(PUBLIC_PRICING_TIERS),
            "modular_cap_inr": 11999,
            "basic_price_inr": 2999,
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
