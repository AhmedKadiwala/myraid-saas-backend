"""Incremental Star-Schema ETL from operational ERP tables to the Analytics schema."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.core.models import Branch, Company, Tenant
from apps.erp import models as erp
from . import models as dw


def _fiscal_year_india(d: date) -> str:
    start_year = d.year if d.month >= 4 else d.year - 1
    end_short = str(start_year + 1)[-2:]
    return f"FY{start_year}-{end_short}"


def get_or_create_date_dim(d: date) -> dw.DimDate:
    key = int(d.strftime("%Y%m%d"))
    obj, _ = dw.DimDate.objects.get_or_create(
        date_key=key,
        defaults={
            "full_date": d,
            "year": d.year,
            "quarter": ((d.month - 1) // 3) + 1,
            "month": d.month,
            "month_name": d.strftime("%b"),
            "week_of_year": d.isocalendar().week,
            "day_of_week": d.isoweekday(),
            "is_weekend": d.isoweekday() >= 6,
            "fiscal_year_india": _fiscal_year_india(d),
        },
    )
    return obj


def _doc_status_dim(kind: str, status_code: str) -> dw.DimDocumentStatus:
    obj, _ = dw.DimDocumentStatus.objects.get_or_create(
        doc_kind=kind,
        status_code=status_code or "draft",
        defaults={"label": (status_code or "draft").replace("_", " ").title()},
    )
    return obj


def _qc_status_dim(status_code: str) -> dw.DimQualityStatus:
    obj, _ = dw.DimQualityStatus.objects.get_or_create(
        status_code=status_code or "pending",
        defaults={"label": (status_code or "pending").title()},
    )
    return obj


@transaction.atomic
def run_incremental_etl(tenant: Tenant | None = None) -> dict:
    """Populate/refresh star-schema dimensions and facts with zero duplicate counting."""
    started = timezone.now()
    run_log = dw.EtlRunLog.objects.create(
        started_at=started,
        tenant_id=tenant.pk if tenant else None,
        status="running",
    )
    rows_upserted = 0
    tenants = [tenant] if tenant else list(Tenant.objects.all())
    today = timezone.localdate()
    today_dim = get_or_create_date_dim(today)

    for t in tenants:
        # 1. Dimensions
        plan_code = t.plan.code if t.plan else ""
        cur_org = dw.DimOrganization.objects.filter(tenant_id=t.pk, is_current=True).first()
        if not cur_org or cur_org.name != t.name or cur_org.status != t.status or cur_org.plan_code != plan_code:
            if cur_org:
                cur_org.is_current = False
                cur_org.effective_to = started
                cur_org.save(update_fields=["is_current", "effective_to"])
            dw.DimOrganization.objects.create(
                tenant_id=t.pk, name=t.name, slug=t.slug, status=t.status, plan_code=plan_code
            )
            rows_upserted += 1

        branch_map = {}
        for b in Branch.objects.filter(tenant=t):
            dim_b, _ = dw.DimBranch.objects.update_or_create(
                tenant_id=t.pk, branch_id=b.pk, defaults={"name": b.name, "code": b.code}
            )
            branch_map[b.pk] = dim_b

        cust_map = {}
        for c in Company.objects.filter(tenant=t):
            dim_c = dw.DimCustomer.objects.filter(tenant_id=t.pk, company_id=c.pk, is_current=True).first()
            if not dim_c or dim_c.name != c.name or dim_c.gstin != (c.gst_no or ""):
                if dim_c:
                    dim_c.is_current = False
                    dim_c.save(update_fields=["is_current"])
                dim_c = dw.DimCustomer.objects.create(
                    tenant_id=t.pk, company_id=c.pk, name=c.name, gstin=c.gst_no or ""
                )
            cust_map[c.pk] = dim_c

        sup_map = {}
        for s in erp.Supplier.objects.filter(tenant=t):
            dim_s, _ = dw.DimSupplier.objects.update_or_create(
                tenant_id=t.pk, supplier_id=str(s.pk), defaults={"name": s.name, "gstin": s.gstin or ""}
            )
            sup_map[s.pk] = dim_s

        item_map = {}
        for it in erp.Item.objects.filter(tenant=t):
            dim_i = dw.DimItem.objects.filter(tenant_id=t.pk, item_id=str(it.pk), is_current=True).first()
            if not dim_i or dim_i.name != it.name or dim_i.sku != it.sku:
                if dim_i:
                    dim_i.is_current = False
                    dim_i.save(update_fields=["is_current"])
                dim_i = dw.DimItem.objects.create(
                    tenant_id=t.pk,
                    item_id=str(it.pk),
                    sku=it.sku,
                    name=it.name,
                    kind=it.item_type,
                    unit=it.unit,
                    hsn_sac=it.hsn_sac or "",
                )
            item_map[it.pk] = dim_i

        wh_map = {}
        for w in erp.Warehouse.objects.filter(tenant=t):
            dim_w, _ = dw.DimWarehouse.objects.update_or_create(
                tenant_id=t.pk, warehouse_id=str(w.pk), defaults={"name": w.name, "code": w.code}
            )
            wh_map[w.pk] = dim_w

        emp_map = {}
        for e in erp.Employee.objects.filter(tenant=t):
            dim_e = dw.DimEmployee.objects.filter(tenant_id=t.pk, employee_id=str(e.pk), is_current=True).first()
            dept_name = e.department.name if e.department else ""
            if not dim_e or dim_e.full_name != e.name:
                if dim_e:
                    dim_e.is_current = False
                    dim_e.save(update_fields=["is_current"])
                dim_e = dw.DimEmployee.objects.create(
                    tenant_id=t.pk,
                    employee_id=str(e.pk),
                    emp_code=e.code,
                    full_name=e.name,
                    department_name=dept_name,
                    designation=e.designation or "",
                )
            emp_map[e.pk] = dim_e

        cc_map = {}
        for cc in erp.CostCenter.objects.filter(tenant=t):
            dim_cc, _ = dw.DimCostCenter.objects.update_or_create(
                tenant_id=t.pk, cost_center_id=str(cc.pk), defaults={"name": cc.name, "code": cc.code}
            )
            cc_map[cc.pk] = dim_cc

        wc_map = {}
        for wc in erp.WorkCenter.objects.filter(tenant=t):
            dim_wc, _ = dw.DimWorkCenter.objects.update_or_create(
                tenant_id=t.pk, work_center_id=str(wc.pk), defaults={"code": wc.code, "name": wc.name}
            )
            wc_map[wc.pk] = dim_wc

        for mc in erp.Machine.objects.filter(tenant=t):
            dw.DimMachine.objects.update_or_create(
                tenant_id=t.pk, machine_id=str(mc.pk), defaults={"code": mc.code, "name": mc.name}
            )

        # 2. FactSales, FactPurchase, FactDispatch (document lines)
        lines = erp.DocumentLine.objects.filter(tenant=t).select_related("document", "item")
        for ln in lines:
            doc = ln.document
            d_dim = get_or_create_date_dim(doc.date or today)
            st_dim = _doc_status_dim(doc.kind, doc.status)
            if doc.kind in ("quotation", "sales_order", "invoice", "credit_note"):
                dw.FactSales.objects.update_or_create(
                    tenant_id=t.pk,
                    source_line_id=str(ln.pk),
                    defaults={
                        "document_id": str(doc.pk),
                        "document_number": doc.number,
                        "document_kind": doc.kind,
                        "date_dim": d_dim,
                        "branch_dim": branch_map.get(doc.branch_id),
                        "customer_dim": cust_map.get(doc.customer_id),
                        "item_dim": item_map.get(ln.item_id),
                        "status_dim": st_dim,
                        "quantity": ln.quantity,
                        "taxable_amount": ln.taxable,
                        "tax_amount": ln.tax,
                        "gross_amount": ln.gross,
                    },
                )
                rows_upserted += 1
            elif doc.kind in ("requisition", "purchase_order", "goods_receipt", "supplier_bill"):
                dw.FactPurchase.objects.update_or_create(
                    tenant_id=t.pk,
                    source_line_id=str(ln.pk),
                    defaults={
                        "document_id": str(doc.pk),
                        "document_number": doc.number,
                        "document_kind": doc.kind,
                        "date_dim": d_dim,
                        "supplier_dim": sup_map.get(doc.supplier_id),
                        "item_dim": item_map.get(ln.item_id),
                        "status_dim": st_dim,
                        "quantity": ln.quantity,
                        "taxable_amount": ln.taxable,
                        "tax_amount": ln.tax,
                        "gross_amount": ln.gross,
                    },
                )
                rows_upserted += 1
            elif doc.kind == "dispatch":
                dw.FactDispatch.objects.update_or_create(
                    tenant_id=t.pk,
                    source_line_id=str(ln.pk),
                    defaults={
                        "dispatch_number": doc.number,
                        "date_dim": d_dim,
                        "customer_dim": cust_map.get(doc.customer_id),
                        "item_dim": item_map.get(ln.item_id),
                        "delivery_status": doc.delivery_status,
                        "quantity": ln.quantity,
                        "gross_amount": ln.gross,
                    },
                )
                rows_upserted += 1

        # 3. FactPayments
        for pay in erp.Payment.objects.filter(tenant=t, status="posted"):
            d_dim = get_or_create_date_dim(pay.date)
            dw.FactPayments.objects.update_or_create(
                tenant_id=t.pk,
                payment_id=str(pay.pk),
                defaults={
                    "direction": pay.direction,
                    "mode": pay.mode,
                    "date_dim": d_dim,
                    "customer_dim": cust_map.get(pay.customer_id),
                    "supplier_dim": sup_map.get(pay.supplier_id),
                    "amount": pay.amount,
                },
            )
            rows_upserted += 1

        # 4. FactInventorySnapshot
        for sb in erp.StockBalance.objects.filter(tenant=t, bucket="available"):
            if sb.warehouse_id in wh_map and sb.item_id in item_map:
                dw.FactInventorySnapshot.objects.update_or_create(
                    tenant_id=t.pk,
                    date_dim=today_dim,
                    warehouse_dim=wh_map[sb.warehouse_id],
                    item_dim=item_map[sb.item_id],
                    defaults={
                        "on_hand_qty": sb.on_hand,
                        "reserved_qty": sb.reserved,
                        "stock_value": sb.value,
                    },
                )
                rows_upserted += 1

        # 5. FactProductionOperations & FactJobCosting
        for job in erp.Job.objects.filter(tenant=t).select_related("source_order"):
            j_date = get_or_create_date_dim(job.due_date or today)
            overdue = bool(job.status not in ("completed", "cancelled") and job.due_date and job.due_date < today)
            for st in job.stages.all():
                st_dim, _ = dw.DimProductionStage.objects.get_or_create(tenant_id=t.pk, stage_name=st.name)
                dw.FactProductionOperations.objects.update_or_create(
                    tenant_id=t.pk,
                    stage_id=str(st.pk),
                    defaults={
                        "job_id": str(job.pk),
                        "job_number": job.number,
                        "date_dim": j_date,
                        "stage_dim": st_dim,
                        "stage_status": st.status,
                        "planned_qty": st.planned,
                        "completed_qty": st.completed,
                        "rejected_qty": st.rejected,
                        "rework_qty": st.rework,
                        "is_overdue": overdue,
                    },
                )
                rows_upserted += 1

            mat_cost = erp.StockMovement.objects.filter(tenant=t, job=job, kind__in=("issue", "consumption")).aggregate(v=Sum("value"))["v"] or Decimal("0")
            dir_exp = erp.Expense.objects.filter(tenant=t, job=job, status__in=("posted", "approved")).aggregate(v=Sum("amount"))["v"] or Decimal("0")
            sale_val = job.source_order.taxable if job.source_order_id else Decimal("0")
            dw.FactJobCosting.objects.update_or_create(
                tenant_id=t.pk,
                job_id=str(job.pk),
                defaults={
                    "job_number": job.number,
                    "date_dim": j_date,
                    "customer_dim": cust_map.get(job.customer_id),
                    "sale_value": sale_val,
                    "material_cost": mat_cost,
                    "direct_expense_cost": dir_exp,
                    "gross_profit": sale_val - mat_cost - dir_exp,
                },
            )
            rows_upserted += 1

        # 6. FactQualityInspections
        for qc in erp.QualityInspection.objects.filter(tenant=t):
            q_date = get_or_create_date_dim((qc.inspected_at or qc.created_at).date())
            dw.FactQualityInspections.objects.update_or_create(
                tenant_id=t.pk,
                inspection_id=str(qc.pk),
                defaults={
                    "inspection_type": qc.inspection_type,
                    "date_dim": q_date,
                    "item_dim": item_map.get(qc.item_id),
                    "quality_status_dim": _qc_status_dim(qc.status),
                    "ncr_raised": qc.ncr_raised,
                },
            )
            rows_upserted += 1

        # 7. FactLaborTime
        for att in erp.Attendance.objects.filter(tenant=t):
            if att.employee_id in emp_map:
                dw.FactLaborTime.objects.update_or_create(
                    tenant_id=t.pk,
                    attendance_id=str(att.pk),
                    defaults={
                        "date_dim": get_or_create_date_dim(att.date),
                        "employee_dim": emp_map[att.employee_id],
                        "attendance_status": att.status,
                        "overtime_hours": att.approved_ot_hours,
                    },
                )
                rows_upserted += 1

        # 8. FactPayroll
        for pr in erp.PayrollResult.objects.filter(tenant=t).select_related("run"):
            if pr.employee_id in emp_map:
                p_date = get_or_create_date_dim(pr.run.month)
                dw.FactPayroll.objects.update_or_create(
                    tenant_id=t.pk,
                    payroll_result_id=str(pr.pk),
                    defaults={
                        "date_dim": p_date,
                        "employee_dim": emp_map[pr.employee_id],
                        "run_status": pr.run.status,
                        "gross_pay": pr.gross,
                        "deductions": pr.deductions,
                        "net_pay": pr.net,
                    },
                )
                rows_upserted += 1

    finished = timezone.now()
    dw.EtlSyncState.objects.update_or_create(
        pipeline_name="erp_star_schema_full",
        defaults={
            "last_synced_at": finished,
            "watermark_ts": finished,
            "rows_processed": rows_upserted,
            "status": "healthy",
        },
    )
    run_log.finished_at = finished
    run_log.rows_upserted = rows_upserted
    run_log.status = "completed"
    run_log.message = f"Synchronized {rows_upserted} star-schema rows across {len(tenants)} organization(s)."
    run_log.save()
    return {"status": "completed", "rows_upserted": rows_upserted, "synced_at": finished}
