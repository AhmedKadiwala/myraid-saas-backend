"""Canonical commercial capabilities and granular business permissions catalog."""

FEATURES = {
    "crm_advanced": ("Advanced CRM", 500, []),
    "purchase": ("Purchase", 500, []),
    "inventory": ("Inventory", 1000, []),
    "multi_warehouse": ("Multiple warehouses", 500, ["inventory"]),
    "work_orders": ("Jobs & work orders", 1000, []),
    "production_tracking": ("Production stages", 500, ["work_orders"]),
    "dispatch": ("Dispatch", 500, []),
    "expense_management": ("Expenses & recurring costs", 500, []),
    "profitability": ("Profitability", 500, []),
    "hrms": ("People", 500, []),
    "attendance_hr": ("Attendance, leave & shifts", 500, ["hrms"]),
    "payroll": ("Payroll", 1000, ["hrms"]),
    "approvals": ("Approvals", 500, []),
    "tasks": ("Tasks", 200, []),
    "multi_branch": ("Multiple branches", 500, []),
    "custom_workflows": ("Custom workflows", 500, []),
    "custom_fields": ("Custom fields", 200, []),
    "advanced_analytics": ("Advanced reports", 500, []),
    "communications": ("Email & WhatsApp", 500, []),
    "api_access": ("API & webhooks", 500, []),
    "custom_templates": ("Print templates", 200, []),
    "scheduled_reports": ("Scheduled reports", 200, []),
    "tally_integration": ("Tally exports", 500, []),
    "gst_integrations": ("GST integrations (post-V1)", 500, []),
}

DOCUMENT_FEATURES = {
    "quotation": "basic",
    "sales_order": "basic",
    "invoice": "basic",
    "credit_note": "basic",
    "requisition": "purchase",
    "purchase_order": "purchase",
    "goods_receipt": "purchase",
    "supplier_bill": "purchase",
    "supplier_return": "purchase",
    "dispatch": "dispatch",
}

DOCUMENT_PERMISSION = {
    "quotation": "quotation",
    "sales_order": "order",
    "invoice": "invoice",
    "credit_note": "invoice",
    "requisition": "purchase",
    "purchase_order": "purchase",
    "goods_receipt": "purchase",
    "supplier_bill": "payable",
    "supplier_return": "purchase",
    "dispatch": "dispatch",
}

PERMISSIONS = {
    "financial_statement": ["view", "export"],
    "workspace": ["view"],
    "item": ["view", "create", "edit", "export"],
    "customer": ["view", "create", "edit", "export"],
    "supplier": ["view", "create", "edit", "export"],
    "warehouse": ["view", "create", "edit"],
    "stock": ["view", "view_cost", "inward", "issue", "adjust", "transfer", "reserve", "export", "reverse"],
    "quotation": ["view", "create", "edit", "approve", "post", "convert", "export"],
    "order": ["view", "create", "edit", "approve", "post", "convert", "export"],
    "purchase": ["view", "create", "edit", "approve", "post", "receive", "convert", "export"],
    "job": ["view", "create", "edit", "assign", "progress", "export"],
    "bom": ["view", "create", "edit"],
    "work_center": ["view", "create", "edit"],
    "qc": ["view", "create", "edit", "approve"],
    "dispatch": ["view", "create", "edit", "approve", "post", "convert", "export"],
    "gate_pass": ["view", "create", "edit"],
    "invoice": ["view", "create", "edit", "approve", "post", "convert", "void", "export"],
    "payment": ["view", "record", "void", "export"],
    "payable": ["view", "create", "edit", "approve", "post", "export"],
    "expense": ["view", "create", "edit", "approve", "post", "void", "export"],
    "profitability": ["view", "export"],
    "employee": ["view", "create", "edit", "view_private", "export"],
    "attendance": ["view", "create", "edit", "checkin", "approve", "export"],
    "leave": ["view", "create", "edit", "approve", "export"],
    "payroll": ["view", "create", "edit", "approve", "finalize", "record_payment", "export"],
    "task": ["view", "create", "edit"],
    "crm_activity": ["view", "create", "edit", "delete"],
    "sales_target": ["view", "create", "edit"],
    "approval": ["view", "decide", "manage"],
    "settings": ["view", "manage"],
    "document": ["view", "upload", "print", "share"],
    "data": ["import", "export"],
    "report": ["view", "export"],
    "analytics": ["view", "export", "etl"],
}

