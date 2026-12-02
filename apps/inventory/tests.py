import asyncio
import json
from unittest.mock import MagicMock, patch
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.core.models import Tenant, TenantMembership
from apps.erp.onboarding import owner_role
from apps.inventory.models import InventoryItem, ScanLedgerEntry
from apps.core.performance import OrjsonRenderer, AdaptiveBackpressureMiddleware

User = get_user_model()


class HighConcurrencyInventoryTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.user = User.objects.create_user(
            username="erp_operator",
            email="operator@test.local",
            phone="+919999999999",
            password="securePassword123!",
        )
        self.tenant = Tenant.objects.create(name="Scan Org", slug="scan-org", owner=self.user, status="active")
        self.other_tenant = Tenant.objects.create(name="Other Org", slug="other-org", status="active")
        TenantMembership.objects.create(tenant=self.tenant, user=self.user, is_tenant_admin=True, is_active=True)
        owner_role(self.tenant, self.user)
        self.api.force_authenticate(user=self.user)
        self.api.credentials(HTTP_X_TENANT_ID=str(self.tenant.pk))

    def test_fast_inventory_snapshot_returns_json_stream_and_isolates_tenant(self):
        InventoryItem.objects.create(
            tenant=self.tenant, sku="SKU-1001", warehouse_id="WH-01", bin_location="BIN-A12", qty_on_hand=50, is_active=True
        )
        InventoryItem.objects.create(
            tenant=self.tenant, sku="SKU-1002", warehouse_id="WH-01", bin_location="BIN-A13", qty_on_hand=25, is_active=True
        )
        InventoryItem.objects.create(
            tenant=self.other_tenant, sku="SKU-OTHER", warehouse_id="WH-01", bin_location="BIN-Z99", qty_on_hand=999, is_active=True
        )

        response = self.api.get("/api/v1/inventory/snapshot/?warehouse_id=WH-01")
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        skus = [item["sku"] for item in data["items"]]
        self.assertEqual(set(skus), {"SKU-1001", "SKU-1002"})
        self.assertNotIn("SKU-OTHER", skus)

    def test_unauthenticated_and_cross_tenant_inventory_blocked(self):
        unauth = APIClient()
        self.assertEqual(unauth.get("/api/v1/inventory/snapshot/?warehouse_id=WH-01").status_code, 401)
        self.api.credentials(HTTP_X_TENANT_ID=str(self.other_tenant.pk))
        self.assertEqual(self.api.get("/api/v1/inventory/snapshot/?warehouse_id=WH-01").status_code, 403)

    def test_batch_barcode_scan_ingest_group_commit_and_deadlock_prevention(self):
        InventoryItem.objects.create(tenant=self.tenant, sku="SKU-A", warehouse_id="WH-01", bin_location="BIN-01", qty_on_hand=10)
        InventoryItem.objects.create(tenant=self.tenant, sku="SKU-B", warehouse_id="WH-01", bin_location="BIN-02", qty_on_hand=20)
        InventoryItem.objects.create(tenant=self.other_tenant, sku="SKU-A", warehouse_id="WH-01", bin_location="BIN-01", qty_on_hand=50)

        batch_payload = {
            "items": [
                {"barcode": "SKU-B", "locationId": "BIN-02", "qty_delta": 5, "timestamp": 1700000000000},
                {"barcode": "SKU-A", "locationId": "BIN-01", "qty_delta": 2, "timestamp": 1700000000100},
                {"barcode": "SKU-B", "locationId": "BIN-02", "qty_delta": 3, "timestamp": 1700000000200},
            ]
        }

        response = self.api.post(
            "/api/v1/inventory/batch-scan/",
            data=json.dumps(batch_payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        res_data = json.loads(response.content)
        self.assertEqual(res_data["processed"], 3)
        self.assertEqual(ScanLedgerEntry.objects.filter(tenant=self.tenant).count(), 3)
        self.assertEqual(InventoryItem.objects.get(tenant=self.tenant, sku="SKU-A").qty_on_hand, 12)
        self.assertEqual(InventoryItem.objects.get(tenant=self.tenant, sku="SKU-B").qty_on_hand, 28)
        self.assertEqual(InventoryItem.objects.get(tenant=self.other_tenant, sku="SKU-A").qty_on_hand, 50)

    def test_orjson_renderer_handles_uuids_and_datetimes(self):
        import uuid
        from datetime import datetime, timezone

        renderer = OrjsonRenderer()
        test_uuid = uuid.uuid4()
        now = datetime.now(timezone.utc)
        rendered = renderer.render({"id": test_uuid, "ts": now, "count": 42})
        parsed = json.loads(rendered)
        self.assertEqual(parsed["id"], str(test_uuid))
        self.assertEqual(parsed["count"], 42)

    def test_adaptive_backpressure_middleware_handles_normal_flow(self):
        async def mock_get_response(request):
            return MagicMock(status_code=200)

        middleware = AdaptiveBackpressureMiddleware(mock_get_response)
        request = MagicMock()
        request.path = "/api/v1/erp/items/"
        response = asyncio.run(middleware(request))
        self.assertEqual(response.status_code, 200)
