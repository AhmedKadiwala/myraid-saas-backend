"""Founder-facing SaaS Platform Control Centre (/platform/admin APIs)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .mail_service import normalize_email_preserve_plus
from .models import (
    AuditLog,
    Branch,
    Company,
    Invoice,
    SubscriptionPlan,
    Tenant,
    TenantMembership,
    TenantSettings,
    TenantSubscription,
    User,
)
from .public_views import PUBLIC_PRICING_TIERS, ensure_public_subscription_plans, serialize_public_plan
from .services import audit


def _resolve_platform_role(user: User) -> str:
    if user.is_superuser or user.platform_admin or user.platform_role == User.PlatformRole.OWNER:
        return "owner"
    if user.platform_sales_rep or user.platform_role == User.PlatformRole.SALES:
        return "sales"
    if user.platform_role == User.PlatformRole.DEVELOPER:
        return "developer"
    return "staff" if user.is_staff else ""


def enforce_platform_staff(request) -> bool:
    user = request.user
    return bool(
        user
        and user.is_authenticated
        and (
            user.is_superuser
            or user.platform_admin
            or user.platform_sales_rep
            or user.platform_role in ("owner", "sales", "developer")
            or user.is_staff
        )
    )


def enforce_platform_commercial_access(request) -> bool:
    """Owner and Sales Representative can view tenants/subscriptions; pure Developer cannot."""
    if not enforce_platform_staff(request):
        return False
    return _resolve_platform_role(request.user) in ("owner", "sales")


def enforce_platform_owner(request) -> bool:
    user = request.user
    return bool(
        user
        and user.is_authenticated
        and (
            user.is_superuser
            or user.platform_admin
            or user.platform_role == User.PlatformRole.OWNER
        )
    )


def _tenant_monthly_inr(tenant: Tenant, sub: TenantSubscription | None) -> float:
    if tenant.agreed_monthly_price is not None:
        return float(tenant.agreed_monthly_price)
    if sub and sub.plan and sub.plan.price_monthly is not None:
        return float(sub.plan.price_monthly)
    if tenant.plan and tenant.plan.price_monthly is not None:
        return float(tenant.plan.price_monthly)
    return 2999.0


class PlatformOverviewView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not enforce_platform_commercial_access(request):
            return Response(
                {"message": "Access denied. Platform Owner or Sales role required."},
                status=status.HTTP_403_FORBIDDEN,
            )

        now = timezone.now()
        role = _resolve_platform_role(request.user)
        search_q = str(request.query_params.get("q", "")).strip()
        status_filter = str(request.query_params.get("status", "")).strip().lower()

        all_tenants = Tenant.objects.filter(is_test_data=False)
        total_tenants = all_tenants.count()
        total_users = User.objects.filter(is_test_data=False).count()

        active_trial_qs = all_tenants.filter(
            status=Tenant.Status.TRIAL
        ).filter(Q(trial_ends_at__isnull=True) | Q(trial_ends_at__gt=now))
        active_trials = active_trial_qs.count()
        trials_nearing_expiry = active_trial_qs.filter(
            trial_ends_at__isnull=False,
            trial_ends_at__lte=now + timedelta(days=3),
        ).count()
        expired_trials = all_tenants.filter(
            status=Tenant.Status.TRIAL,
            trial_ends_at__isnull=False,
            trial_ends_at__lte=now,
        ).count()
        paid_orgs_qs = all_tenants.filter(status=Tenant.Status.ACTIVE)
        paid_organizations = paid_orgs_qs.count()
        churned_count = all_tenants.filter(
            status__in=[Tenant.Status.SUSPENDED, Tenant.Status.CANCELLED]
        ).count()

        conversion_pct = round((paid_organizations / total_tenants) * 100, 2) if total_tenants else 0.0
        churn_pct = round((churned_count / total_tenants) * 100, 2) if total_tenants else 0.0

        mrr = 0.0
        for t in paid_orgs_qs.select_related("plan", "subscription", "subscription__plan"):
            sub = getattr(t, "subscription", None)
            mrr += _tenant_monthly_inr(t, sub)

        # Distribution by status and plan
        status_distribution = {
            str(st.value): all_tenants.filter(status=st).count()
            for st in (Tenant.Status.TRIAL, Tenant.Status.ACTIVE, Tenant.Status.SUSPENDED, Tenant.Status.CANCELLED)
        }
        plan_distribution = {}
        for t in all_tenants.select_related("plan"):
            p_name = t.plan.name if t.plan else "Unassigned"
            plan_distribution[p_name] = plan_distribution.get(p_name, 0) + 1

        tenants_qs = all_tenants.select_related("owner", "plan", "subscription", "subscription__plan").order_by("-created_at")
        if search_q:
            tenants_qs = tenants_qs.filter(
                Q(name__icontains=search_q)
                | Q(slug__icontains=search_q)
                | Q(owner__email__icontains=search_q)
                | Q(owner__first_name__icontains=search_q)
                | Q(owner__last_name__icontains=search_q)
                | Q(owner__phone__icontains=search_q)
            )
        if status_filter and status_filter != "all":
            tenants_qs = tenants_qs.filter(status=status_filter)

        tenants_data = []
        for t in tenants_qs[:150]:
            owner = t.owner
            sub = getattr(t, "subscription", None)
            plan = (sub.plan if sub and sub.plan else t.plan)
            plan_name = plan.name if plan else "Starter"
            plan_code = plan.code if plan else "starter"
            plan_price = _tenant_monthly_inr(t, sub)
            sub_status = sub.status if sub else t.status
            members_count = TenantMembership.objects.filter(tenant=t, is_active=True).count()
            days_remaining = None
            if t.trial_ends_at:
                days_remaining = max(0, (t.trial_ends_at - now).days)

            tenants_data.append({
                "id": t.id,
                "name": t.name,
                "slug": t.slug,
                "status": t.status,
                "owner_name": (owner.get_full_name() or owner.username) if owner else "N/A",
                "owner_email": owner.email if owner else "N/A",
                "owner_phone": (owner.phone_e164 or owner.phone or "N/A") if owner else "N/A",
                "plan_name": plan_name,
                "plan_code": plan_code,
                "plan_price_inr": plan_price,
                "subscription_status": sub_status,
                "trial_ends_at": t.trial_ends_at,
                "trial_days_remaining": days_remaining,
                "members_count": members_count,
                "created_at": t.created_at,
            })

        recent_registrations = [
            {
                "id": row["id"],
                "name": row["name"],
                "owner_email": row["owner_email"],
                "status": row["status"],
                "created_at": row["created_at"],
            }
            for row in tenants_data[:8]
        ]

        staff_data = []
        if role == "owner":
            staff_users = (
                User.objects.filter(
                    Q(is_superuser=True)
                    | Q(platform_admin=True)
                    | Q(platform_role__isnull=False)
                    | Q(platform_sales_rep=True)
                )
                .distinct()
                .order_by("email")
            )
            for u in staff_users:
                u_role = _resolve_platform_role(u)
                staff_data.append({
                    "id": u.id,
                    "email": u.email,
                    "name": u.get_full_name() or u.username,
                    "phone": u.phone_e164 or u.phone or "",
                    "role": u_role,
                    "role_display": dict(User.PlatformRole.choices).get(u_role, u_role.capitalize()),
                    "is_superuser": u.is_superuser,
                    "last_login": u.last_login,
                    "created_at": u.date_joined,
                })

        recent_audits = list(
            AuditLog.objects.filter(action__startswith="platform.")
            .select_related("actor", "tenant")
            .order_by("-created_at")[:20]
            .values(
                "id",
                "action",
                "resource_type",
                "resource_id",
                "actor__email",
                "tenant__name",
                "after",
                "created_at",
            )
        )

        ensure_public_subscription_plans()
        tier_order = {tier["code"]: idx for idx, tier in enumerate(PUBLIC_PRICING_TIERS)}
        plan_rows = list(SubscriptionPlan.objects.filter(code__in=list(tier_order.keys())))
        plan_rows.sort(key=lambda p: tier_order.get(p.code, 999))
        plans_data = [
            {
                "id": p.id,
                "is_active": p.is_active,
                **serialize_public_plan(p),
            }
            for p in plan_rows
        ]

        return Response({
            "metrics": {
                "total_organizations": total_tenants,
                "total_tenants": total_tenants,
                "active_trials": active_trials,
                "trial_tenants": active_trials,
                "trials_nearing_expiry": trials_nearing_expiry,
                "expired_trials": expired_trials,
                "paid_organizations": paid_organizations,
                "active_subscriptions": paid_organizations,
                "conversion_percentage": conversion_pct,
                "churn_percentage": churn_pct,
                "total_users": total_users,
                "mrr_inr": round(mrr, 2) if role == "owner" else None,
                "status_distribution": status_distribution,
                "plan_distribution": plan_distribution,
            },
            "plans": plans_data,
            "recent_registrations": recent_registrations,
            "tenants": tenants_data,
            "staff": staff_data,
            "audit_logs": recent_audits,
            "current_user_platform_role": role,
        })


class PlatformStaffManageView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not enforce_platform_owner(request):
            return Response(
                {"message": "Only the Platform Owner can manage internal SaaS staff."},
                status=status.HTTP_403_FORBIDDEN,
            )

        email = normalize_email_preserve_plus(str(request.data.get("email", "")))
        name = str(request.data.get("name", "")).strip()
        password = str(request.data.get("password", "")).strip()
        role = str(request.data.get("role", "sales")).strip().lower()

        if not email or "@" not in email:
            return Response({"message": "Valid email address is required."}, status=status.HTTP_400_BAD_REQUEST)
        if role not in ("owner", "sales", "developer"):
            return Response(
                {"message": "Role must be one of: owner, sales, developer."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        first_name, _, last_name = name.partition(" ")
        user, _ = User.objects.get_or_create(
            email=email,
            defaults={
                "username": email,
                "first_name": first_name or "Staff",
                "last_name": last_name,
                "is_staff": True,
                "is_active": True,
            },
        )
        user.platform_role = role
        user.is_staff = True
        user.department = "admin"
        user.platform_admin = role == "owner"
        user.is_superuser = role == "owner"
        user.platform_sales_rep = role == "sales"
        if password:
            user.set_password(password)
        if name:
            user.first_name = first_name
            user.last_name = last_name
        user.save()

        audit(
            actor=request.user,
            action="platform.staff.configured",
            resource=user,
            request=request,
            after={"email": user.email, "platform_role": role},
        )

        return Response(
            {
                "message": f"Platform staff member '{email}' configured as '{role}'.",
                "staff": {
                    "id": user.id,
                    "email": user.email,
                    "name": user.get_full_name() or user.email,
                    "role": role,
                },
            },
            status=status.HTTP_201_CREATED,
        )


class PlatformSubscriptionActionView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        if not enforce_platform_commercial_access(request):
            return Response(
                {"message": "Platform Owner or Sales Representative access required."},
                status=status.HTTP_403_FORBIDDEN,
            )

        role = _resolve_platform_role(request.user)
        tenant_id = request.data.get("tenant_id")
        action = str(request.data.get("action", "activate")).strip().lower()
        plan_code = str(request.data.get("plan_code", "")).strip().lower()
        payment_ref = str(request.data.get("payment_reference", "")).strip()
        reason = str(request.data.get("reason", "")).strip()

        tenant = Tenant.objects.select_for_update().filter(pk=tenant_id).first()
        if not tenant:
            return Response({"message": "Organization not found."}, status=status.HTTP_404_NOT_FOUND)

        if action in ("suspend", "cancel", "restore") and role != "owner":
            return Response(
                {"message": "Only the Platform Owner can suspend, cancel, or restore organizations."},
                status=status.HTTP_403_FORBIDDEN,
            )

        plan = tenant.plan
        if plan_code:
            plan = SubscriptionPlan.objects.filter(code=plan_code, is_active=True).first() or plan
        if plan is None:
            plan, _ = SubscriptionPlan.objects.get_or_create(
                code="starter",
                defaults={
                    "name": "Starter",
                    "price_monthly": Decimal("2999.00"),
                    "price_yearly": Decimal("29990.00"),
                    "user_limit": 10,
                    "branch_limit": 2,
                    "storage_limit_mb": 5120,
                },
            )

        sub = TenantSubscription.objects.filter(tenant=tenant).first()
        if sub is None:
            sub = TenantSubscription.objects.create(
                tenant=tenant,
                plan=plan,
                razorpay_subscription_id=f"manual_{tenant.pk}_{uuid.uuid4().hex[:10]}",
                status=TenantSubscription.Status.AUTHENTICATED,
            )

        before_state = {"tenant_status": tenant.status, "sub_status": sub.status, "trial_ends_at": str(tenant.trial_ends_at)}
        now = timezone.now()

        if action == "activate":
            sub.plan = plan
            sub.status = TenantSubscription.Status.ACTIVE
            sub.current_period_start = now
            sub.current_period_end = now + timedelta(days=30)
            sub.cancel_at_period_end = False
            sub.save()

            tenant.plan = plan
            tenant.status = Tenant.Status.ACTIVE
            if "agreed_monthly_price" in request.data:
                raw_agreed = request.data.get("agreed_monthly_price")
                tenant.agreed_monthly_price = Decimal(str(raw_agreed)) if raw_agreed not in (None, "") else None
            if not tenant.billing_start_date:
                tenant.billing_start_date = now.date()
            tenant.save(update_fields=["plan", "status", "agreed_monthly_price", "billing_start_date", "updated_at"])

            # Record verified manual payment invoice if requested
            default_amt = tenant.agreed_monthly_price if tenant.agreed_monthly_price is not None else (plan.price_monthly or "2999")
            amount = Decimal(str(request.data.get("amount_inr") or default_amt))
            if amount > 0:
                Invoice.objects.create(
                    tenant=tenant,
                    subscription=sub,
                    number=f"SAAS-{tenant.pk}-{uuid.uuid4().hex[:6].upper()}",
                    razorpay_invoice_id=payment_ref or f"manual-{uuid.uuid4().hex[:10]}",
                    status=Invoice.Status.PAID,
                    amount=amount,
                    tax=Decimal("0.00"),
                    currency="INR",
                    paid_at=now,
                )
            msg = f"Subscription for '{tenant.name}' activated on {plan.name}."

        elif action == "update_pricing":
            if role != "owner":
                return Response(
                    {"message": "Only the Platform Owner can set custom tenant pricing."},
                    status=status.HTTP_403_FORBIDDEN,
                )
            raw_agreed = request.data.get("agreed_monthly_price")
            tenant.plan = plan
            tenant.agreed_monthly_price = Decimal(str(raw_agreed)) if raw_agreed not in (None, "") else None
            tenant.save(update_fields=["plan", "agreed_monthly_price", "updated_at"])
            if sub:
                sub.plan = plan
                sub.save(update_fields=["plan", "updated_at"])
            msg = f"Pricing updated for '{tenant.name}'."

        elif action == "extend_trial":
            days = max(1, min(30, int(request.data.get("days", 14))))
            anchor = tenant.trial_ends_at if (tenant.trial_ends_at and tenant.trial_ends_at > now) else now
            tenant.trial_ends_at = anchor + timedelta(days=days)
            tenant.status = Tenant.Status.TRIAL
            tenant.save(update_fields=["trial_ends_at", "status", "updated_at"])
            sub.status = TenantSubscription.Status.AUTHENTICATED
            sub.save(update_fields=["status", "updated_at"])
            msg = f"Trial for '{tenant.name}' extended by {days} days."

        elif action == "suspend":
            tenant.status = Tenant.Status.SUSPENDED
            tenant.save(update_fields=["status", "updated_at"])
            sub.status = TenantSubscription.Status.PAST_DUE
            sub.save(update_fields=["status", "updated_at"])
            msg = f"Organization '{tenant.name}' suspended."

        elif action == "cancel":
            tenant.status = Tenant.Status.CANCELLED
            tenant.save(update_fields=["status", "updated_at"])
            sub.status = TenantSubscription.Status.CANCELLED
            sub.save(update_fields=["status", "updated_at"])
            msg = f"Subscription for '{tenant.name}' cancelled."

        elif action == "restore":
            if sub.current_period_end and sub.current_period_end > now:
                tenant.status = Tenant.Status.ACTIVE
                sub.status = TenantSubscription.Status.ACTIVE
            else:
                tenant.status = Tenant.Status.TRIAL
                if not tenant.trial_ends_at or tenant.trial_ends_at <= now:
                    tenant.trial_ends_at = now + timedelta(days=14)
                sub.status = TenantSubscription.Status.AUTHENTICATED
            tenant.save(update_fields=["status", "trial_ends_at", "updated_at"])
            sub.save(update_fields=["status", "updated_at"])
            msg = f"Organization '{tenant.name}' restored to {tenant.status}."

        else:
            return Response({"message": "Invalid action."}, status=status.HTTP_400_BAD_REQUEST)

        audit(
            actor=request.user,
            action=f"platform.tenant.{action}",
            resource=tenant,
            tenant=tenant,
            request=request,
            before=before_state,
            after={"tenant_status": tenant.status, "sub_status": sub.status, "reason": reason, "payment_ref": payment_ref},
        )
        return Response({
            "message": msg,
            "tenant_id": tenant.id,
            "status": tenant.status,
            "trial_ends_at": tenant.trial_ends_at,
        })


class PlatformPlanUpdateView(APIView):
    """POST /api/v1/platform/plans/update — Allow Platform Owner to adjust public plan pricing, discount %, and limits."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not enforce_platform_owner(request):
            return Response(
                {"message": "Only the Platform Owner can adjust subscription plan pricing."},
                status=status.HTTP_403_FORBIDDEN,
            )

        ensure_public_subscription_plans()
        code = str(request.data.get("code", "")).strip().lower()
        plan = SubscriptionPlan.objects.filter(code=code).first()
        if not plan:
            return Response({"message": "Subscription plan not found."}, status=status.HTTP_404_NOT_FOUND)

        before = {
            "price_monthly": str(plan.price_monthly),
            "price_yearly": str(plan.price_yearly),
            "user_limit": plan.user_limit,
            "branch_limit": plan.branch_limit,
            "storage_limit_mb": plan.storage_limit_mb,
            "feature_flags": dict(plan.feature_flags or {}),
        }

        try:
            if "price_monthly_inr" in request.data:
                val = Decimal(str(request.data["price_monthly_inr"]))
                if val < 0:
                    raise ValueError("Monthly price must be non-negative.")
                plan.price_monthly = val
            if "price_yearly_inr" in request.data:
                val = Decimal(str(request.data["price_yearly_inr"]))
                if val < 0:
                    raise ValueError("Yearly price must be non-negative.")
                plan.price_yearly = val
            if "user_limit" in request.data:
                plan.user_limit = max(1, int(request.data["user_limit"]))
            if "branch_limit" in request.data:
                plan.branch_limit = max(1, int(request.data["branch_limit"]))
            if "storage_limit_gb" in request.data:
                plan.storage_limit_mb = max(1, int(request.data["storage_limit_gb"])) * 1024
            if "is_active" in request.data:
                plan.is_active = bool(request.data["is_active"])

            flags = dict(plan.feature_flags or {})
            if "launch_discount_pct" in request.data:
                pct = int(request.data["launch_discount_pct"])
                if pct < 0 or pct > 80:
                    raise ValueError("Launch discount must be between 0% and 80%.")
                flags["launch_discount_pct"] = pct
            if "semi_annual_discount_pct" in request.data:
                pct = int(request.data["semi_annual_discount_pct"])
                if pct < 0 or pct > 80:
                    raise ValueError("Semi-annual discount must be between 0% and 80%.")
                flags["semi_annual_discount_pct"] = pct
            if "annual_discount_pct" in request.data:
                pct = int(request.data["annual_discount_pct"])
                if pct < 0 or pct > 80:
                    raise ValueError("Annual discount must be between 0% and 80%.")
                flags["annual_discount_pct"] = pct
                if "price_yearly_inr" not in request.data:
                    annual_monthly = round(float(plan.price_monthly) * (100 - pct) / 100)
                    plan.price_yearly = Decimal(str(annual_monthly * 12))
            if "warehouse_limit" in request.data:
                flags["warehouse_limit"] = max(1, int(request.data["warehouse_limit"]))
            if "tagline" in request.data:
                flags["tagline"] = str(request.data["tagline"]).strip()
            if "support_level" in request.data:
                flags["support_level"] = str(request.data["support_level"]).strip()
            plan.feature_flags = flags
        except (ValueError, TypeError) as exc:
            return Response({"message": str(exc) or "Invalid plan parameters."}, status=status.HTTP_400_BAD_REQUEST)

        plan.save()

        audit(
            actor=request.user,
            action="platform.plan.updated",
            resource=plan,
            request=request,
            before=before,
            after={
                "code": plan.code,
                "price_monthly": str(plan.price_monthly),
                "price_yearly": str(plan.price_yearly),
                "launch_discount_pct": flags.get("launch_discount_pct", 0),
                "user_limit": plan.user_limit,
            },
        )

        return Response({
            "message": f"{plan.name} pricing updated successfully.",
            "plan": {"id": plan.id, "is_active": plan.is_active, **serialize_public_plan(plan)},
        })