PREDEFINED_ROLE_TEMPLATES = {
    "owner": ("Owner", "__ALL__"),
    "administrator": ("Administrator", "__ALL__"),
    "sales-rep": (
        "Sales Representative",
        [
            "workspace.view", "customer.view", "customer.create", "customer.edit",
            "lead.view", "lead.add", "lead.edit", "lead.analytics",
            "deal.view", "deal.add", "deal.edit", "deal.status.edit",
            "crm_activity.view", "crm_activity.create", "crm_activity.edit",
            "quotation.view", "quotation.create", "quotation.edit", "quotation.convert",
            "order.view", "order.create", "item.view", "document.print", "document.share",
        ],
    ),
    "sales-manager": (
        "Sales Manager",
        [
            "workspace.view", "customer.view", "customer.create", "customer.edit", "customer.export",
            "lead.view", "lead.add", "lead.edit", "lead.analytics",
            "deal.view", "deal.add", "deal.edit", "deal.status.edit", "deal.analytics",
            "crm_activity.view", "crm_activity.create", "crm_activity.edit", "crm_activity.delete",
            "sales_target.view", "sales_target.create", "sales_target.edit",
            "quotation.view", "quotation.create", "quotation.edit", "quotation.approve", "quotation.convert", "quotation.export",
            "order.view", "order.create", "order.edit", "order.approve", "order.export",
            "item.view", "report.view", "analytics.view", "approval.view", "approval.decide",
        ],
    ),
    "procurement-officer": (
        "Procurement Officer",
        [
            "workspace.view", "supplier.view", "supplier.create", "supplier.edit", "supplier.export",
            "item.view", "item.create", "purchase.view", "purchase.create", "purchase.edit",
            "purchase.approve", "purchase.post", "purchase.receive", "purchase.export",
            "warehouse.view", "stock.view", "qc.view", "report.view",
        ],
    ),
    "inventory-manager": (
        "Inventory Manager",
        [
            "workspace.view", "item.view", "item.create", "item.edit", "item.export",
            "warehouse.view", "warehouse.create", "warehouse.edit",
            "stock.view", "stock.view_cost", "stock.inward", "stock.issue", "stock.adjust",
            "stock.transfer", "stock.reserve", "stock.export", "purchase.view", "purchase.receive",
            "job.view", "dispatch.view", "report.view",
        ],
    ),
    "plant-supervisor": (
        "Plant Supervisor",
        [
            "workspace.view", "item.view", "warehouse.view", "stock.view", "stock.inward",
            "stock.issue", "stock.adjust", "purchase.view", "purchase.create", "purchase.receive",
            "job.view", "job.create", "job.edit", "job.assign", "job.progress",
            "bom.view", "work_center.view", "qc.view", "qc.create", "attendance.view", "attendance.checkin",
        ],
    ),
    "production-manager": (
        "Production Manager",
        [
            "workspace.view", "order.view", "item.view", "warehouse.view", "stock.view", "stock.issue", "stock.reserve",
            "job.view", "job.create", "job.edit", "job.assign", "job.progress", "job.export",
            "bom.view", "bom.create", "bom.edit", "work_center.view", "work_center.create", "work_center.edit",
            "qc.view", "qc.create", "qc.edit", "report.view", "analytics.view",
        ],
    ),
    "machine-operator": (
        "Machine Operator",
        ["workspace.view", "job.view", "job.progress", "bom.view", "work_center.view", "attendance.view", "attendance.checkin"],
    ),
    "qa-lead": (
        "Quality Assurance Lead",
        [
            "workspace.view", "item.view", "job.view", "purchase.view", "dispatch.view",
            "qc.view", "qc.create", "qc.edit", "qc.approve", "document.view", "document.upload", "document.print",
        ],
    ),
    "dispatch-manager": (
        "Dispatch Manager",
        [
            "workspace.view", "customer.view", "order.view", "job.view", "warehouse.view", "stock.view",
            "dispatch.view", "dispatch.create", "dispatch.edit", "dispatch.post", "dispatch.export",
            "gate_pass.view", "gate_pass.create", "gate_pass.edit", "document.print",
        ],
    ),
    "finance-executive": (
        "Finance Executive",
        [
            "workspace.view", "customer.view", "supplier.view", "order.view", "dispatch.view",
            "invoice.view", "invoice.create", "invoice.edit", "invoice.approve", "invoice.post", "invoice.void", "invoice.export",
            "payment.view", "payment.record", "payment.void", "payment.export",
            "payable.view", "payable.create", "payable.edit", "payable.approve", "payable.post", "payable.export",
            "expense.view", "expense.create", "expense.edit", "expense.approve", "expense.post", "expense.export",
            "profitability.view", "profitability.export", "financial_statement.view", "financial_statement.export",
            "report.view", "report.export", "analytics.view",
        ],
    ),
    "hr-manager": (
        "HR Manager",
        [
            "workspace.view", "employee.view", "employee.create", "employee.edit", "employee.view_private", "employee.export",
            "attendance.view", "attendance.create", "attendance.edit", "attendance.approve", "attendance.export",
            "leave.view", "leave.create", "leave.edit", "leave.approve", "leave.export",
            "payroll.view", "report.view",
        ],
    ),
    "payroll-officer": (
        "Payroll Officer",
        [
            "workspace.view", "employee.view", "employee.view_private", "attendance.view", "leave.view",
            "payroll.view", "payroll.create", "payroll.edit", "payroll.approve", "payroll.finalize",
            "payroll.record_payment", "payroll.export", "report.view",
        ],
    ),
}


def price_quote(keys):
    from rest_framework.exceptions import ValidationError

    selected = set(keys)
    if selected - set(FEATURES):
        raise ValidationError({"features": "Unknown feature key."})
    if "gst_integrations" in selected:
        raise ValidationError({"features": "GST integrations are explicitly post-V1 and cannot be purchased here."})
    missing = {dep for key in selected for dep in FEATURES[key][2] if dep not in selected}
    if missing:
        raise ValidationError({"features": f"Required modules: {', '.join(sorted(missing))}."})
    subtotal = 2999 + sum(FEATURES[key][1] for key in selected)
    return {
        "base": 2999,
        "subtotal": subtotal,
        "discount": max(0, subtotal - 11999),
        "monthly": min(subtotal, 11999),
        "currency": "INR",
        "usage_excluded": True,
        "features": sorted(selected),
    }
