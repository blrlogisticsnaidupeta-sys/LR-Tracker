import os
import json
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from google.oauth2.credentials import Credentials
from google.oauth2 import service_account
from googleapiclient.discovery import build

app = FastAPI()

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
SHEET_NAME = "LR Traffic Tracker"


def get_sheets_service():
    """
    Supports two auth modes via Vercel Environment Variables:
    1. OAuth2 Refresh Token (if you configured OAuth Client ID & Secret)
    2. Service Account JSON (recommended for server-to-server)
    """
    if os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON"):
        info = json.loads(os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON"))
        creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    elif os.getenv("GOOGLE_REFRESH_TOKEN"):
        creds = Credentials(
            token=None,
            refresh_token=os.getenv("GOOGLE_REFRESH_TOKEN"),
            token_uri="https://oauth2.googleapis.com/token",
            client_id=os.getenv("GOOGLE_CLIENT_ID"),
            client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
            scopes=SCOPES,
        )
    else:
        raise RuntimeError("Missing Google credentials in environment variables.")

    return build("sheets", "v4", credentials=creds)


class LRRecord(BaseModel):
    lr_number: str
    current_status: str = "In Transit"
    owner: Optional[str] = ""
    origin: Optional[str] = ""
    destination: Optional[str] = ""
    eta_date: Optional[str] = ""
    pod_status: Optional[str] = "Pending"
    lr_date: Optional[str] = ""
    consignor: Optional[str] = ""
    consignee: Optional[str] = ""
    load_type: Optional[str] = "FTL"
    vehicle_no: Optional[str] = ""
    driver_name: Optional[str] = ""
    driver_mobile: Optional[str] = ""
    material_goods: Optional[str] = ""
    weight_kg: Optional[str] = ""
    eway_bill_no: Optional[str] = ""
    dispatch_date: Optional[str] = ""
    actual_delivery_date: Optional[str] = ""
    freight_amount: Optional[str] = ""
    booking_amount: Optional[str] = ""
    advance_amount: Optional[str] = ""
    remarks: Optional[str] = ""


def build_row_formulas(row_num: int):
    """Exact formulas from your spreadsheet for columns H, U, V, and Z."""
    h_formula = (
        f'=IF(A{row_num}="","",IF(COUNTIF($A$10:$A$509,A{row_num})>1,"Duplicate LR",'
        f'IF(B{row_num}="Cancelled","",IF(B{row_num}="","Set status",'
        f'IF(AND(B{row_num}="Delivered",NOT(ISNUMBER(T{row_num}))),"Add delivery date",'
        f'IF(AND(B{row_num}<>"Delivered",T{row_num}<>""),"Check delivery status",'
        f'IF(AND(ISNUMBER(T{row_num}),ISNUMBER(S{row_num}),T{row_num}<S{row_num}),"Check dates",'
        f'IF(NOT(ISNUMBER(S{row_num})),"Add dispatch date",'
        f'IF(NOT(ISNUMBER(F{row_num})),"Set ETA",'
        f'IF(G{row_num}="Disputed","Resolve POD",'
        f'IF(C{row_num}="","Assign owner","")))))))))))'
    )
    u_formula = (
        f'=IF(OR(A{row_num}="",B{row_num}="",B{row_num}="Cancelled",NOT(ISNUMBER(S{row_num}))),"",'
        f'IF(ISNUMBER(T{row_num}),IF(T{row_num}>=S{row_num},T{row_num}-S{row_num},""),'
        f'IF(OR(B{row_num}="Delivered",TODAY()<S{row_num}),"",TODAY()-S{row_num})))'
    )
    v_formula = (
        f'=IF(OR(A{row_num}="",B{row_num}="",B{row_num}="Cancelled"),"",'
        f'IF(NOT(ISNUMBER(F{row_num})),"Pending ETA",'
        f'IF(B{row_num}="Delivered",IF(ISNUMBER(T{row_num}),IF(T{row_num}>F{row_num},"Delayed","On Time"),"Missing delivery date"),'
        f'IF(T{row_num}<>"","Check delivery status",IF(TODAY()>F{row_num},"Overdue","On Track")))))'
    )
    z_formula = (
        f'=IF(OR(A{row_num}="",NOT(ISNUMBER(X{row_num}))),"",'
        f'IF(Y{row_num}="",X{row_num},IF(ISNUMBER(Y{row_num}),X{row_num}-Y{row_num},"")))'
    )
    return h_formula, u_formula, v_formula, z_formula


def to_number_or_str(val: Optional[str]):
    if not val or str(val).strip() == "":
        return ""
    try:
        num = float(val)
        return int(num) if num.is_integer() else num
    except ValueError:
        return val.strip()


@app.get("/", response_class=HTMLResponse)
async def serve_ui(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.get("/api/lrs")
async def list_lrs():
    """Fetches existing LR rows (Row 10 onwards) to populate the UI table & allow editing."""
    spreadsheet_id = os.getenv("SPREADSHEET_ID")
    if not spreadsheet_id:
        raise HTTPException(status_code=500, detail="SPREADSHEET_ID not configured.")

    try:
        service = get_sheets_service()
        result = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=f"'{SHEET_NAME}'!A10:AA509")
            .execute()
        )
        rows = result.get("values", [])
        records = []
        for idx, row in enumerate(rows, start=10):
            if not row or not row[0].strip():
                continue
            # Pad row to 27 columns (A through AA)
            padded = row + [""] * (27 - len(row))
            records.append({
                "row_num": idx,
                "lr_number": padded[0],
                "current_status": padded[1],
                "owner": padded[2],
                "origin": padded[3],
                "destination": padded[4],
                "eta_date": padded[5],
                "pod_status": padded[6],
                "needs_review": padded[7],
                "lr_date": padded[8],
                "consignor": padded[9],
                "consignee": padded[10],
                "load_type": padded[11],
                "vehicle_no": padded[12],
                "driver_name": padded[13],
                "driver_mobile": padded[14],
                "material_goods": padded[15],
                "weight_kg": padded[16],
                "eway_bill_no": padded[17],
                "dispatch_date": padded[18],
                "actual_delivery_date": padded[19],
                "transit_days": padded[20],
                "sla_status": padded[21],
                "freight_amount": padded[22],
                "booking_amount": padded[23],
                "advance_amount": padded[24],
                "balance_amount": padded[25],
                "remarks": padded[26],
            })
        return {"records": records}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/lrs")
