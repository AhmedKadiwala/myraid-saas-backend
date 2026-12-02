"""Normalized Manufacturing (BOM, Work Centers, QA, Gate Passes), CRM Parity & Management Insights APIs."""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.feature_flags import require_module_flag
from apps.core.models import Company
from . import models as m
from .security import context, require_feature, scope
from .views import ERPViewSet


def _auto_number(prefix: str) -> str:
    return f"{prefix}-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------


class WorkCenterSerializer(serializers.ModelSerializer):
    class Meta:
        model = m.WorkCenter
        fields = "__all__"
        read_only_fields = ("id", "tenant", "created_by", "created_at", "updated_at")


class MachineSerializer(serializers.ModelSerializer):
    work_center_name = serializers.CharField(source="work_center.name", read_only=True)

    class Meta:
        model = m.Machine
        fields = "__all__"
        read_only_fields = ("id", "tenant", "created_by", "created_at", "updated_at")


class BomLineSerializer(serializers.ModelSerializer):
    component_name = serializers.CharField(source="component_item.name", read_only=True)
    component_sku = serializers.CharField(source="component_item.sku", read_only=True)

    class Meta:
        model = m.BomLine
        fields = ("id", "bom", "component_item", "component_name", "component_sku", "quantity_per_unit", "scrap_percent", "notes")
        read_only_fields = ("id", "bom")


class BillOfMaterialsSerializer(serializers.ModelSerializer):
    lines = BomLineSerializer(many=True, required=False)
    finished_item_name = serializers.CharField(source="finished_item.name", read_only=True)

    class Meta:
        model = m.BillOfMaterials
        fields = "__all__"
        read_only_fields = ("id", "tenant", "created_by", "created_at", "updated_at")

    def create(self, validated_data):
        lines_data = validated_data.pop("lines", [])
        bom = super().create(validated_data)
        for line in lines_data:
            m.BomLine.objects.create(tenant=bom.tenant, branch=bom.branch, created_by=bom.created_by, bom=bom, **line)
        return bom

    def update(self, instance, validated_data):
        lines_data = validated_data.pop("lines", None)
        bom = super().update(instance, validated_data)
        if lines_data is not None:
            bom.lines.all().delete()
            for line in lines_data:
                m.BomLine.objects.create(tenant=bom.tenant, branch=bom.branch, created_by=bom.created_by, bom=bom, **line)
        return bom


class RoutingStepSerializer(serializers.ModelSerializer):
    class Meta:
        model = m.RoutingStep
        fields = ("id", "routing", "sequence", "stage_name", "work_center", "estimated_minutes")
        read_only_fields = ("id", "routing")


class ProductionRoutingSerializer(serializers.ModelSerializer):
    steps = RoutingStepSerializer(many=True, required=False)

    class Meta:
        model = m.ProductionRouting
        fields = "__all__"
        read_only_fields = ("id", "tenant", "created_by", "created_at", "updated_at")

    def create(self, validated_data):
        steps_data = validated_data.pop("steps", [])
        routing = super().create(validated_data)
        for idx, step in enumerate(steps_data, start=1):
            step.setdefault("sequence", idx)
            m.RoutingStep.objects.create(tenant=routing.tenant, branch=routing.branch, created_by=routing.created_by, routing=routing, **step)
        return routing


class QualityInspectionSerializer(serializers.ModelSerializer):
    number = serializers.CharField(required=False, allow_blank=True)

    class Meta:
        model = m.QualityInspection
        fields = "__all__"
        read_only_fields = ("id", "tenant", "created_by", "created_at", "updated_at")


class GatePassSerializer(serializers.ModelSerializer):
    number = serializers.CharField(required=False, allow_blank=True)
    dispatch_number = serializers.CharField(source="dispatch.number", read_only=True)

    class Meta:
        model = m.GatePass
        fields = "__all__"
        read_only_fields = ("id", "tenant", "created_by", "created_at", "updated_at")


