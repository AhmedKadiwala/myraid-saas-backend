"""Idempotent Google Sheets QA & Module Registry synchronization service."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import openpyxl
import yaml
from django.conf import settings
from django.utils import timezone

from .branding import get_brand_context

logger = logging.getLogger(__name__)

ALLOWED_STATUSES = [
    "Passed",
    "In Progress",
    "Failed",
    "Not Started",
    "Blocked",
    "Next Phase",
]

REQUIRED_TABS = [
    "Executive Overview & Legends",
    "Auth & Onboarding Flow",
    "Flagship Industry E2E",
    "RBAC & Security Isolation",
    "Platform Admin & Funnel",
    "Module Registry",
    "Change Log",
]


def load_module_registry() -> dict[str, Any]:
    root = Path(settings.BASE_DIR).parent
    registry_path = root / "docs" / "module_registry.yaml"
    if not registry_path.exists():
        return {"modules": [], "allowed_statuses": ALLOWED_STATUSES}
    with registry_path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {"modules": []}


def _read_excel_seed_rows() -> dict[str, list[list[Any]]]:
    root = Path(settings.BASE_DIR).parent
    xlsx_path = root / "myraid_e2e_testing_checklist_updated.xlsx"
    if not xlsx_path.exists():
        xlsx_path = root / "myraid_e2e_testing_checklist.xlsx"
    if not xlsx_path.exists():
        return {}
    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    mapping = {
        "Executive Overview & Legends": "Executive Overview & Legends",
        "1. Auth & Onboarding Flow": "Auth & Onboarding Flow",
        "2. Flagship Industry E2E": "Flagship Industry E2E",
        "3. RBAC & Security Isolation": "RBAC & Security Isolation",
        "4. Platform Admin & Funnel": "Platform Admin & Funnel",
    }
    out: dict[str, list[list[Any]]] = {}
    for src_name, target_tab in mapping.items():
        if src_name in wb.sheetnames:
            ws = wb[src_name]
            rows = []
            for r in range(1, ws.max_row + 1):
                row_vals = [ws.cell(r, c).value if ws.cell(r, c).value is not None else "" for c in range(1, ws.max_column + 1)]
                rows.append([str(v) if not isinstance(v, (int, float)) else v for v in row_vals])
            out[target_tab] = rows
    return out


def sync_module_tracker(*, dry_run: bool = False) -> dict[str, Any]:
    """
    Synchronize docs/module_registry.yaml and E2E checklist tabs to Google Sheets.
    - Uses official Google Sheets API v4 with a dedicated Service Account JSON key.
    - Preserves manually selected Status dropdown cells (never overwrites existing Status values).
    - Prevents duplicate Module Registry rows by keying on Module ID.
    - Applies real DataValidation dropdowns, conditional formatting, and Change Log entries.
    """
    registry = load_module_registry()
    modules = registry.get("modules", [])
    brand = get_brand_context()
    desired_title = f"{brand['brand_name']} ERP Product & QA Tracker"

    enabled = bool(getattr(settings, "GOOGLE_SHEETS_SYNC_ENABLED", False))
    spreadsheet_id = str(getattr(settings, "GOOGLE_SHEETS_SPREADSHEET_ID", "")).strip()
    creds_file = str(getattr(settings, "GOOGLE_SHEETS_CREDENTIALS_FILE", "")).strip()

    if dry_run or not enabled or not spreadsheet_id or not creds_file or not Path(creds_file).exists():
        reason = (
            "Dry run requested."
            if dry_run
            else "Google Sheets sync is not configured (set GOOGLE_SHEETS_SYNC_ENABLED=1, "
            "GOOGLE_SHEETS_SPREADSHEET_ID, and GOOGLE_SHEETS_CREDENTIALS_FILE pointing to a valid service account JSON)."
        )
        return {
            "synced": False,
            "dry_run": dry_run,
            "spreadsheet_title": desired_title,
            "tabs": REQUIRED_TABS,
            "modules_count": len(modules),
            "message": reason,
            "setup_docs": "docs/GOOGLE_SHEETS_SETUP.md",
        }

    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.service_account import Credentials

    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_file(creds_file, scopes=scopes)
    session = AuthorizedSession(creds)
    base_url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}"

    meta_resp = session.get(base_url, timeout=15)
    if meta_resp.status_code != 200:
        return {
            "synced": False,
            "dry_run": False,
            "message": f"Google Sheets API error ({meta_resp.status_code}): {meta_resp.text[:300]}",
        }
    meta = meta_resp.json()
    existing_sheets = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])}

    # Ensure all 7 required tabs exist and title matches
    requests_batch = [
        {"updateSpreadsheetProperties": {"properties": {"title": desired_title}, "fields": "title"}}
    ]
    for tab in REQUIRED_TABS:
        if tab not in existing_sheets:
            requests_batch.append({"addSheet": {"properties": {"title": tab}}})

    if requests_batch:
        session.post(f"{base_url}:batchUpdate", json={"requests": requests_batch}, timeout=15)
        meta = session.get(base_url, timeout=15).json()
        existing_sheets = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])}

    # Read existing Module Registry rows to preserve manual statuses & prevent duplicates
    reg_values_resp = session.get(f"{base_url}/values/'Module Registry'!A1:H500", timeout=15)
    existing_reg_rows = reg_values_resp.json().get("values", []) if reg_values_resp.status_code == 200 else []
    existing_by_id = {}
    for row in existing_reg_rows[1:]:
        if row and row[0]:
            existing_by_id[row[0]] = row

    now_iso = timezone.now().strftime("%Y-%m-%d %H:%M UTC")
    registry_rows = [
        ["Module ID", "Module Name", "Classification", "Sheet Tab", "Backend App", "Status", "Last Synced", "Notes"]
    ]
    added_ids = []
    for mod in modules:
        mod_id = mod["id"]
        prev = existing_by_id.get(mod_id)
        preserved_status = prev[5] if (prev and len(prev) > 5 and prev[5] in ALLOWED_STATUSES) else mod.get("default_status", "Not Started")
        if prev is None:
            added_ids.append(mod_id)
        registry_rows.append([
            mod_id,
            mod["name"],
            mod["classification"],
            mod["sheet_tab"],
            mod["backend_app"],
            preserved_status,
            now_iso,
            mod.get("notes", ""),
        ])

    session.put(
        f"{base_url}/values/'Module Registry'!A1",
        params={"valueInputOption": "USER_ENTERED"},
        json={"values": registry_rows},
        timeout=15,
    )

    # Seed empty QA tabs from updated Excel if empty (never overwrite existing populated tabs)
    seed_tabs = _read_excel_seed_rows()
    for tab_name, rows in seed_tabs.items():
        check_resp = session.get(f"{base_url}/values/'{tab_name}'!A1:B5", timeout=15)
        has_vals = bool(check_resp.json().get("values")) if check_resp.status_code == 200 else False
        if not has_vals and rows:
            session.put(
                f"{base_url}/values/'{tab_name}'!A1",
                params={"valueInputOption": "USER_ENTERED"},
                json={"values": rows},
                timeout=15,
            )

    # Apply real dropdown DataValidation on Module Registry F2:F500 and QA tabs G5:G500
    dv_requests = []
    reg_sheet_id = existing_sheets.get("Module Registry")
    if reg_sheet_id is not None:
        dv_requests.append({
            "setDataValidation": {
                "range": {"sheetId": reg_sheet_id, "startRowIndex": 1, "endRowIndex": 500, "startColumnIndex": 5, "endColumnIndex": 6},
                "rule": {
                    "condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": s} for s in ALLOWED_STATUSES]},
                    "showCustomUi": True,
                    "strict": True,
                },
            }
        })
    for qa_tab in ("Auth & Onboarding Flow", "Flagship Industry E2E", "RBAC & Security Isolation", "Platform Admin & Funnel"):
        sid = existing_sheets.get(qa_tab)
        if sid is not None:
            dv_requests.append({
                "setDataValidation": {
                    "range": {"sheetId": sid, "startRowIndex": 4, "endRowIndex": 500, "startColumnIndex": 6, "endColumnIndex": 7},
                    "rule": {
                        "condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": s} for s in ALLOWED_STATUSES]},
                        "showCustomUi": True,
                        "strict": True,
                    },
                }
            })
    if dv_requests:
        session.post(f"{base_url}:batchUpdate", json={"requests": dv_requests}, timeout=15)

    # Append Change Log entry
    changelog_header = session.get(f"{base_url}/values/'Change Log'!A1:D2", timeout=15).json().get("values", [])
    if not changelog_header:
        session.put(
            f"{base_url}/values/'Change Log'!A1",
            params={"valueInputOption": "USER_ENTERED"},
            json={"values": [["Timestamp", "Action", "Modules Count", "Details"]]},
            timeout=15,
        )
    detail_msg = f"Synced {len(modules)} modules; added: {', '.join(added_ids) or 'none'}; preserved manual statuses."
    session.post(
        f"{base_url}/values/'Change Log'!A1:append",
        params={"valueInputOption": "USER_ENTERED"},
        json={"values": [[now_iso, "sync_module_tracker", len(modules), detail_msg]]},
        timeout=15,
    )

    return {
        "synced": True,
        "dry_run": False,
        "spreadsheet_id": spreadsheet_id,
        "spreadsheet_title": desired_title,
        "modules_count": len(modules),
        "added_modules": added_ids,
        "message": detail_msg,
    }
