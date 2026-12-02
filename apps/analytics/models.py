"""Dedicated Analytics Star Schema (14 Dimensions, 10 Facts, ETL Freshness).

Tables reside in the dedicated PostgreSQL `analytics` schema when running on PostgreSQL,
and use isolated `analytics_*` table names on SQLite for local development/testing.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


def _dw_table(name: str) -> str:
    return f"analytics_{name}"


# ===========================================================================
# DIMENSION TABLES (Surrogate PKs, tenant isolation, SCD Type 2 support)
# ===========================================================================


class DimDate(models.Model):
    date_key = models.IntegerField(primary_key=True)  # YYYYMMDD
    full_date = models.DateField(unique=True)
    year = models.PositiveSmallIntegerField()
    quarter = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    month_name = models.CharField(max_length=12)
    week_of_year = models.PositiveSmallIntegerField()
    day_of_week = models.PositiveSmallIntegerField()
    is_weekend = models.BooleanField(default=False)
    fiscal_year_india = models.CharField(max_length=12)  # e.g. FY2026-27

    class Meta:
        db_table = _dw_table("dim_date")


class DimOrganization(models.Model):
    tenant_id = models.IntegerField(db_index=True)
    name = models.CharField(max_length=200)
    slug = models.CharField(max_length=100)
    status = models.CharField(max_length=30)
    plan_code = models.CharField(max_length=50, blank=True, default="")
    effective_from = models.DateTimeField(default=timezone.now)
    effective_to = models.DateTimeField(null=True, blank=True)
    is_current = models.BooleanField(default=True, db_index=True)

    class Meta:
        db_table = _dw_table("dim_organization")


class DimBranch(models.Model):
    tenant_id = models.IntegerField(db_index=True)
    branch_id = models.IntegerField(db_index=True)
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=50)

    class Meta:
        db_table = _dw_table("dim_branch")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "branch_id"], name="dw_dim_branch_nk")]


class DimCustomer(models.Model):
    tenant_id = models.IntegerField(db_index=True)
    company_id = models.IntegerField(db_index=True)
    name = models.CharField(max_length=200)
    gstin = models.CharField(max_length=30, blank=True, default="")
    effective_from = models.DateTimeField(default=timezone.now)
    is_current = models.BooleanField(default=True)

    class Meta:
        db_table = _dw_table("dim_customer")


class DimSupplier(models.Model):
    tenant_id = models.IntegerField(db_index=True)
    supplier_id = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=200)
    gstin = models.CharField(max_length=30, blank=True, default="")

    class Meta:
        db_table = _dw_table("dim_supplier")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "supplier_id"], name="dw_dim_supplier_nk")]


class DimItem(models.Model):
    tenant_id = models.IntegerField(db_index=True)
    item_id = models.CharField(max_length=64, db_index=True)
    sku = models.CharField(max_length=100)
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=40)
    unit = models.CharField(max_length=20)
    hsn_sac = models.CharField(max_length=30, blank=True, default="")
    effective_from = models.DateTimeField(default=timezone.now)
    is_current = models.BooleanField(default=True)

    class Meta:
        db_table = _dw_table("dim_item")


class DimWarehouse(models.Model):
    tenant_id = models.IntegerField(db_index=True)
    warehouse_id = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=50)

    class Meta:
        db_table = _dw_table("dim_warehouse")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "warehouse_id"], name="dw_dim_wh_nk")]


class DimEmployee(models.Model):
    tenant_id = models.IntegerField(db_index=True)
    employee_id = models.CharField(max_length=64, db_index=True)
    emp_code = models.CharField(max_length=50)
    full_name = models.CharField(max_length=200)
    department_name = models.CharField(max_length=100, blank=True, default="")
    designation = models.CharField(max_length=100, blank=True, default="")
    is_current = models.BooleanField(default=True)

    class Meta:
        db_table = _dw_table("dim_employee")


class DimMachine(models.Model):
    tenant_id = models.IntegerField(db_index=True)
    machine_id = models.CharField(max_length=64, db_index=True)
    code = models.CharField(max_length=50)
    name = models.CharField(max_length=150)

    class Meta:
        db_table = _dw_table("dim_machine")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "machine_id"], name="dw_dim_machine_nk")]


class DimWorkCenter(models.Model):
    tenant_id = models.IntegerField(db_index=True)
    work_center_id = models.CharField(max_length=64, db_index=True)
    code = models.CharField(max_length=50)
    name = models.CharField(max_length=150)

    class Meta:
        db_table = _dw_table("dim_work_center")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "work_center_id"], name="dw_dim_wc_nk")]


class DimProductionStage(models.Model):
    tenant_id = models.IntegerField(db_index=True)
    stage_name = models.CharField(max_length=120)

    class Meta:
        db_table = _dw_table("dim_production_stage")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "stage_name"], name="dw_dim_stage_nk")]


class DimQualityStatus(models.Model):
    status_code = models.CharField(max_length=30, unique=True)
    label = models.CharField(max_length=60)

    class Meta:
        db_table = _dw_table("dim_quality_status")


class DimDocumentStatus(models.Model):
    doc_kind = models.CharField(max_length=30)
    status_code = models.CharField(max_length=30)
    label = models.CharField(max_length=60)

    class Meta:
        db_table = _dw_table("dim_document_status")
        constraints = [models.UniqueConstraint(fields=["doc_kind", "status_code"], name="dw_dim_doc_status_nk")]


class DimCostCenter(models.Model):
    tenant_id = models.IntegerField(db_index=True)
    cost_center_id = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=50)

    class Meta:
        db_table = _dw_table("dim_cost_center")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "cost_center_id"], name="dw_dim_cc_nk")]


# ===========================================================================
# FACT TABLES (Explicit single grain per fact table, tenant isolated)
# ===========================================================================


class FactSales(models.Model):
    """Grain: One row per sales document line (quotation / sales_order / invoice)."""

    tenant_id = models.IntegerField(db_index=True)
    source_line_id = models.CharField(max_length=64, db_index=True)
    document_id = models.CharField(max_length=64)
    document_number = models.CharField(max_length=60)
    document_kind = models.CharField(max_length=30)
    date_dim = models.ForeignKey(DimDate, on_delete=models.PROTECT)
    branch_dim = models.ForeignKey(DimBranch, on_delete=models.PROTECT, null=True, blank=True)
    customer_dim = models.ForeignKey(DimCustomer, on_delete=models.PROTECT, null=True, blank=True)
    item_dim = models.ForeignKey(DimItem, on_delete=models.PROTECT, null=True, blank=True)
    status_dim = models.ForeignKey(DimDocumentStatus, on_delete=models.PROTECT, null=True, blank=True)
    quantity = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    taxable_amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    gross_amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)

    class Meta:
        db_table = _dw_table("fact_sales")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "source_line_id"], name="dw_fact_sales_grain")]


class FactPurchase(models.Model):
    """Grain: One row per purchase document line (requisition / purchase_order / goods_receipt / supplier_bill)."""

    tenant_id = models.IntegerField(db_index=True)
    source_line_id = models.CharField(max_length=64, db_index=True)
    document_id = models.CharField(max_length=64)
    document_number = models.CharField(max_length=60)
    document_kind = models.CharField(max_length=30)
    date_dim = models.ForeignKey(DimDate, on_delete=models.PROTECT)
    supplier_dim = models.ForeignKey(DimSupplier, on_delete=models.PROTECT, null=True, blank=True)
    item_dim = models.ForeignKey(DimItem, on_delete=models.PROTECT, null=True, blank=True)
    status_dim = models.ForeignKey(DimDocumentStatus, on_delete=models.PROTECT, null=True, blank=True)
    quantity = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    taxable_amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    gross_amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)

    class Meta:
        db_table = _dw_table("fact_purchase")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "source_line_id"], name="dw_fact_purchase_grain")]


class FactPayments(models.Model):
    """Grain: One row per posted payment receipt or supplier payout."""

    tenant_id = models.IntegerField(db_index=True)
    payment_id = models.CharField(max_length=64, db_index=True)
    direction = models.CharField(max_length=16)
    mode = models.CharField(max_length=30)
    date_dim = models.ForeignKey(DimDate, on_delete=models.PROTECT)
    customer_dim = models.ForeignKey(DimCustomer, on_delete=models.PROTECT, null=True, blank=True)
    supplier_dim = models.ForeignKey(DimSupplier, on_delete=models.PROTECT, null=True, blank=True)
    amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)

    class Meta:
        db_table = _dw_table("fact_payments")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "payment_id"], name="dw_fact_payment_grain")]


class FactInventorySnapshot(models.Model):
    """Grain: One row per snapshot_date, organization (tenant), warehouse, and item."""

    tenant_id = models.IntegerField(db_index=True)
    date_dim = models.ForeignKey(DimDate, on_delete=models.PROTECT)
    warehouse_dim = models.ForeignKey(DimWarehouse, on_delete=models.PROTECT)
    item_dim = models.ForeignKey(DimItem, on_delete=models.PROTECT)
    on_hand_qty = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    reserved_qty = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    stock_value = models.DecimalField(max_digits=20, decimal_places=2, default=0)

    class Meta:
        db_table = _dw_table("fact_inventory_snapshot")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant_id", "date_dim", "warehouse_dim", "item_dim"],
                name="dw_fact_inv_snap_grain",
            )
        ]


class FactProductionOperations(models.Model):
    """Grain: One row per production job operation/stage."""

    tenant_id = models.IntegerField(db_index=True)
    stage_id = models.CharField(max_length=64, db_index=True)
    job_id = models.CharField(max_length=64)
    job_number = models.CharField(max_length=50)
    date_dim = models.ForeignKey(DimDate, on_delete=models.PROTECT)
    stage_dim = models.ForeignKey(DimProductionStage, on_delete=models.PROTECT)
    work_center_dim = models.ForeignKey(DimWorkCenter, on_delete=models.PROTECT, null=True, blank=True)
    machine_dim = models.ForeignKey(DimMachine, on_delete=models.PROTECT, null=True, blank=True)
    stage_status = models.CharField(max_length=30)
    planned_qty = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    completed_qty = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    rejected_qty = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    rework_qty = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    is_overdue = models.BooleanField(default=False)

    class Meta:
        db_table = _dw_table("fact_production_operations")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "stage_id"], name="dw_fact_prod_op_grain")]


class FactQualityInspections(models.Model):
    """Grain: One row per quality inspection."""

    tenant_id = models.IntegerField(db_index=True)
    inspection_id = models.CharField(max_length=64, db_index=True)
    inspection_type = models.CharField(max_length=30)
    date_dim = models.ForeignKey(DimDate, on_delete=models.PROTECT)
    item_dim = models.ForeignKey(DimItem, on_delete=models.PROTECT, null=True, blank=True)
    quality_status_dim = models.ForeignKey(DimQualityStatus, on_delete=models.PROTECT)
    ncr_raised = models.BooleanField(default=False)

    class Meta:
        db_table = _dw_table("fact_quality_inspections")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "inspection_id"], name="dw_fact_qc_grain")]


class FactDispatch(models.Model):
    """Grain: One row per dispatch line."""

    tenant_id = models.IntegerField(db_index=True)
    source_line_id = models.CharField(max_length=64, db_index=True)
    dispatch_number = models.CharField(max_length=60)
    date_dim = models.ForeignKey(DimDate, on_delete=models.PROTECT)
    customer_dim = models.ForeignKey(DimCustomer, on_delete=models.PROTECT, null=True, blank=True)
    item_dim = models.ForeignKey(DimItem, on_delete=models.PROTECT, null=True, blank=True)
    delivery_status = models.CharField(max_length=30)
    quantity = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    gross_amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)

    class Meta:
        db_table = _dw_table("fact_dispatch")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "source_line_id"], name="dw_fact_dispatch_grain")]


class FactLaborTime(models.Model):
    """Grain: One row per employee attendance/shift day."""

    tenant_id = models.IntegerField(db_index=True)
    attendance_id = models.CharField(max_length=64, db_index=True)
    date_dim = models.ForeignKey(DimDate, on_delete=models.PROTECT)
    employee_dim = models.ForeignKey(DimEmployee, on_delete=models.PROTECT)
    attendance_status = models.CharField(max_length=24)
    overtime_hours = models.DecimalField(max_digits=8, decimal_places=2, default=0)

    class Meta:
        db_table = _dw_table("fact_labor_time")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "attendance_id"], name="dw_fact_labor_grain")]


class FactPayroll(models.Model):
    """Grain: One row per employee payroll run result."""

    tenant_id = models.IntegerField(db_index=True)
    payroll_result_id = models.CharField(max_length=64, db_index=True)
    date_dim = models.ForeignKey(DimDate, on_delete=models.PROTECT)
    employee_dim = models.ForeignKey(DimEmployee, on_delete=models.PROTECT)
    run_status = models.CharField(max_length=24)
    gross_pay = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    deductions = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    net_pay = models.DecimalField(max_digits=20, decimal_places=2, default=0)

    class Meta:
        db_table = _dw_table("fact_payroll")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "payroll_result_id"], name="dw_fact_payroll_grain")]


class FactJobCosting(models.Model):
    """Grain: One row per production job."""

    tenant_id = models.IntegerField(db_index=True)
    job_id = models.CharField(max_length=64, db_index=True)
    job_number = models.CharField(max_length=50)
    date_dim = models.ForeignKey(DimDate, on_delete=models.PROTECT)
    customer_dim = models.ForeignKey(DimCustomer, on_delete=models.PROTECT, null=True, blank=True)
    cost_center_dim = models.ForeignKey(DimCostCenter, on_delete=models.PROTECT, null=True, blank=True)
    sale_value = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    material_cost = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    direct_expense_cost = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    gross_profit = models.DecimalField(max_digits=20, decimal_places=2, default=0)

    class Meta:
        db_table = _dw_table("fact_job_costing")
        constraints = [models.UniqueConstraint(fields=["tenant_id", "job_id"], name="dw_fact_job_cost_grain")]


# ===========================================================================
# ETL WATERMARK & FRESHNESS TRACKING
# ===========================================================================


class EtlSyncState(models.Model):
    pipeline_name = models.CharField(max_length=80, unique=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    watermark_ts = models.DateTimeField(null=True, blank=True)
    rows_processed = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=24, default="idle")

    class Meta:
        db_table = _dw_table("etl_sync_state")


class EtlRunLog(models.Model):
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    tenant_id = models.IntegerField(null=True, blank=True)
    rows_upserted = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=24, default="running")
    message = models.TextField(blank=True, default="")

    class Meta:
        db_table = _dw_table("etl_run_log")