class CrmLeadSerializer(serializers.ModelSerializer):
    class Meta:
        model = m.CrmLead
        fields = "__all__"
        read_only_fields = ("id", "tenant", "created_by", "created_at", "updated_at", "converted_customer", "converted_at")


class CrmOpportunitySerializer(serializers.ModelSerializer):
    number = serializers.CharField(required=False, allow_blank=True)
    customer_name = serializers.CharField(source="customer.name", read_only=True)

    class Meta:
        model = m.CrmOpportunity
        fields = "__all__"
        read_only_fields = ("id", "tenant", "created_by", "created_at", "updated_at")


class CrmActivitySerializer(serializers.ModelSerializer):
    class Meta:
        model = m.CrmActivity
        fields = "__all__"
        read_only_fields = ("id", "tenant", "created_by", "created_at", "updated_at")


class SalesTargetSerializer(serializers.ModelSerializer):
    class Meta:
        model = m.SalesTarget
        fields = "__all__"
        read_only_fields = ("id", "tenant", "created_by", "created_at", "updated_at")


class SavedFilterSerializer(serializers.ModelSerializer):
    class Meta:
        model = m.SavedFilter
        fields = "__all__"
        read_only_fields = ("id", "tenant", "user", "created_by", "created_at", "updated_at")


# ---------------------------------------------------------------------------
# ViewSets
# ---------------------------------------------------------------------------


class WorkCenterViewSet(ERPViewSet):
    queryset = m.WorkCenter.objects.all()
    serializer_class = WorkCenterSerializer
    feature = "work_orders"
    permission_prefix = "work_center"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        require_module_flag("bom_routing", tenant=request.tenant, is_write=request.method not in ("GET", "HEAD", "OPTIONS"))


class MachineViewSet(ERPViewSet):
    queryset = m.Machine.objects.select_related("work_center").all()
    serializer_class = MachineSerializer
    feature = "work_orders"
    permission_prefix = "work_center"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        require_module_flag("bom_routing", tenant=request.tenant, is_write=request.method not in ("GET", "HEAD", "OPTIONS"))


class BillOfMaterialsViewSet(ERPViewSet):
    queryset = m.BillOfMaterials.objects.select_related("finished_item").prefetch_related("lines__component_item").all()
    serializer_class = BillOfMaterialsSerializer
    feature = "work_orders"
    permission_prefix = "bom"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        require_module_flag("bom_routing", tenant=request.tenant, is_write=request.method not in ("GET", "HEAD", "OPTIONS"))


class ProductionRoutingViewSet(ERPViewSet):
    queryset = m.ProductionRouting.objects.select_related("finished_item", "bom").prefetch_related("steps").all()
    serializer_class = ProductionRoutingSerializer
    feature = "work_orders"
    permission_prefix = "bom"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        require_module_flag("bom_routing", tenant=request.tenant, is_write=request.method not in ("GET", "HEAD", "OPTIONS"))


class QualityInspectionViewSet(ERPViewSet):
    queryset = m.QualityInspection.objects.select_related("job", "item", "document", "inspector").all()
    serializer_class = QualityInspectionSerializer
    feature = "work_orders"
    permission_prefix = "qc"
    action_permissions = {"decide": "qc.approve"}

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        require_module_flag("quality_assurance", tenant=request.tenant, is_write=request.method not in ("GET", "HEAD", "OPTIONS"))

    def perform_create(self, serializer):
        number = serializer.validated_data.get("number") or _auto_number("QC")
        serializer.save(tenant=self.request.tenant, branch=getattr(self.request, "branch", None), created_by=self.request.user, number=number)

    @action(detail=True, methods=["post"])
    def decide(self, request, pk=None):
        qc = self.get_object()
        decision = str(request.data.get("status", "passed")).lower()
        if decision not in ("passed", "failed", "rework"):
            return Response({"message": "Status must be passed, failed, or rework."}, status=400)
        qc.status = decision
        qc.inspector = request.user
        qc.inspected_at = timezone.now()
        if decision == "passed" and not qc.certificate_no:
            qc.certificate_no = _auto_number("CERT")
        if decision in ("failed", "rework"):
            qc.ncr_raised = True
            qc.ncr_description = str(request.data.get("ncr_description", qc.ncr_description))
            qc.corrective_action = str(request.data.get("corrective_action", qc.corrective_action))
        qc.save()
        return Response(self.get_serializer(qc).data)


