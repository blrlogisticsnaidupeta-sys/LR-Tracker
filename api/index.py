import os
import json
import secrets
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from google.oauth2.credentials import Credentials
from google.oauth2 import service_account
from googleapiclient.discovery import build
from vercel import blob

app = FastAPI()


@app.middleware("http")
async def prevent_stale_responses(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    return response

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
SHEET_NAME = "LR Traffic Tracker"
COOKIE_NAME = "blr_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 7  # 7 days


def get_serializer() -> URLSafeTimedSerializer:
    secret = os.getenv("SESSION_SECRET", "change-me-in-vercel-env")
    return URLSafeTimedSerializer(secret)


def get_current_user(request: Request) -> Optional[dict]:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        data = get_serializer().loads(token, max_age=SESSION_MAX_AGE)
        if data.get("role") in ("admin", "visitor"):
            return data
    except (BadSignature, SignatureExpired):
        return None
    return None


def get_sheets_service():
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


class LoginRequest(BaseModel):
    username: str
    password: str


class LRRecord(BaseModel):
    lr_number: str = ""
    is_new: bool = False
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
    others_amount: Optional[str] = ""
    remarks: Optional[str] = ""
    lr_image: Optional[str] = ""
    rc_book_image: Optional[str] = ""
    pan_card_image: Optional[str] = ""


def entry_today():
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()


def next_lr_number(existing, year):
    prefix = f"BLR-{year}-"
    numbers = []
    for value in existing:
        normalized = re.sub(r"\s+", "", str(value)).translate(str.maketrans("‐‑‒–—−", "------"))
        match = re.fullmatch(r"BLR-?\d{4}-(\d+)", normalized, re.IGNORECASE)
        if match:
            numbers.append(int(match.group(1)))
    return f"{prefix}{max(numbers, default=1000) + 1:04d}"


def build_row_formulas(row_num: int):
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


@app.post("/api/login")
async def login(creds: LoginRequest):
    admin_user = os.getenv("ADMIN_USER", "admin")
    admin_pass = os.getenv("ADMIN_PASS", "")
    visitor_user = os.getenv("VISITOR_USER", "visitor")
    visitor_pass = os.getenv("VISITOR_PASS", "")

    role = None
    if admin_pass and secrets.compare_digest(creds.username.strip(), admin_user) and secrets.compare_digest(creds.password, admin_pass):
        role = "admin"
    elif visitor_pass and secrets.compare_digest(creds.username.strip(), visitor_user) and secrets.compare_digest(creds.password, visitor_pass):
        role = "visitor"

    if not role:
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    token = get_serializer().dumps({"username": creds.username.strip(), "role": role})
    response = JSONResponse({"status": "success", "role": role})
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        secure=True,
        samesite="lax",
    )
    return response


@app.post("/api/logout")
async def logout():
    response = JSONResponse({"status": "success"})
    response.delete_cookie(COOKIE_NAME)
    return response


@app.get("/", response_class=HTMLResponse)
async def serve_ui(request: Request):
    user = get_current_user(request)
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "role": user["role"] if user else "",
            "username": user["username"] if user else "",
        },
    )


