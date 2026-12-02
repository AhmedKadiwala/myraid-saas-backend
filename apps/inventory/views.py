import orjson
from django.db import transaction
from django.db.models import F
from django.http import HttpResponse
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated

from apps.core.services import has_business_permission, resolve_tenant
from .models import InventoryItem, ScanLedgerEntry


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def fast_inventory_snapshot(request):
    """
    Ultra-fast tenant-isolated read path streaming raw dicts via Rust orjson.
    """
    tenant = resolve_tenant(request, required=True)
    if not has_business_permission(request.user, tenant, "stock.view"):
        return HttpResponse(b'{"message":"Permission denied."}', status=403, content_type="application/json")

    warehouse_id = request.GET.get("warehouse_id")
    queryset = (
        InventoryItem.objects
        .filter(tenant=tenant, warehouse_id=warehouse_id, is_active=True)
        .values("id", "sku", "bin_location", "qty_on_hand", "updated_at")[:500]
    )
    payload = orjson.dumps({"items": list(queryset)})
    return HttpResponse(payload, content_type="application/json")


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def batch_barcode_scan_ingest(request):
    """
    Tenant-isolated group-commit write endpoint for up to 256 warehouse scans.
    """
    tenant = resolve_tenant(request, required=True)
    if not has_business_permission(request.user, tenant, "stock.inward"):
        return HttpResponse(b'{"message":"Permission denied."}', status=403, content_type="application/json")

    try:
        body = orjson.loads(request.body)
    except Exception:
        return HttpResponse(
            b'{"error":"invalid_json"}',
            status=400,
            content_type="application/json",
        )

    scans = body.get("items", [])
    if not scans:
        return HttpResponse(b'{"processed":0}', content_type="application/json")

    qty_deltas = {}
    ledger_rows = []
    for s in scans:
        sku = s.get("barcode", "")
        if not sku:
            continue
        delta = int(s.get("qty_delta", 1))
        qty_deltas[sku] = qty_deltas.get(sku, 0) + delta
        ledger_rows.append(
            ScanLedgerEntry(
                tenant=tenant,
                sku=sku,
                location_id=s.get("locationId", ""),
                qty_delta=delta,
                client_timestamp=int(s.get("timestamp", 0)),
            )
        )

    with transaction.atomic():
        ScanLedgerEntry.objects.bulk_create(ledger_rows, batch_size=256)
        for sku in sorted(qty_deltas.keys()):
            InventoryItem.objects.filter(tenant=tenant, sku=sku).update(
                qty_on_hand=F("qty_on_hand") + qty_deltas[sku]
            )

    return HttpResponse(
        orjson.dumps({"processed": len(scans), "unique_skus": len(qty_deltas)}),
        content_type="application/json",
    )