class GatePassViewSet(ERPViewSet):
    queryset = m.GatePass.objects.select_related("dispatch").all()
    serializer_class = GatePassSerializer
    feature = "dispatch"
    permission_prefix = "gate_pass"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        require_module_flag("dispatch_ewaybill", tenant=request.tenant, is_write=request.method not in ("GET", "HEAD", "OPTIONS"))

    def perform_create(self, serializer):
        number = serializer.validated_data.get("number") or _auto_number("GP")
        serializer.save(tenant=self.request.tenant, branch=getattr(self.request, "branch", None), created_by=self.request.user, number=number)

    @action(detail=True, methods=["post"])
    def exit_gate(self, request, pk=None):
        gp = self.get_object()
        if gp.status == "exited":
            return Response(self.get_serializer(gp).data)
        gp.status = "exited"
        gp.exited_at = timezone.now()
        if request.data.get("security_officer"):
            gp.security_officer = str(request.data.get("security_officer"))
        gp.save(update_fields=["status", "exited_at", "security_officer", "updated_at"])
        if gp.dispatch_id and gp.dispatch.delivery_status != "delivered":
            gp.dispatch.delivery_status = "dispatched"
            gp.dispatch.save(update_fields=["delivery_status", "updated_at"])
        return Response(self.get_serializer(gp).data)


class CrmLeadViewSet(ERPViewSet):
    queryset = m.CrmLead.objects.select_related("product_interest", "converted_customer").prefetch_related("assigned_to").all()
    serializer_class = CrmLeadSerializer
    feature = "basic"
    permission_prefix = "lead"
    action_permissions = {"convert": "lead.edit", "bulk_action": "lead.edit"}

    def perform_create(self, serializer):
        tenant = self.request.tenant
        email = str(serializer.validated_data.get("email", "")).strip().lower()
        gstin = str(serializer.validated_data.get("gstin", "")).strip().upper()
        company_name = str(serializer.validated_data.get("company_name", "")).strip()

        # Duplicate detection (from CRM reference parity)
        if not self.request.data.get("allow_duplicate"):
            dup = None
            if email:
                dup = m.CrmLead.objects.filter(tenant=tenant, email__iexact=email, archived=False).first()
            if not dup and gstin:
                dup = m.CrmLead.objects.filter(tenant=tenant, gstin__iexact=gstin, archived=False).first()
            if not dup and company_name:
                dup = m.CrmLead.objects.filter(tenant=tenant, company_name__iexact=company_name, archived=False).first()
            if dup:
                raise serializers.ValidationError({
                    "duplicate": f"Potential duplicate lead already exists ({dup.company_name}). Pass allow_duplicate=true to force creation."
                })

        # Automatic lead scoring baseline
        score = int(serializer.validated_data.get("score") or 0)
        if score == 0:
            if email:
                score += 20
            if serializer.validated_data.get("phone"):
                score += 20
            if gstin:
                score += 25
            if Decimal(str(serializer.validated_data.get("estimated_value") or 0)) > 0:
                score += 25
        serializer.save(
            tenant=tenant,
            branch=getattr(self.request, "branch", None),
            created_by=self.request.user,
            score=min(100, score),
        )

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def convert(self, request, pk=None):
        lead = self.get_object()
        if lead.stage == "converted" and lead.converted_customer_id:
            return Response({"message": "Lead already converted.", "customer_id": lead.converted_customer_id})

        company, _ = Company.objects.get_or_create(
            tenant=request.tenant,
            name=lead.company_name,
            defaults={"address": lead.address or "", "gst_no": lead.gstin or None},
        )
        m.CustomerProfile.objects.get_or_create(tenant=request.tenant, customer=company)

        opp = m.CrmOpportunity.objects.create(
            tenant=request.tenant,
            branch=lead.branch,
            created_by=request.user,
            number=_auto_number("OPP"),
            title=str(request.data.get("title") or f"{lead.company_name} Opportunity"),
            customer=company,
            lead=lead,
            stage="qualified",
            expected_value=lead.estimated_value or Decimal("0"),
            probability=int(request.data.get("probability", 60)),
            owner=request.user,
            tags=lead.tags,
            notes=lead.notes,
        )
        opp.assigned_to.set(lead.assigned_to.all())
        lead.activities.update(opportunity=opp, customer=company)

        lead.stage = "converted"
        lead.converted_customer = company
        lead.converted_at = timezone.now()
        lead.save(update_fields=["stage", "converted_customer", "converted_at", "updated_at"])

        return Response({
            "message": "Lead converted to Customer and Opportunity.",
            "customer_id": company.id,
            "opportunity_id": str(opp.id),
            "opportunity_number": opp.number,
        }, status=201)

    @action(detail=False, methods=["post"])
    def bulk_action(self, request):
        ids = request.data.get("ids", [])
        op = str(request.data.get("operation", "")).lower()
        qs = m.CrmLead.objects.filter(tenant=request.tenant, id__in=ids)
        if op == "update_stage":
            stage = str(request.data.get("stage", "")).lower()
            updated = qs.update(stage=stage)
            return Response({"updated": updated})
        if op == "add_tag":
            tag = str(request.data.get("tag", "")).strip()
            count = 0
            for lead in qs:
                tags = list(lead.tags or [])
                if tag and tag not in tags:
                    tags.append(tag)
                    lead.tags = tags
                    lead.save(update_fields=["tags", "updated_at"])
                    count += 1
            return Response({"updated": count})
        return Response({"message": "Unsupported bulk operation."}, status=400)


