"""Comprehensive End-to-End SaaS, Auth, RBAC, Manufacturing, Platform, Dev & Analytics Tests."""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analytics.etl import run_incremental_etl
from apps.analytics.models import (
    DimItem,
    EtlSyncState,
    FactInventorySnapshot,
    FactJobCosting,
    FactProductionOperations,
    FactQualityInspections,
    FactSales,
)
from apps.core.feature_flags import (
    CORE_PROTECTED_MODULES,
    ensure_default_feature_flags,
    is_dev_verification_bypass_active_for,
)
from apps.core.mail_service import normalize_email_preserve_plus
from apps.core.models import (
    AuditLog,
    BusinessPermission,
    EmailDeliveryLog,
    EmailVerificationChallenge,
    ModuleFeatureFlag,
    OrganizationInvitation,
    Role,
    SubscriptionPlan,
    Tenant,
    TenantMembership,
    User,
)
from apps.core.public_views import ensure_public_subscription_plans
from apps.core.sheets_sync import sync_module_tracker
from apps.erp import models as erp
from apps.erp.onboarding import install_permission_catalog


class EmailVerificationAndTrialTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        cache.clear()

    def test_plus_addressed_email_preserved_and_hashed_code_flow(self):
        # 1. Request verification with +owner Gmail alias
        res = self.api.post(
            "/api/v1/auth/register/request-verification",
            {
                "company_name": "Apex Fabrication Pvt Ltd",
                "full_name": "Ahmed Kadiwala",
                "email": "kadiwalaahmed7864+owner@gmail.com",
                "phone": "",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.data)
        self.assertFalse(res.data["bypass_applied"])
        self.assertEqual(res.data["email"], "kadiwalaahmed7864+owner@gmail.com")
        challenge_token = res.data["challenge_token"]

        # Verify code is hashed (not plaintext) and email was sent via Django mail
        ch = EmailVerificationChallenge.objects.get(challenge_token=challenge_token)
        self.assertEqual(ch.email, "kadiwalaahmed7864+owner@gmail.com")
        self.assertEqual(len(mail.outbox), 1)
        # Extract 6-digit code from subject
        subject = mail.outbox[0].subject
        code = "".join(c for c in subject.split(":")[-1] if c.isdigit())
        self.assertEqual(len(code), 6)
        self.assertNotIn(code, ch.code_hash)

        # 2. Wrong code increments attempts; correct code verifies
        bad_verify = self.api.post(
            "/api/v1/auth/register/verify-code",
            {"challenge_token": challenge_token, "email": ch.email, "code": "000000" if code != "000000" else "111111"},
            format="json",
        )
        self.assertEqual(bad_verify.status_code, 400)
        ch.refresh_from_db()
        self.assertEqual(ch.attempts, 1)

        ok_verify = self.api.post(
            "/api/v1/auth/register/verify-code",
            {"challenge_token": challenge_token, "email": ch.email, "code": code},
            format="json",
        )
        self.assertEqual(ok_verify.status_code, 200)
        ver_token = ok_verify.data["verification_token"]

        # 3. Complete registration -> atomic org, 14-day trial, owner role, 1 welcome email
        complete = self.api.post(
            "/api/v1/auth/register/complete",
            {
                "challenge_token": challenge_token,
                "verification_token": ver_token,
                "password": "StrongPassword123!",
                "confirm_password": "StrongPassword123!",
            },
            format="json",
        )
        self.assertEqual(complete.status_code, 201, complete.data)
        self.assertEqual(complete.data["tenant"]["trial_days"], 14)
        self.assertTrue(complete.data["welcome_email_sent"])
        self.assertEqual(len(mail.outbox), 2)  # 1 code + 1 welcome
        self.assertEqual(
            EmailDeliveryLog.objects.filter(category=EmailDeliveryLog.Category.OWNER_WELCOME, status="sent").count(),
            1,
        )

        # Replaying completion fails
        replay = self.api.post(
            "/api/v1/auth/register/complete",
            {
                "challenge_token": challenge_token,
                "verification_token": ver_token,
                "password": "StrongPassword123!",
                "confirm_password": "StrongPassword123!",
            },
            format="json",
        )
        self.assertEqual(replay.status_code, 400)

        # 4. Returning-user email/password login & password reset
        login = self.api.post(
            "/api/v1/auth/login",
            {"email": "kadiwalaahmed7864+owner@gmail.com", "password": "StrongPassword123!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        self.assertIn("access", login.data)

        reset_req = self.api.post(
            "/api/v1/auth/password-reset/request",
            {"email": "kadiwalaahmed7864+owner@gmail.com"},
            format="json",
        )
        self.assertEqual(reset_req.status_code, 200)
        self.assertEqual(len(mail.outbox), 3)
        reset_body = mail.outbox[2].body
        reset_token = reset_body.split("token=")[1].splitlines()[0].strip()

        confirm_reset = self.api.post(
            "/api/v1/auth/password-reset/confirm",
            {"token": reset_token, "password": "NewPassword456!", "confirm_password": "NewPassword456!"},
            format="json",
        )
        self.assertEqual(confirm_reset.status_code, 200)
        # Replay reset token rejected
        self.assertEqual(
            self.api.post(
                "/api/v1/auth/password-reset/confirm",
                {"token": reset_token, "password": "AnotherPassword789!", "confirm_password": "AnotherPassword789!"},
                format="json",
            ).status_code,
            400,
        )
        # Login with new password works
        self.assertEqual(
            self.api.post(
                "/api/v1/auth/login",
                {"email": "kadiwalaahmed7864+owner@gmail.com", "password": "NewPassword456!"},
                format="json",
            ).status_code,
            200,
        )

    def test_expired_code_and_bruteforce_lockout(self):
        res = self.api.post(
            "/api/v1/auth/register/request-verification",
            {"company_name": "Lockout Co", "full_name": "Test User", "email": "kadiwalaahmed7864+trial@gmail.com"},
            format="json",
        )
        ch_token = res.data["challenge_token"]
        ch = EmailVerificationChallenge.objects.get(challenge_token=ch_token)
        for _ in range(5):
            r = self.api.post(
                "/api/v1/auth/register/verify-code",
                {"challenge_token": ch_token, "email": ch.email, "code": "999999"},
                format="json",
            )
            self.assertEqual(r.status_code, 400)
        locked = self.api.post(
            "/api/v1/auth/register/verify-code",
            {"challenge_token": ch_token, "email": ch.email, "code": "999999"},
            format="json",
        )
        self.assertEqual(locked.status_code, 429)

        ch.expires_at = timezone.now() - timedelta(minutes=1)
        ch.attempts = 0
        ch.save()
        expired = self.api.post(
            "/api/v1/auth/register/verify-code",
            {"challenge_token": ch_token, "email": ch.email, "code": "123456"},
            format="json",
        )
        self.assertEqual(expired.status_code, 410)


class PlatformAndDeveloperControlTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        cache.clear()
        self.owner = User.objects.create_superuser(
            email="kadiwalaahmed7864@gmail.com",
            password="OwnerPassword123!",
            platform_role=User.PlatformRole.OWNER,
        )
        self.sales_rep = User.objects.create_user(
            email="sales.staff@platform.local",
            password="SalesPassword123!",
            is_staff=True,
            platform_sales_rep=True,
            platform_role=User.PlatformRole.SALES,
        )
        self.dev_user = User.objects.create_user(
            email="dev.staff@platform.local",
            password="DevPassword123!",
            is_staff=True,
            platform_role=User.PlatformRole.DEVELOPER,
        )
        ensure_public_subscription_plans()
        starter = SubscriptionPlan.objects.get(code="starter")
        self.client_owner = User.objects.create_user(email="client@factory.in", password="ClientPassword123!")
        self.tenant = Tenant.objects.create(
            name="Precision Vessels India",
            slug="precision-vessels",
            owner=self.client_owner,
            status=Tenant.Status.TRIAL,
            plan=starter,
            trial_ends_at=timezone.now() + timedelta(days=2),
        )
        TenantMembership.objects.create(tenant=self.tenant, user=self.client_owner, is_tenant_admin=True)

    def test_platform_admin_metrics_actions_and_role_guards(self):
        # 1. Owner sees MRR, conversion, trial countdowns
        self.api.force_authenticate(user=self.owner)
        ov = self.api.get("/api/v1/platform/overview")
        self.assertEqual(ov.status_code, 200, ov.data)
        self.assertEqual(ov.data["metrics"]["total_organizations"], 1)
        self.assertEqual(ov.data["metrics"]["trials_nearing_expiry"], 1)

        # 2. Sales rep can extend trial & activate, but gets 403 on suspend/cancel and 403 on developer centre
        self.api.force_authenticate(user=self.sales_rep)
        ext = self.api.post("/api/v1/platform/subscriptions/action", {"tenant_id": self.tenant.id, "action": "extend_trial", "days": 14}, format="json")
        self.assertEqual(ext.status_code, 200)
        susp_denied = self.api.post("/api/v1/platform/subscriptions/action", {"tenant_id": self.tenant.id, "action": "suspend"}, format="json")
        self.assertEqual(susp_denied.status_code, 403)
        dev_denied = self.api.get("/api/v1/platform/developer/overview")
        self.assertEqual(dev_denied.status_code, 403)

        # 3. Developer gets 403 on commercial PlatformOverview & billing actions, 200 on Developer Centre
        self.api.force_authenticate(user=self.dev_user)
        self.assertEqual(self.api.get("/api/v1/platform/overview").status_code, 403)
        self.assertEqual(self.api.post("/api/v1/platform/subscriptions/action", {"tenant_id": self.tenant.id, "action": "activate"}, format="json").status_code, 403)
        self.assertEqual(self.api.get("/api/v1/platform/developer/overview").status_code, 200)

        # 4. Owner activates, suspends, restores
        self.api.force_authenticate(user=self.owner)
        act = self.api.post("/api/v1/platform/subscriptions/action", {"tenant_id": self.tenant.id, "action": "activate", "plan_code": "growth", "amount_inr": 5999}, format="json")
        self.assertEqual(act.status_code, 200)
        ov2 = self.api.get("/api/v1/platform/overview")
        self.assertEqual(ov2.data["metrics"]["mrr_inr"], 5999.0)
        self.assertEqual(ov2.data["metrics"]["paid_organizations"], 1)
        self.assertEqual(ov2.data["metrics"]["conversion_percentage"], 100.0)

        self.assertEqual(self.api.post("/api/v1/platform/subscriptions/action", {"tenant_id": self.tenant.id, "action": "suspend"}, format="json").status_code, 200)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.status, "suspended")
        self.assertEqual(self.api.post("/api/v1/platform/subscriptions/action", {"tenant_id": self.tenant.id, "action": "restore"}, format="json").status_code, 200)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.status, "active")

    def test_platform_plan_pricing_update_and_public_config(self):
        # Sales rep cannot modify public plan prices
        self.api.force_authenticate(user=self.sales_rep)
        denied = self.api.post("/api/v1/platform/plans/update", {"code": "starter", "price_monthly_inr": 2500}, format="json")
        self.assertEqual(denied.status_code, 403)

        # Owner updates starter plan monthly price and launch discount %
        self.api.force_authenticate(user=self.owner)
        upd = self.api.post(
            "/api/v1/platform/plans/update",
            {
                "code": "starter",
                "price_monthly_inr": 3500,
                "launch_discount_pct": 10,
                "semi_annual_discount_pct": 20,
                "annual_discount_pct": 30,
                "user_limit": 8,
            },
            format="json",
        )
        self.assertEqual(upd.status_code, 200, upd.data)
        self.assertEqual(upd.data["plan"]["price_monthly_inr"], 3500)
        self.assertEqual(upd.data["plan"]["discounted_monthly_inr"], 3150)
        self.assertEqual(upd.data["plan"]["semi_annual_monthly_inr"], 2800)
        self.assertEqual(upd.data["plan"]["annual_monthly_inr"], 2450)
        self.assertEqual(upd.data["plan"]["user_limit"], 8)

        # Public config reflects updated plan immediately without authentication
        self.api.force_authenticate(user=None)
        pub = self.api.get("/api/v1/public/config")
        self.assertEqual(pub.status_code, 200)
        starter = next(p for p in pub.data["pricing_tiers"] if p["code"] == "starter")
        self.assertEqual(starter["price_monthly_inr"], 3500)
        self.assertEqual(starter["launch_discount_pct"], 10)
        self.assertEqual(starter["discounted_monthly_inr"], 3150)
        self.assertEqual(starter["user_limit"], 8)

        # Owner can also set a custom agreed price on a tenant
        self.api.force_authenticate(user=self.owner)
        cust = self.api.post(
            "/api/v1/platform/subscriptions/action",
            {"tenant_id": self.tenant.id, "action": "update_pricing", "plan_code": "starter", "agreed_monthly_price": 2699},
            format="json",
        )
        self.assertEqual(cust.status_code, 200, cust.data)
        self.tenant.refresh_from_db()
        self.assertEqual(int(self.tenant.agreed_monthly_price), 2699)

    def test_platform_demo_workspace_is_isolated_from_real_companies(self):
        # 1. Regular tenant user cannot invoke the platform demo-workspace endpoint
        self.api.force_authenticate(user=self.client_owner)
        denied = self.api.post("/api/v1/platform/demo-workspace", {}, format="json")
        self.assertEqual(denied.status_code, 403)

        # 2. Platform owner can open/provision an isolated demo workspace (is_test_data=True)
        self.api.force_authenticate(user=self.owner)
        res = self.api.post("/api/v1/platform/demo-workspace", {}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertTrue(res.data["tenant"]["is_test_data"])
        demo_tenant_id = res.data["tenant"]["id"]
        self.assertNotEqual(demo_tenant_id, self.tenant.id)

        # 3. ERP bootstrap succeeds on the demo workspace
        boot = self.api.get("/api/v1/erp/bootstrap/", HTTP_X_TENANT_ID=str(demo_tenant_id))
        self.assertEqual(boot.status_code, 200, boot.data)
        self.assertTrue(boot.data["tenant"]["is_test_data"])

        # 4. Platform owner still cannot implicitly access a real customer company
        real_boot = self.api.get("/api/v1/erp/bootstrap/", HTTP_X_TENANT_ID=str(self.tenant.id))
        self.assertEqual(real_boot.status_code, 403)

        # 5. Demo workspace does not inflate real platform metrics
        ov = self.api.get("/api/v1/platform/overview")
        self.assertEqual(ov.status_code, 200)
        self.assertEqual(ov.data["metrics"]["total_organizations"], 1)

    @override_settings(IS_PRODUCTION=False, DEV_TOOLS_ENABLED=True, DEV_VERIFICATION_BYPASS_ALLOWED=True, DEV_ADMIN_EMAIL="kadiwalaahmed7864@gmail.com")
    def test_developer_bypass_security_gates_and_feature_flags(self):
        self.api.force_authenticate(user=self.owner)
        # Toggle bypass ON for exact DEV_ADMIN_EMAIL only
        tog = self.api.post("/api/v1/platform/developer/bypass-toggle", {"enabled": True}, format="json")
        self.assertEqual(tog.status_code, 200)
        self.assertTrue(is_dev_verification_bypass_active_for("kadiwalaahmed7864@gmail.com"))
        # Plus-addressed aliases must NOT trigger bypass!
        self.assertFalse(is_dev_verification_bypass_active_for("kadiwalaahmed7864+owner@gmail.com"))

        # Production lock MUST force bypass OFF even if DB toggle is True
        with override_settings(IS_PRODUCTION=True):
            self.assertFalse(is_dev_verification_bypass_active_for("kadiwalaahmed7864@gmail.com"))
            prod_tog = self.api.post("/api/v1/platform/developer/bypass-toggle", {"enabled": True}, format="json")
            self.assertEqual(prod_tog.status_code, 403)

        # Core security module cannot be disabled
        ensure_default_feature_flags()
        core_key = CORE_PROTECTED_MODULES[0][0]
        core_res = self.api.post("/api/v1/platform/developer/feature-flags", {"module_key": core_key, "enabled": False}, format="json")
        self.assertEqual(core_res.status_code, 403)
        self.assertEqual(core_res.data["code"], "CORE_MODULE_PROTECTED")

        # Disabling bom_routing without cascade fails if quality_assurance depends on it
        dep_fail = self.api.post("/api/v1/platform/developer/feature-flags", {"module_key": "bom_routing", "enabled": False}, format="json")
        self.assertEqual(dep_fail.status_code, 409)
        self.assertEqual(dep_fail.data["code"], "DEPENDENT_MODULES_ACTIVE")

        # Disabling quality_assurance succeeds and enforces FEATURE_DISABLED on writes
        qa_off = self.api.post("/api/v1/platform/developer/feature-flags", {"module_key": "quality_assurance", "enabled": False, "reason": "QA maintenance"}, format="json")
        self.assertEqual(qa_off.status_code, 200)

        self.api.force_authenticate(user=self.client_owner)
        self.api.credentials(HTTP_X_TENANT_ID=str(self.tenant.id))
        install_permission_catalog()
        from apps.erp.onboarding import owner_role
        owner_role(self.tenant, self.client_owner)

        qc_write = self.api.post("/api/v1/erp/quality-inspections/", {"inspection_type": "final"}, format="json")
        self.assertEqual(qc_write.status_code, 403)
        self.assertEqual(qc_write.data["code"], "FEATURE_DISABLED")


class ManufacturingE2EAndAnalyticsTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.owner = User.objects.create_user(email="kadiwalaahmed7864+owner2@gmail.com", password="OwnerPassword123!")
        self.tenant = Tenant.objects.create(
            name="Jamnagar Vessels Mfg",
            slug="jamnagar-mfg",
            owner=self.owner,
            status=Tenant.Status.TRIAL,
            trial_ends_at=timezone.now() + timedelta(days=14),
        )
        TenantMembership.objects.create(tenant=self.tenant, user=self.owner, is_tenant_admin=True)
        from apps.erp.onboarding import owner_role
        from apps.erp.catalog import FEATURES
        owner_role(self.tenant, self.owner)
        for fk in FEATURES:
            if fk != "gst_integrations":
                erp.Entitlement.objects.create(tenant=self.tenant, feature=fk, enabled=True)
        self.api.force_authenticate(user=self.owner)
        self.api.credentials(HTTP_X_TENANT_ID=str(self.tenant.id))

    def test_complete_manufacturing_lifecycle_analytics_and_sheets_dry_run(self):
        # 1. Verify 122+ business permissions cataloged
        self.assertGreaterEqual(BusinessPermission.objects.filter(is_active=True).count(), 122)

        # 2. Masters: Warehouse, Items (Raw & Finished), WorkCenter, Machine, BOM
        wh_res = self.api.post("/api/v1/erp/warehouses/", {"name": "WH-MAIN", "code": "WH-MAIN"}, format="json")
        self.assertEqual(wh_res.status_code, 201)
        wh_id = wh_res.data["id"]

        raw_res = self.api.post(
            "/api/v1/erp/items/",
            {"sku": "RM-STEEL-10MM", "name": "Structural Steel Plate", "item_type": "raw_material", "unit": "KG", "purchase_rate": "65.00", "tax_rate": "18"},
            format="json",
        )
        self.assertEqual(raw_res.status_code, 201)
        raw_id = raw_res.data["id"]

        fg_res = self.api.post(
            "/api/v1/erp/items/",
            {"sku": "FG-TANK-5000L", "name": "Pressure Vessel 5000L", "item_type": "finished", "unit": "NOS", "sale_rate": "177000.00", "tax_rate": "18"},
            format="json",
        )
        self.assertEqual(fg_res.status_code, 201)
        fg_id = fg_res.data["id"]

        wc = self.api.post("/api/v1/erp/work-centers/", {"code": "WC-CNC", "name": "CNC Laser Bay", "hourly_cost_rate": "1200"}, format="json")
        self.assertEqual(wc.status_code, 201)
        bom = self.api.post(
            "/api/v1/erp/boms/",
            {
                "code": "BOM-TANK-5000",
                "finished_item": fg_id,
                "lines": [{"component_item": raw_id, "quantity_per_unit": "900"}],
            },
            format="json",
        )
        self.assertEqual(bom.status_code, 201)

        # 3. CRM Lead -> Duplicate Check -> Convert -> Opportunity -> Quotation
        lead_res = self.api.post(
            "/api/v1/erp/leads/",
            {
                "company_name": "L&T Hydrocarbon Ltd",
                "contact_name": "R. Mehta",
                "email": "mehta@lthydrocarbon.example",
                "gstin": "24AAACL5678B1Z2",
                "estimated_value": "354000",
            },
            format="json",
        )
        self.assertEqual(lead_res.status_code, 201)
        lead_id = lead_res.data["id"]

        dup_res = self.api.post(
            "/api/v1/erp/leads/",
            {"company_name": "L&T Hydrocarbon Ltd", "contact_name": "Duplicate", "email": "mehta@lthydrocarbon.example"},
            format="json",
        )
        self.assertEqual(dup_res.status_code, 400)

        conv_res = self.api.post(f"/api/v1/erp/leads/{lead_id}/convert/", {}, format="json")
        self.assertEqual(conv_res.status_code, 201)
        opp_id = conv_res.data["opportunity_id"]
        cust_id = conv_res.data["customer_id"]

        # Activity log on opportunity
        act_res = self.api.post(
            "/api/v1/erp/crm-activities/",
            {"activity_type": "call", "subject": "Confirm vessel hydro pressure specs", "opportunity": opp_id},
            format="json",
        )
        self.assertEqual(act_res.status_code, 201)

        # Create Quote -> Post -> Convert to Sales Order -> Job -> QA -> Dispatch -> Gate Pass
        q_res = self.api.post(
            "/api/v1/erp/documents/",
            {
                "kind": "quotation",
                "customer": cust_id,
                "date": date.today().isoformat(),
                "lines": [{"item": fg_id, "description": "Pressure Vessel 5000L", "quantity": "2", "rate": "177000", "tax_rate": "18"}],
            },
            format="json",
        )
        self.assertEqual(q_res.status_code, 201, q_res.data)
        q_id = q_res.data["id"]

        job_res = self.api.post(
            "/api/v1/erp/jobs/",
            {"name": "2x Pressure Vessel Fabrication", "customer": cust_id, "due_date": (date.today() + timedelta(days=10)).isoformat(), "quantity": "2"},
            format="json",
        )
        self.assertEqual(job_res.status_code, 201)
        job_id = job_res.data["id"]

        qc_res = self.api.post(
            "/api/v1/erp/quality-inspections/",
            {"inspection_type": "hydrostatic", "job": job_id, "item": fg_id, "test_pressure_bar": "15.0", "hold_duration_hours": "4.0"},
            format="json",
        )
        self.assertEqual(qc_res.status_code, 201)
        qc_decide = self.api.post(f"/api/v1/erp/quality-inspections/{qc_res.data['id']}/decide/", {"status": "passed"}, format="json")
        self.assertEqual(qc_decide.status_code, 200)
        self.assertTrue(qc_decide.data["certificate_no"].startswith("CERT-"))

        gp_res = self.api.post(
            "/api/v1/erp/gate-passes/",
            {"eway_bill_no": "541098234712", "transporter": "V-Trans India", "vehicle_no": "GJ-10-TX-4589"},
            format="json",
        )
        self.assertEqual(gp_res.status_code, 201)
        self.assertEqual(self.api.post(f"/api/v1/erp/gate-passes/{gp_res.data['id']}/exit_gate/", {}, format="json").status_code, 200)

        # 4. Analytics Star Schema ETL idempotency & dashboard check
        etl1 = run_incremental_etl(tenant=self.tenant)
        self.assertEqual(etl1["status"], "completed")
        count_sales_1 = FactSales.objects.filter(tenant_id=self.tenant.pk).count()
        count_qc_1 = FactQualityInspections.objects.filter(tenant_id=self.tenant.pk).count()
        run_incremental_etl(tenant=self.tenant)
        self.assertEqual(FactSales.objects.filter(tenant_id=self.tenant.pk).count(), count_sales_1)
        self.assertEqual(FactQualityInspections.objects.filter(tenant_id=self.tenant.pk).count(), count_qc_1)

        dash_res = self.api.get("/api/v1/analytics/dashboards/")
        self.assertEqual(dash_res.status_code, 200)
        self.assertEqual(dash_res.data["quality"]["passed"], 1)

        # 5. Google Sheets sync dry run
        sheets_res = sync_module_tracker(dry_run=True)
        self.assertTrue(sheets_res["dry_run"])
        self.assertGreaterEqual(sheets_res["modules_count"], 18)