def _seed_minimal_demo_records(tenant: Tenant, branch: Branch, actor: User) -> None:
    """Populate lightweight realistic ERP sample data once for a fresh demo workspace."""
    from apps.erp import models as m, services as svc
    from apps.erp.catalog import FEATURES
    from apps.erp.money import calculate_line

    if m.Item.objects.filter(tenant=tenant).exists():
        return

    base = {"tenant": tenant, "branch": branch, "created_by": actor}
    wh = m.Warehouse.objects.create(**base, name="Main Demo Warehouse", code="WH-DEMO", address="Pune Demo Works")
    c1 = Company.objects.create(tenant=tenant, name="Apex Fabrication Demo", address="Chakan MIDC, Pune", gst_no="27AAECA1234F1Z5")
    c2 = Company.objects.create(tenant=tenant, name="Vertex Engineering Demo", address="Peenya, Bengaluru", gst_no="29AABCV4412K1Z6")
    m.CustomerProfile.objects.create(**base, customer=c1, contact_name="Neha Shah", email="demo.customer1@florence.local", phone="9000001001", payment_terms=30, credit_limit=450000)
    m.CustomerProfile.objects.create(**base, customer=c2, contact_name="Ananya Iyer", email="demo.customer2@florence.local", phone="9000001002", payment_terms=30, credit_limit=600000)

    s1 = m.Supplier.objects.create(**base, name="Pioneer Steel Demo Co.", contact_name="Rohan Shah", email="demo.supplier@florence.local", phone="9000002001", payment_terms=30)

    items = []
    for i, (name, unit, rate, opening) in enumerate([
        ("Mild steel sheet · 2 mm", "kg", Decimal("85.00"), Decimal("500")),
        ("Square hollow section · 40 mm", "m", Decimal("220.00"), Decimal("250")),
        ("Stainless steel fasteners", "pcs", Decimal("12.00"), Decimal("1000")),
    ]):
        item = m.Item.objects.create(
            **base,
            name=name,
            sku=f"DEMO-{i+1:03d}",
            unit=unit,
            purchase_rate=rate,
            sale_rate=rate * Decimal("1.25"),
            reorder_level=50,
            target_stock=300,
            category="Raw materials",
        )
        items.append(item)
        svc.move_stock(tenant=tenant, actor=actor, item=item, warehouse=wh, quantity=opening, unit_cost=rate, kind="opening", reason="Demo workspace opening stock")

    quote = m.Document.objects.create(
        **base,
        kind="quotation",
        number=svc.number(tenant, "quotation"),
        title="Demo Fabrication Quote",
        customer=c1,
        date=timezone.localdate(),
        due_date=timezone.localdate() + timedelta(days=15),
        warehouse=wh,
    )
    calc = calculate_line({"quantity": 10, "rate": str(items[0].sale_rate), "tax_rate": 18})
    m.DocumentLine.objects.create(**base, document=quote, item=items[0], description=items[0].name, unit=items[0].unit, **calc)
    svc.total_document(quote)

    po = m.Document.objects.create(
        **base,
        kind="purchase_order",
        number=svc.number(tenant, "purchase_order"),
        title="Demo Material Replenishment",
        supplier=s1,
        date=timezone.localdate(),
        due_date=timezone.localdate() + timedelta(days=7),
        warehouse=wh,
    )
    po_calc = calculate_line({"quantity": 50, "rate": str(items[1].purchase_rate), "tax_rate": 18})
    m.DocumentLine.objects.create(**base, document=po, item=items[1], description=items[1].name, unit=items[1].unit, **po_calc)
    svc.total_document(po)
    svc.post_document(po, actor, set(FEATURES))