class CrmOpportunityViewSet(ERPViewSet):
    queryset = m.CrmOpportunity.objects.select_related("customer", "lead", "quotation", "sales_order", "owner").prefetch_related("assigned_to").all()
    serializer_class = CrmOpportunitySerializer
    feature = "basic"
    permission_prefix = "deal"
    action_permissions = {"convert_to_quotation": "quotation.create"}

    def perform_create(self, serializer):
        number = serializer.validated_data.get("number") or _auto_number("OPP")
        serializer.save(
            tenant=self.request.tenant,
            branch=getattr(self.request, "branch", None),
            created_by=self.request.user,
            owner=serializer.validated_data.get("owner") or self.request.user,
            number=number,
        )

    @action(detail=True, methods=["post"])
    def convert_to_quotation(self, request, pk=None):
        opp = self.get_object()
        if opp.quotation_id:
            return Response({"quotation_id": str(opp.quotation_id), "number": opp.quotation.number})
        quote = m.Document.objects.create(
            tenant=request.tenant,
            branch=opp.branch,
            created_by=request.user,
            kind="quotation",
            number=_auto_number("QTN"),
            status="draft",
            customer=opp.customer,
            notes=f"Generated from Opportunity {opp.number}: {opp.title}",
        )
        opp.quotation = quote
        opp.stage = "quotation"
        opp.save(update_fields=["quotation", "stage", "updated_at"])
        return Response({"quotation_id": str(quote.id), "number": quote.number}, status=201)


class CrmActivityViewSet(ERPViewSet):
    queryset = m.CrmActivity.objects.select_related("lead", "opportunity", "customer", "document", "owner").all()
    serializer_class = CrmActivitySerializer
    feature = "basic"
    permission_prefix = "crm_activity"

    def perform_create(self, serializer):
        serializer.save(
            tenant=self.request.tenant,
            branch=getattr(self.request, "branch", None),
            created_by=self.request.user,
            owner=serializer.validated_data.get("owner") or self.request.user,
        )

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        act = self.get_object()
        act.is_completed = True
        act.completed_at = timezone.now()
        act.save(update_fields=["is_completed", "completed_at", "updated_at"])
        return Response(self.get_serializer(act).data)