def sheet_date_for_form(value):
    """Use ISO dates for HTML date inputs, including Sheets date serials."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return (datetime(1899, 12, 30) + timedelta(days=value)).strftime("%Y-%m-%d")
        except (OverflowError, ValueError):
            return str(value)
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d-%b-%Y", "%d-%b-%y", "%d %b %Y", "%d %b %y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return text


@app.get("/api/lrs")
async def list_lrs(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    spreadsheet_id = os.getenv("SPREADSHEET_ID")
    if not spreadsheet_id:
        raise HTTPException(status_code=500, detail="SPREADSHEET_ID not configured.")

    try:
        service = get_sheets_service()
        result = (
            service.spreadsheets()
            .values()
            .get(
                spreadsheetId=spreadsheet_id,
                range=f"'{SHEET_NAME}'!A10:AE",
                valueRenderOption="UNFORMATTED_VALUE",
                dateTimeRenderOption="SERIAL_NUMBER",
            )
            .execute()
        )
        rows = result.get("values", [])
        records = []
        for idx, row in enumerate(rows, start=10):
            if not row or not str(row[0]).strip():
                continue
            padded = row[:31] + [""] * max(0, 31 - len(row))
            for column in (5, 8, 18, 19):
                padded[column] = sheet_date_for_form(padded[column])
            padded = [str(value) if value is not None else "" for value in padded]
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
                "others_amount": padded[26],
                "remarks": padded[27],
                "lr_image": padded[28],
                "rc_book_image": padded[29],
                "pan_card_image": padded[30],
            })
        return {
            "records": records,
            "role": user["role"],
            "next_lr_number": next_lr_number([row[0] for row in rows if row], entry_today()[:4]),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/lrs")
async def upsert_lr(record: LRRecord, request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Read-only visitor account cannot edit or add records.")

    spreadsheet_id = os.getenv("SPREADSHEET_ID")
    if not spreadsheet_id:
        raise HTTPException(status_code=500, detail="SPREADSHEET_ID not configured.")

    try:
        service = get_sheets_service()
        col_a = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=f"'{SHEET_NAME}'!A10:A")
            .execute()
            .get("values", [])
        )

        if record.is_new:
            record.lr_number = next_lr_number([row[0] for row in col_a if row], entry_today()[:4])
            record.lr_date = record.lr_date or entry_today()
        elif not record.lr_number.strip():
            raise HTTPException(status_code=400, detail="LR Number is required for an existing entry.")

        target_row = None
        action = "created"

        for i in range(max(500, len(col_a))):
            cell_val = str(col_a[i][0]).strip() if (i < len(col_a) and col_a[i]) else ""
            if not record.is_new and cell_val.lower() == record.lr_number.strip().lower():
                target_row = 10 + i
                action = "updated"
                break
            if cell_val == "" and target_row is None and i < 500:
                target_row = 10 + i

        if target_row is None:
            raise HTTPException(status_code=400, detail="Sheet capacity (500 rows) reached.")

        h_formula, u_formula, v_formula, z_formula = build_row_formulas(target_row)

        row_values = [
            record.lr_number.strip(),
            record.current_status,
            record.owner,
            record.origin,
            record.destination,
            record.eta_date,
            record.pod_status,
            h_formula,
            record.lr_date,
            record.consignor,
            record.consignee,
            record.load_type,
            record.vehicle_no,
            record.driver_name,
            record.driver_mobile,
            record.material_goods,
            to_number_or_str(record.weight_kg),
            record.eway_bill_no,
            record.dispatch_date,
            record.actual_delivery_date,
            u_formula,
            v_formula,
            to_number_or_str(record.freight_amount),
            to_number_or_str(record.booking_amount),
            to_number_or_str(record.advance_amount),
            z_formula,
            to_number_or_str(record.others_amount),
            record.remarks,
            record.lr_image,
            record.rc_book_image,
            record.pan_card_image,
        ]

        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{SHEET_NAME}'!A{target_row}:AE{target_row}",
            valueInputOption="USER_ENTERED",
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


@app.post("/api/lrs/image")
async def upload_lr_image(
    request: Request,
    lr_number: str = Form(...),
    image: UploadFile = File(...),
):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Read-only visitor account cannot upload images.")

    if image.content_type not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
        raise HTTPException(status_code=400, detail="Choose a JPEG, PNG, WebP, or GIF image.")

    max_size = 4 * 1024 * 1024
    content = await image.read(max_size + 1)
    if not content or len(content) > max_size:
        raise HTTPException(status_code=400, detail="Image must be between 1 byte and 4 MB.")

    try:
        lr_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", lr_number.strip()) or "lr"
        filename = Path(image.filename or "image").name
        filename = re.sub(r"[^A-Za-z0-9._-]+", "_", filename) or "image"
        uploaded = await blob.put_blob(
            f"lr-images/{lr_slug}/{uuid.uuid4().hex}-{filename}",
            content,
            access="public",
            content_type=image.content_type,
        )
        return {"status": "success", "url": uploaded.url, "pathname": uploaded.pathname}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Vercel Blob upload failed: {e}")