class PlatformDemoWorkspaceView(APIView):
    """POST /api/v1/platform/demo-workspace — Provision or open an isolated demo workspace (is_test_data=True) for platform staff."""

    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        if not enforce_platform_staff(request):
            return Response(
                {"message": "Platform staff access required."},
                status=status.HTTP_403_FORBIDDEN,
            )

        from apps.erp.catalog import FEATURES
        from apps.erp.models import Entitlement, ErpSettings
        from apps.erp.onboarding import install_permission_catalog, owner_role

        now = timezone.now()
        install_permission_catalog()
        ensure_public_subscription_plans()
        plan = SubscriptionPlan.objects.filter(code="enterprise").first() or SubscriptionPlan.objects.first()

        # Strictly isolate to test/demo tenants — never grant access to real customer tenants.
        tenant = Tenant.objects.filter(is_test_data=True).order_by("id").first()
        if tenant is None:
            tenant = Tenant.objects.create(
                slug="florence-demo-workspace",
                name="Florence Demo Workspace",
                owner=request.user,
                status=Tenant.Status.TRIAL,
                plan=plan,
                trial_ends_at=now + timedelta(days=30),
                is_test_data=True,
            )
        else:
            if tenant.status not in (Tenant.Status.ACTIVE, Tenant.Status.TRIAL):
                tenant.status = Tenant.Status.TRIAL
            if tenant.status == Tenant.Status.TRIAL and (not tenant.trial_ends_at or tenant.trial_ends_at <= now):
                tenant.trial_ends_at = now + timedelta(days=30)
            tenant.save(update_fields=["status", "trial_ends_at", "updated_at"])

        branch, _ = Branch.objects.get_or_create(
            tenant=tenant,
            code="main",
            defaults={"name": "Main Plant", "is_active": True},
        )
        TenantSettings.objects.get_or_create(tenant=tenant)
        ErpSettings.objects.get_or_create(tenant=tenant, defaults={"legal_name": tenant.name})

        membership, _ = TenantMembership.objects.get_or_create(
            tenant=tenant,
            user=request.user,
            defaults={"is_tenant_admin": True, "is_active": True, "default_branch": branch},
        )
        if not membership.is_active or not membership.is_tenant_admin or not membership.default_branch_id:
            membership.is_active = True
            membership.is_tenant_admin = True
            membership.default_branch = membership.default_branch or branch
            membership.save(update_fields=["is_active", "is_tenant_admin", "default_branch", "updated_at"])

        owner_role(tenant, request.user)
        for fk in FEATURES:
            if fk != "gst_integrations":
                Entitlement.objects.update_or_create(
                    tenant=tenant,
                    feature=fk,
                    defaults={"enabled": True, "expires_at": None, "reason": "Platform demo workspace"},
                )

        _seed_minimal_demo_records(tenant, branch, request.user)

        audit(
            actor=request.user,
            action="platform.demo_workspace.entered",
            resource=tenant,
            tenant=tenant,
            request=request,
            after={"tenant_id": tenant.id, "slug": tenant.slug, "is_test_data": True},
        )

        memberships = list(
            TenantMembership.objects.filter(user=request.user, is_active=True)
            .values("tenant_id", "tenant__name", "is_tenant_admin")
        )
        return Response({
            "message": f"Demo workspace '{tenant.name}' is ready.",
            "tenant": {
                "id": tenant.id,
                "name": tenant.name,
                "slug": tenant.slug,
                "is_test_data": True,
            },
            "memberships": memberships,
        })