class SalesTargetViewSet(ERPViewSet):
    queryset = m.SalesTarget.objects.select_related("user").all()
    serializer_class = SalesTargetSerializer
    feature = "basic"
    permission_prefix = "sales_target"


class SavedFilterViewSet(ERPViewSet):
    queryset = m.SavedFilter.objects.all()
    serializer_class = SavedFilterSerializer
    feature = "basic"
    permission_prefix = "workspace"

    def get_queryset(self):
        return super().get_queryset().filter(Q(user=self.request.user) | Q(is_shared=True))

    def perform_create(self, serializer):
        serializer.save(tenant=self.request.tenant, user=self.request.user, created_by=self.request.user)


# ---------------------------------------------------------------------------
# Manufacturing Insights: GST Input vs Output Summary & Real Job Costing
# ---------------------------------------------------------------------------


class GstSummaryView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        tenant = context(request)
        require_feature(tenant, "basic")
        scope(request, "report.view")

        invoices = m.Document.objects.filter(tenant=tenant, kind="invoice", status__in=("posted", "approved", "paid", "partially_paid"))
        bills = m.Document.objects.filter(tenant=tenant, kind__in=("supplier_bill", "purchase_order"), status__in=("posted", "approved", "received", "paid"))

        out_agg = invoices.aggregate(taxable=Sum("taxable"), tax=Sum("tax"), gross=Sum("gross"))
        in_agg = bills.aggregate(taxable=Sum("taxable"), tax=Sum("tax"), gross=Sum("gross"))

        output_tax = float(out_agg["tax"] or 0)
        input_credit = float(in_agg["tax"] or 0)
        return Response({
            "output_gst_inr": round(output_tax, 2),
            "output_taxable_inr": round(float(out_agg["taxable"] or 0), 2),
            "output_gross_inr": round(float(out_agg["gross"] or 0), 2),
            "input_tax_credit_inr": round(input_credit, 2),
            "input_taxable_inr": round(float(in_agg["taxable"] or 0), 2),
            "net_gst_payable_inr": round(max(0.0, output_tax - input_credit), 2),
            "excess_itc_inr": round(max(0.0, input_credit - output_tax), 2),
            "invoice_count": invoices.count(),
            "purchase_count": bills.count(),
        })


class JobCostingReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        tenant = context(request)
        require_feature(tenant, "basic")
        scope(request, "profitability.view")

        jobs = m.Job.objects.filter(tenant=tenant, archived=False).select_related("source_order", "customer").order_by("-created_at")[:50]
        rows = []
        for job in jobs:
            material_cost = float(
                m.StockMovement.objects.filter(tenant=tenant, job=job, kind__in=("issue", "consumption"))
                .aggregate(total=Sum("value"))["total"] or 0
            )
            direct_expense = float(
                m.Expense.objects.filter(tenant=tenant, job=job, status__in=("posted", "approved"))
                .aggregate(total=Sum("amount"))["total"] or 0
            )
            sale_value = float(job.source_order.taxable) if job.source_order_id else 0.0
            total_cost = material_cost + direct_expense
            gross_profit = sale_value - total_cost
            margin_pct = round((gross_profit / sale_value) * 100, 2) if sale_value > 0 else 0.0
            rows.append({
                "job_id": str(job.id),
                "job_number": job.number,
                "job_name": job.name,
                "status": job.status,
                "customer_name": job.customer.name if job.customer else "Internal",
                "sale_value_inr": round(sale_value, 2),
                "material_cost_inr": round(material_cost, 2),
                "direct_and_labor_cost_inr": round(direct_expense, 2),
                "total_cost_inr": round(total_cost, 2),
                "gross_profit_inr": round(gross_profit, 2),
                "margin_pct": margin_pct,
            })
        return Response({"jobs": rows})
