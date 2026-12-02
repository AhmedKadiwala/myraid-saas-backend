"""Analytics Warehouse Dashboard & ETL Trigger APIs (100% genuine data, tenant isolated)."""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Count, F, Q, Sum
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.feature_flags import require_module_flag
from apps.erp import models as erp
from apps.erp.security import context, require_feature, scope
from . import models as dw
from .etl import run_incremental_etl


class AnalyticsDashboardView(APIView):
    """GET /api/v1/analytics/dashboards/ — Multi-domain KPIs backed by the star schema."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        tenant = context(request)
        require_feature(tenant, "basic")
        require_module_flag("analytics_warehouse", tenant=tenant, is_write=False)
        scope(request, "analytics.view")

        # Auto-refresh ETL for this tenant if no sync state exists yet
        if not dw.EtlSyncState.objects.filter(pipeline_name="erp_star_schema_full").exists():
            run_incremental_etl(tenant=tenant)

        t_id = tenant.pk
        today = timezone.localdate()

        sales_inv = dw.FactSales.objects.filter(tenant_id=t_id, document_kind="invoice").aggregate(
            taxable=Sum("taxable_amount"), tax=Sum("tax_amount"), gross=Sum("gross_amount"), qty=Sum("quantity")
        )
        sales_orders = dw.FactSales.objects.filter(tenant_id=t_id, document_kind="sales_order").aggregate(
            gross=Sum("gross_amount"), orders=Count("document_id", distinct=True)
        )
        purchases = dw.FactPurchase.objects.filter(tenant_id=t_id, document_kind__in=("purchase_order", "supplier_bill")).aggregate(
            taxable=Sum("taxable_amount"), tax=Sum("tax_amount"), gross=Sum("gross_amount")
        )
        inv_latest = dw.FactInventorySnapshot.objects.filter(tenant_id=t_id).order_by("-date_dim_id").first()
        inv_agg = {"total_on_hand": 0.0, "total_reserved": 0.0, "total_value": 0.0}
        if inv_latest:
            agg = dw.FactInventorySnapshot.objects.filter(tenant_id=t_id, date_dim_id=inv_latest.date_dim_id).aggregate(
                oh=Sum("on_hand_qty"), res=Sum("reserved_qty"), val=Sum("stock_value")
            )
            inv_agg = {
                "total_on_hand": float(agg["oh"] or 0),
                "total_reserved": float(agg["res"] or 0),
                "total_value": float(agg["val"] or 0),
            }

        # Inventory ageing buckets from StockMovement receipts/inward dates
        ageing = {"0_30_days": 0, "31_60_days": 0, "61_90_days": 0, "90_plus_days": 0}
        for bal in erp.StockBalance.objects.filter(tenant=tenant, bucket="available", on_hand__gt=0):
            last_in = erp.StockMovement.objects.filter(tenant=tenant, item=bal.item, warehouse=bal.warehouse, quantity__gt=0).order_by("-date").first()
            days_old = (today - last_in.date).days if last_in else 0
            if days_old <= 30:
                ageing["0_30_days"] += 1
            elif days_old <= 60:
                ageing["31_60_days"] += 1
            elif days_old <= 90:
                ageing["61_90_days"] += 1
            else:
                ageing["90_plus_days"] += 1

        prod_ops = dw.FactProductionOperations.objects.filter(tenant_id=t_id).aggregate(
            planned=Sum("planned_qty"),
            completed=Sum("completed_qty"),
            rejected=Sum("rejected_qty"),
            rework=Sum("rework_qty"),
            delayed_ops=Count("id", filter=Q(is_overdue=True)),
        )
        qc_summary = {
            "total": dw.FactQualityInspections.objects.filter(tenant_id=t_id).count(),
            "passed": dw.FactQualityInspections.objects.filter(tenant_id=t_id, quality_status_dim__status_code="passed").count(),
            "failed_or_rework": dw.FactQualityInspections.objects.filter(tenant_id=t_id, quality_status_dim__status_code__in=("failed", "rework")).count(),
            "ncr_count": dw.FactQualityInspections.objects.filter(tenant_id=t_id, ncr_raised=True).count(),
        }
        dispatch_agg = dw.FactDispatch.objects.filter(tenant_id=t_id).aggregate(
            total_lines=Count("id"), total_qty=Sum("quantity"), total_value=Sum("gross_amount")
        )
        labor_agg = dw.FactLaborTime.objects.filter(tenant_id=t_id).aggregate(
            total_logs=Count("id"),
            present_days=Count("id", filter=Q(attendance_status="present")),
            overtime_hours=Sum("overtime_hours"),
        )
        payroll_agg = dw.FactPayroll.objects.filter(tenant_id=t_id).aggregate(
            gross=Sum("gross_pay"), deductions=Sum("deductions"), net=Sum("net_pay")
        )
        job_cost_agg = dw.FactJobCosting.objects.filter(tenant_id=t_id).aggregate(
            revenue=Sum("sale_value"),
            material=Sum("material_cost"),
            direct_exp=Sum("direct_expense_cost"),
            gross_profit=Sum("gross_profit"),
        )
        payments_in = dw.FactPayments.objects.filter(tenant_id=t_id, direction="receipt").aggregate(v=Sum("amount"))["v"] or 0
        payments_out = dw.FactPayments.objects.filter(tenant_id=t_id, direction="payment").aggregate(v=Sum("amount"))["v"] or 0

        sync_state = dw.EtlSyncState.objects.filter(pipeline_name="erp_star_schema_full").first()
        output_gst = float(sales_inv["tax"] or 0)
        input_gst = float(purchases["tax"] or 0)

        return Response({
            "data_freshness": {
                "last_synced_at": sync_state.last_synced_at if sync_state else None,
                "status": sync_state.status if sync_state else "not_run",
                "rows_processed": sync_state.rows_processed if sync_state else 0,
            },
            "sales_performance": {
                "invoiced_revenue_inr": float(sales_inv["taxable"] or 0),
                "invoiced_gross_inr": float(sales_inv["gross"] or 0),
                "sales_orders_value_inr": float(sales_orders["gross"] or 0),
                "sales_orders_count": int(sales_orders["orders"] or 0),
            },
            "procurement_performance": {
                "purchase_spend_inr": float(purchases["gross"] or 0),
                "input_tax_credit_inr": input_gst,
            },
            "inventory": {**inv_agg, "ageing_buckets": ageing},
            "manufacturing": {
                "planned_qty": float(prod_ops["planned"] or 0),
                "completed_qty": float(prod_ops["completed"] or 0),
                "rejected_qty": float(prod_ops["rejected"] or 0),
                "rework_qty": float(prod_ops["rework"] or 0),
                "delayed_operations": int(prod_ops["delayed_ops"] or 0),
            },
            "quality": qc_summary,
            "dispatch": {
                "dispatch_lines": int(dispatch_agg["total_lines"] or 0),
                "dispatched_qty": float(dispatch_agg["total_qty"] or 0),
                "dispatched_value_inr": float(dispatch_agg["total_value"] or 0),
            },
            "labor_and_payroll": {
                "attendance_records": int(labor_agg["total_logs"] or 0),
                "present_days": int(labor_agg["present_days"] or 0),
                "overtime_hours": float(labor_agg["overtime_hours"] or 0),
                "payroll_gross_inr": float(payroll_agg["gross"] or 0),
                "payroll_deductions_inr": float(payroll_agg["deductions"] or 0),
                "payroll_net_inr": float(payroll_agg["net"] or 0),
            },
            "job_costing_and_profitability": {
                "job_sale_value_inr": float(job_cost_agg["revenue"] or 0),
                "material_cost_inr": float(job_cost_agg["material"] or 0),
                "direct_expense_inr": float(job_cost_agg["direct_exp"] or 0),
                "gross_profit_inr": float(job_cost_agg["gross_profit"] or 0),
            },
            "gst_summary": {
                "output_gst_inr": output_gst,
                "input_tax_credit_inr": input_gst,
                "net_gst_payable_inr": max(0.0, round(output_gst - input_gst, 2)),
            },
            "cash_flow": {
                "customer_receipts_inr": float(payments_in),
                "supplier_payments_inr": float(payments_out),
            },
        })


class AnalyticsEtlRunView(APIView):
    """POST /api/v1/analytics/etl/run/ — Trigger incremental star-schema refresh for current tenant."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        tenant = context(request)
        require_module_flag("analytics_warehouse", tenant=tenant, is_write=True)
        scope(request, "analytics.etl")
        result = run_incremental_etl(tenant=tenant)
        return Response(result)