async def upsert_lr(record: LRRecord):
    """
    If LR Number exists in A10:A509, updates that row.
    Otherwise, writes into the next empty row in A10:A509 while preserving formulas.
    """
    spreadsheet_id = os.getenv("SPREADSHEET_ID")
    if not spreadsheet_id:
        raise HTTPException(status_code=500, detail="SPREADSHEET_ID not configured.")

    try:
        service = get_sheets_service()
        col_a = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=f"'{SHEET_NAME}'!A10:A509")
            .execute()
            .get("values", [])
        )

        target_row = None
        action = "created"

        # Check if LR Number already exists (update mode) or find first blank row (insert mode)
        for i in range(500):
            cell_val = col_a[i][0].strip() if (i < len(col_a) and col_a[i]) else ""
            if cell_val.lower() == record.lr_number.strip().lower():
                target_row = 10 + i
                action = "updated"
                break
            if cell_val == "" and target_row is None:
                target_row = 10 + i

        if target_row is None:
            raise HTTPException(status_code=400, detail="Sheet capacity (500 rows) reached.")

        h_formula, u_formula, v_formula, z_formula = build_row_formulas(target_row)

        row_values = [
            record.lr_number.strip(),                     # A: LR Number
            record.current_status,                        # B: Current Status
            record.owner,                                 # C: Owner
            record.origin,                                # D: Origin
            record.destination,                           # E: Destination
            record.eta_date,                              # F: ETA Date
            record.pod_status,                            # G: POD Status
            h_formula,                                    # H: Needs Review (Formula)
            record.lr_date,                               # I: LR Date
            record.consignor,                             # J: Consignor
            record.consignee,                             # K: Consignee
            record.load_type,                             # L: Load Type
            record.vehicle_no,                            # M: Vehicle No.
            record.driver_name,                           # N: Driver Name
            record.driver_mobile,                         # O: Driver Mobile
            record.material_goods,                        # P: Material / Goods
            to_number_or_str(record.weight_kg),           # Q: Weight (kg)
            record.eway_bill_no,                          # R: E-Way Bill No.
            record.dispatch_date,                         # S: Dispatch Date
            record.actual_delivery_date,                  # T: Actual Delivery Date
            u_formula,                                    # U: Transit Days (Formula)
            v_formula,                                    # V: SLA / Delay Status (Formula)
            to_number_or_str(record.freight_amount),      # W: Freight Amount (₹)
            to_number_or_str(record.booking_amount),      # X: Booking Amount (₹)
            to_number_or_str(record.advance_amount),      # Y: Advance (₹)
            z_formula,                                    # Z: Balance (₹) (Formula)
            record.remarks,                               # AA: Remarks
        ]

        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{SHEET_NAME}'!A{target_row}:AA{target_row}",
            valueInputOption="USER_ENTERED",  # Ensures dates & formulas parse properly
            body={"values": [row_values]},
        ).execute()

        return {
            "status": "success",
            "action": action,
            "row": target_row,
            "lr_number": record.lr_number.strip(),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
