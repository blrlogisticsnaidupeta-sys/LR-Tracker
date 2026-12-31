import os
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from google.oauth2.credentials import Credentials
from google.oauth2 import service_account
from googleapiclient.discovery import build
from vercel import blob
from api import drive_store as drive
from starlette.concurrency import run_in_threadpool
from api.invoice import build_invoice
from api.payment_routes import router as payment_router
from api.transporter_accounts import router as transporter_accounts_router
from api import tracking
from api import payments as invoice_payments
from api.export import export_csv
from api.reports import build_reports, report_csv, net_profit_report
from api.finance import (SHEET as FINANCE_SHEET, HEADERS as FINANCE_HEADERS, parse_events,
                         summary as finance_summary, make_event, event_row)
from api.expenses import (EXPENSE_SHEET, snapshot as expense_snapshot, validate_fields as validate_expense_fields,
                          make_append as make_expense_append, make_updates as make_expense_updates)
from api.lr_access import user_can_access_lr, next_assigned_lr, lr_identity, row_is_active
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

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
USERS_SHEET_NAME = "Users"
USER_HEADERS = ["UserId", "DisplayName", "Username", "PasswordHash", "Role", "Active"]
ALLOWED_ROLES = {"admin", "editor", "visitor"}
COOKIE_NAME = "blr_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 7  # 7 days
password_hasher = PasswordHasher()


def get_serializer() -> URLSafeTimedSerializer:
    secret = os.getenv("SESSION_SECRET", "change-me-in-vercel-env")
    return URLSafeTimedSerializer(secret)


def sheet_truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().casefold() in {"true", "1", "yes", "active"}


def read_users(service=None):
    spreadsheet_id = os.getenv("SPREADSHEET_ID")
    if not spreadsheet_id:
        raise RuntimeError("SPREADSHEET_ID not configured.")
    service = service or get_sheets_service()
    values = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=f"'{USERS_SHEET_NAME}'!A1:H", valueRenderOption="UNFORMATTED_VALUE")
        .execute()
        .get("values", [])
    )
    if not values or values[0][:len(USER_HEADERS)] != USER_HEADERS:
        raise RuntimeError(
            f"The {USERS_SHEET_NAME} tab must start with these headers: "
            + ", ".join(USER_HEADERS)
        )

    users = []
    for row_number, row in enumerate(values[1:], start=2):
        padded = row + [""] * max(0, 8 - len(row))
        if not any(str(value).strip() for value in padded):
            continue
        user_id = str(padded[0]).strip()
        username = str(padded[2]).strip().casefold()
        role = str(padded[4]).strip().casefold()
        if not user_id.isdecimal():
            raise RuntimeError(f"Users row {row_number} has a non-numeric UserId.")
        if role not in ALLOWED_ROLES:
            raise RuntimeError(f"Users row {row_number} has an invalid Role.")
        users.append({
            "user_id": user_id,
            "display_name": str(padded[1]).strip(),
            "username": username,
            "password_hash": str(padded[3]).strip(),
            "role": role,
            "active": sheet_truthy(padded[5]),
            "lr_from": str(padded[6]).strip(),
            "lr_to": str(padded[7]).strip(),
            "row_number": row_number,
        })
    return users


def get_current_user(request: Request) -> Optional[dict]:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        data = get_serializer().loads(token, max_age=SESSION_MAX_AGE)
        user_id = str(data.get("user_id", ""))
        if not user_id.isdecimal():
            return None
        return next(
            (user for user in read_users() if user["user_id"] == user_id and user["active"]),
            None,
        )
    except (BadSignature, SignatureExpired):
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


class UserCreate(BaseModel):
    display_name: str
    username: str
    password: str
    role: str


class UserUpdate(BaseModel):
    display_name: Optional[str] = None
    password: Optional[str] = None
    role: Optional[str] = None
    active: Optional[bool] = None


class FinanceEventRequest(BaseModel):
    id: str = Field(max_length=36)
    lr_number: str = Field(max_length=40)
    kind: str = Field(max_length=40)
    date: str = Field(max_length=10)
    amount: str = Field(max_length=15)
    reference: str = Field(default="", max_length=100)
    note: str = Field(default="", max_length=240)
    reverses: str = Field(default="", max_length=36)


class ExportRequest(BaseModel):
    filters: dict[str, str] = Field(default_factory=dict)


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
    received_copy: Optional[str] = ""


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
    username = creds.username.strip().casefold()
    user = next((item for item in read_users() if item["username"] == username and item["active"]), None)
    if not user or not user["password_hash"]:
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    try:
        password_hasher.verify(user["password_hash"], creds.password)
    except (VerificationError, InvalidHashError):
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    token = get_serializer().dumps({"user_id": user["user_id"]})
    response = JSONResponse({
        "status": "success",
        "role": user["role"],
        "display_name": user["display_name"],
    })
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


@app.get("/api/users")
async def list_users(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Only admins can manage users.")
    return {
        "users": [
            {key: item[key] for key in ("user_id", "display_name", "username", "role", "active")}
            for item in read_users()
        ]
    }


@app.post("/api/users")
async def create_user(account: UserCreate, request: Request):
    current_user = get_current_user(request)
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if current_user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Only admins can manage users.")

    display_name = account.display_name.strip()
    username = account.username.strip().casefold()
    role = account.role.strip().casefold()
    if not display_name:
        raise HTTPException(status_code=400, detail="Display name is required.")
    if not re.fullmatch(r"[a-z0-9._-]{3,64}", username):
        raise HTTPException(
            status_code=400,
            detail="Username must be 3–64 characters using letters, numbers, dots, underscores, or hyphens.",
        )
    if role not in ALLOWED_ROLES:
        raise HTTPException(status_code=400, detail="Role must be admin, editor, or visitor.")
    if len(account.password) < 12:
        raise HTTPException(status_code=400, detail="Password must be at least 12 characters.")

    spreadsheet_id = os.getenv("SPREADSHEET_ID")
    service = get_sheets_service()
    users = read_users(service)
    if any(item["username"] == username for item in users):
        raise HTTPException(status_code=409, detail="That username already exists.")
    user_id = max((int(item["user_id"]) for item in users), default=0) + 1
    service.spreadsheets().values().append(
        spreadsheetId=spreadsheet_id,
        range=f"'{USERS_SHEET_NAME}'!A:F",
        valueInputOption="RAW",
        insertDataOption="INSERT_ROWS",
        body={"values": [[
            user_id,
            display_name,
            username,
            password_hasher.hash(account.password),
            role,
            "TRUE",
        ]]},
    ).execute()
    return {
        "status": "success",
        "user": {
            "user_id": str(user_id),
            "display_name": display_name,
            "username": username,
            "role": role,
            "active": True,
        },
    }


@app.patch("/api/users/{user_id}")
async def update_user(user_id: str, updates: UserUpdate, request: Request):
    current_user = get_current_user(request)
    if not current_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if current_user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Only admins can manage users.")
    if not user_id.isdecimal():
        raise HTTPException(status_code=400, detail="UserId must be numeric.")

    spreadsheet_id = os.getenv("SPREADSHEET_ID")
    service = get_sheets_service()
    users = read_users(service)
    target = next((item for item in users if item["user_id"] == user_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")

    changes = updates.dict(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=400, detail="No changes were provided.")
    if "display_name" in changes:
        changes["display_name"] = str(changes["display_name"] or "").strip()
        if not changes["display_name"]:
            raise HTTPException(status_code=400, detail="Display name cannot be blank.")
    if "role" in changes:
        changes["role"] = str(changes["role"] or "").strip().casefold()
        if changes["role"] not in ALLOWED_ROLES:
            raise HTTPException(status_code=400, detail="Role must be admin, editor, or visitor.")
    if "password" in changes and changes["password"]:
        if len(changes["password"]) < 12:
            raise HTTPException(status_code=400, detail="Password must be at least 12 characters.")
        changes["password_hash"] = password_hasher.hash(changes.pop("password"))
    else:
        changes.pop("password", None)

    if target["user_id"] == current_user["user_id"] and (
        changes.get("role", target["role"]) != "admin"
        or changes.get("active", target["active"]) is False
    ):
        raise HTTPException(status_code=400, detail="Use another admin account to change your own access.")

    will_be_admin = changes.get("role", target["role"]) == "admin"
    will_be_active = changes.get("active", target["active"]) is True
    if target["role"] == "admin" and target["active"] and not (will_be_admin and will_be_active):
        other_active_admins = [
            item for item in users
            if item["user_id"] != user_id and item["role"] == "admin" and item["active"]
        ]
        if not other_active_admins:
            raise HTTPException(status_code=400, detail="At least one active admin account must remain.")

    row_values = [
        int(target["user_id"]),
        changes.get("display_name", target["display_name"]),
        target["username"],
        changes.get("password_hash", target["password_hash"]),
        changes.get("role", target["role"]),
        "TRUE" if changes.get("active", target["active"]) else "FALSE",
    ]
    service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id,
        range=f"'{USERS_SHEET_NAME}'!A{target['row_number']}:F{target['row_number']}",
        valueInputOption="RAW",
        body={"values": [row_values]},
    ).execute()
    return {
        "status": "success",
        "user": {
            "user_id": target["user_id"],
            "display_name": row_values[1],
            "username": target["username"],
            "role": row_values[4],
            "active": row_values[5] == "TRUE",
        },
    }


@app.get("/", response_class=HTMLResponse)
async def serve_ui(request: Request):
    user = get_current_user(request)
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "role": user["role"] if user else "",
            "username": user["display_name"] if user else "",
            "finance_enabled": finance_enabled(),
            "gps_tracking_enabled": tracking.enabled(),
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


def next_lr_for_user(user, rows):
    existing = [row[0] for row in rows if row]
    return (next_lr_number(existing, entry_today()[:4]) if user["role"] == "admin"
            else next_assigned_lr(user, existing, entry_today()[:4]))


def validate_new_lr(user, rows, supplied):
    value = str(supplied or "").strip() or next_lr_for_user(user, rows)
    if not value:
        raise HTTPException(status_code=403, detail="No available LR numbers in your assigned range. Enter an unused number in your range or contact your admin.")
    identity = lr_identity(value)
    if not identity or identity[0] is None:
        raise HTTPException(status_code=400, detail="Use LR Number format BLR-YYYY-NNNN.")
    value = f"BLR-{identity[0]}-{identity[1]:04d}"
    if not user_can_access_lr(user, value):
        raise HTTPException(status_code=403, detail="This LR is outside your assigned range.")
    if any(row and lr_identity(row[0]) == identity for row in rows):
        raise HTTPException(status_code=409, detail="That LR Number already exists. Enter an unused LR Number.")
    return value


@app.get("/api/lrs")
async def list_lrs(request: Request, include_payments: bool = False):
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
                range=f"'{SHEET_NAME}'!A10:AH",
                valueRenderOption="UNFORMATTED_VALUE",
                dateTimeRenderOption="SERIAL_NUMBER",
            )
            .execute()
        )
        rows = result.get("values", [])
        records = []
        for idx, row in enumerate(rows, start=10):
            if not row or not str(row[0]).strip() or not row_is_active(row):
                continue
            padded = row[:34] + [""] * max(0, 34 - len(row))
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
                "received_copy": padded[31],
                "created_by_user_id": str(padded[32]).strip(),
                "active_flag": str(padded[33]).strip().upper(),
            })
        records = [record for record in records if user_can_access_lr(user, record["lr_number"])]
        response = {
            "records": records,
            "role": user["role"],
            "next_lr_number": next_lr_for_user(user, rows),
            "can_create": user["role"] in {"admin", "editor"} and (user["role"] == "admin" or next_assigned_lr(user, [], entry_today()[:4]) is not None),
            "lr_access": {"from": user.get("lr_from", ""), "to": user.get("lr_to", ""), "unrestricted": user["role"] == "admin"},
        }
        if os.getenv("LR_DRIVE_ARCHIVE") == "1" and os.getenv("LR_DRIVE_OAUTH_JSON"):
            for record in records:
                for field in drive.FIELDS:
                    source = record[field]
                    if re.fullmatch(r"https://[A-Za-z0-9-]+[.]public[.]blob[.]vercel-storage[.]com/.+", source):
                        record[field+"_preview"] = drive.PREFIX + drive.key(record["lr_number"], source)
        if include_payments:
            try:
                saved=invoice_payments.read_sheet(service,spreadsheet_id)
                response['payments']=dict(ready=saved is not None,can_update=user['role']=='admin',
                    rows=invoice_payments.rows(records,saved or {},entry_today(),user['role']=='admin'))
            except Exception:
                response['payments_error']='Payment status could not be refreshed; submission filtering may be incomplete. Refresh to retry.'
        return response
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


async def load_report_data(request, month=""):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if month and month != "undated" and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise HTTPException(status_code=400, detail="Choose a valid report month.")
    ledger = await list_lrs(request)
    warning = ""
    try:
        expenses = get_sheets_service().spreadsheets().values().get(
            spreadsheetId=os.getenv("SPREADSHEET_ID"), range="'Expenses'!A1:AZ",
            valueRenderOption="UNFORMATTED_VALUE", dateTimeRenderOption="SERIAL_NUMBER",
        ).execute().get("values", [])
    except Exception:
        expenses = []
        warning = "Expenses could not be read. Check the Expenses tab name and spreadsheet access. LR reports remain available."
    accounts = read_users() if user["role"] == "admin" else None
    result = build_reports(ledger["records"], user, expenses, accounts, month,expenses_unavailable=bool(warning))
    result["expense_warning"] = warning
    return result


@app.get("/api/reports")
async def list_reports(request: Request, month: str = ""):
    return await load_report_data(request, month)


@app.get('/api/net-profit')
async def get_net_profit(request:Request,month:str=''):
    user=get_current_user(request)
    if not user:raise HTTPException(401,'Authentication required.')
    if user['role']!='admin':raise HTTPException(403,'Company net profit is restricted to admins.')
    if month and month!='undated' and not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])',month):raise HTTPException(400,'Choose a valid month.')
    ledger=await list_lrs(request)
    unavailable=False
    try:
        values=get_sheets_service().spreadsheets().values().get(spreadsheetId=os.getenv('SPREADSHEET_ID'),range="'Expenses'!A1:AZ",valueRenderOption='UNFORMATTED_VALUE',dateTimeRenderOption='SERIAL_NUMBER').execute().get('values',[])
    except Exception:values=[];unavailable=True
    return net_profit_report(ledger['records'],values,month,unavailable)


@app.get("/api/reports/export")
async def download_report(request: Request, report_id: str, month: str = ""):
    data = await load_report_data(request, month)
    item = next((item for item in data["reports"] if item["id"] == report_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="Report is not available for your role.")
    return Response(report_csv(item), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="Report-{item["id"]}-{month or "all-months"}.csv"'
    })


# This desk is disabled by default, including on Vercel preview deployments.
# Enable it explicitly only against an isolated test spreadsheet until reviewed.
def finance_enabled():
    return os.getenv("FINANCE_DESK_ENABLED", "").strip().casefold() in {"1", "true", "yes"}


def require_finance_admin(request):
    if not finance_enabled():
        raise HTTPException(status_code=404, detail="Finance desk is not enabled.")
    if len(os.getenv("SESSION_SECRET", "")) < 32:
        raise HTTPException(status_code=503, detail="Finance desk requires a configured secure session secret.")
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Finance desk is restricted to administrators.")
    return user


def finance_sheet_properties(service, spreadsheet_id):
    response = service.spreadsheets().get(
        spreadsheetId=spreadsheet_id, fields="sheets(properties(sheetId,title))"
    ).execute()
    return next((sheet["properties"] for sheet in response.get("sheets", [])
                 if sheet.get("properties", {}).get("title") == FINANCE_SHEET), None)


def finance_read_events(service, spreadsheet_id):
    if finance_sheet_properties(service, spreadsheet_id) is None:
        return None
    values = service.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id, range=f"'{FINANCE_SHEET}'!A1:J",
        valueRenderOption="UNFORMATTED_VALUE"
    ).execute().get("values", [])
    return parse_events(values)


def finance_connection():
    spreadsheet_id = os.getenv("SPREADSHEET_ID")
    if not spreadsheet_id:
        raise HTTPException(status_code=503, detail="Finance spreadsheet has not been configured.")
    # Extra isolation guard: test deployment must explicitly identify the
    # matching spreadsheet. No silent use of a production sheet.
    allowed = os.getenv("FINANCE_SPREADSHEET_ID", "")
    if not allowed or allowed != spreadsheet_id:
        raise HTTPException(status_code=503, detail="Finance desk is not configured for this spreadsheet.")
    return get_sheets_service(), spreadsheet_id


@app.get("/api/finance")
async def get_finance(request: Request):
    require_finance_admin(request)
    try:
        service, spreadsheet_id = finance_connection()
        events = finance_read_events(service, spreadsheet_id)
        ledger = await list_lrs(request)
        if events is None:
            return {"ready": False, "message": "Initialize a separate finance-event tab to start. The LR ledger will not be changed."}
        return {"ready": True, **finance_summary(ledger["records"], events)}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception:
        raise HTTPException(status_code=503, detail="Finance data could not be read. No balance has been assumed.")


@app.post("/api/finance/setup")
async def initialize_finance(request: Request):
    require_finance_admin(request)
    try:
        service, spreadsheet_id = finance_connection()
        existing = finance_read_events(service, spreadsheet_id)
        if existing is not None:
            return {"ready": True, "created": False}
        # Add tab and header atomically. Never overwrite a preexisting sheet.
        existing_ids = {x["properties"]["sheetId"] for x in service.spreadsheets().get(
            spreadsheetId=spreadsheet_id, fields="sheets(properties(sheetId))"
        ).execute().get("sheets", [])}
        sheet_id = uuid.uuid4().int % 2000000000 + 1
        while sheet_id in existing_ids:
            sheet_id = uuid.uuid4().int % 2000000000 + 1
        requests = [
            {"addSheet": {"properties": {"sheetId": sheet_id, "title": FINANCE_SHEET,
                                         "gridProperties": {"rowCount": 1000, "columnCount": len(FINANCE_HEADERS), "frozenRowCount": 1}}}},
            {"updateCells": {"start": {"sheetId": sheet_id, "rowIndex": 0, "columnIndex": 0},
                             "rows": [{"values": [{"userEnteredValue": {"stringValue": label},
                                                   "userEnteredFormat": {"textFormat": {"bold": True}}} for label in FINANCE_HEADERS]}],
                             "fields": "userEnteredValue,userEnteredFormat"}},
        ]
        service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id, body={"requests": requests}).execute()
        if finance_read_events(service, spreadsheet_id) is None:
            raise HTTPException(status_code=503, detail="Finance tab creation could not be verified. Refresh before trying again.")
        return {"ready": True, "created": True}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception:
        raise HTTPException(status_code=503, detail="Setup did not complete. Refresh and verify before trying again.")


@app.post("/api/finance/events")
async def record_finance_event(event: FinanceEventRequest, request: Request):
    user = require_finance_admin(request)
    try:
        service, spreadsheet_id = finance_connection()
        events = finance_read_events(service, spreadsheet_id)
        if events is None:
            raise HTTPException(status_code=409, detail="Initialize the finance tab before recording events.")
        ledger = await list_lrs(request)
        record, created = make_event(event.model_dump(), ledger["records"], events, user["user_id"],
                                     entry_today(), datetime.now(timezone.utc).isoformat(timespec="seconds"))
        if created:
            # RAW protects text references and notes from formula execution.
            service.spreadsheets().values().append(
                spreadsheetId=spreadsheet_id, range=f"'{FINANCE_SHEET}'!A1:J",
                valueInputOption="RAW", insertDataOption="INSERT_ROWS",
                body={"values": [event_row(record)]}
            ).execute()
            confirmed = finance_read_events(service, spreadsheet_id)
            if confirmed is None or not any(e["id"] == record["id"] for e in confirmed):
                raise HTTPException(status_code=503, detail="Entry outcome is uncertain. Refresh and check history; do not enter the payment again.")
        return {"status": "recorded", "id": record["id"], "created": created}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception:
        raise HTTPException(status_code=503, detail="Entry outcome is uncertain. Refresh and check history before retrying.")


@app.get("/api/finance/export")
async def export_finance(request: Request, report: str = "balances"):
    data = await get_finance(request)
    if not data["ready"]:
        raise HTTPException(status_code=409, detail="Finance tab has not been initialized.")
    if report == "balances":
        fields = ["lr_number", "lr_date", "status", "customer", "vehicle", "invoice_total",
                  "receipt_total", "receivable", "booking", "legacy_advance", "opening",
                  "matched_advance", "additional_paid", "payable", "gross_profit", "flags"]
        rows = [[("; ".join(row[field]) if field == "flags" else row[field]) for field in fields] for row in data["rows"]]
        numeric = list(range(5, 15))
    elif report == "history":
        fields = ["id", "lr_number", "kind", "date", "amount", "reference", "note", "actor",
                  "recorded_at", "reverses", "reversed"]
        rows = [[row[field] for field in fields] for row in data["history"]]
        numeric = [4]
    else:
        raise HTTPException(status_code=400, detail="Choose balances or history.")
    csv = report_csv({"columns": [f.replace("_", " ").title() for f in fields],
                      "rows": rows, "numeric_columns": numeric})
    return Response(csv, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="BLR-Finance-{report}-{entry_today()}.csv"'})


class ExpenseWriteRequest(BaseModel):
    schema_version: str = Field(min_length=64, max_length=64)
    fields: dict[str, str]
    version: Optional[str] = Field(default=None, max_length=64)


def read_expense_snapshot(service, spreadsheet_id):
    values = service.spreadsheets().values()
    args = {"spreadsheetId": spreadsheet_id, "range": f"'{EXPENSE_SHEET}'!A1:AZ",
            "dateTimeRenderOption": "SERIAL_NUMBER"}
    current = values.get(**args, valueRenderOption="UNFORMATTED_VALUE").execute().get("values", [])
    formulas = values.get(**args, valueRenderOption="FORMULA").execute().get("values", [])
    return expense_snapshot(current, formulas)


def expense_sheet_id(service, spreadsheet_id):
    sheets = service.spreadsheets().get(
        spreadsheetId=spreadsheet_id, fields="sheets(properties(sheetId,title))"
    ).execute().get("sheets", [])
    matches = [s["properties"]["sheetId"] for s in sheets if s["properties"]["title"] == EXPENSE_SHEET]
    if len(matches) != 1:
        raise ValueError("The existing Expenses tab was not found. No changes made.")
    return matches[0]


async def expense_lrs(request, data):
    if "lr" not in data["schema"]["positions"]:
        return []
    ledger = await list_lrs(request)
    return [r["lr_number"] for r in ledger["records"]]


@app.get("/api/expenses")
async def get_expenses(request: Request):
    require_finance_admin(request)
    try:
        service, spreadsheet_id = finance_connection()
        data = read_expense_snapshot(service, spreadsheet_id)
        data["lr_numbers"] = await expense_lrs(request, data)
        return {key:value for key,value in data.items() if key!="schema"}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception:
        raise HTTPException(status_code=503, detail="The Expenses sheet could not be read. No changes made.")


async def write_expense(request, payload, row_number=None):
    require_finance_admin(request)
    try:
        service, spreadsheet_id = finance_connection()
        current = read_expense_snapshot(service, spreadsheet_id)
        if current["schema_version"] != payload.schema_version:
            raise ValueError("Expense columns changed. Refresh before saving.")
        before = next((r for r in current["rows"] if r["row_number"] == row_number), None) if row_number is not None else None
        if row_number is not None and (not before or not before["editable"] or before["version"] != payload.version):
            raise ValueError("Expense row changed, is inactive or contains a formula. Refresh before editing.")
        if row_number is None and (not current["can_add"] or payload.version is not None):
            raise ValueError("Expense sheet has a formula or total row, or the form is stale. No append was attempted.")
        lrs = await expense_lrs(request, current)
        data = validate_expense_fields(payload.fields, current["schema"], entry_today(), lrs, before["fields"] if before else None)
        sheet_id = expense_sheet_id(service, spreadsheet_id)
        # Re-read immediately before writing; a sorted or edited row must not be overwritten.
        latest = read_expense_snapshot(service, spreadsheet_id)
        if latest["schema_version"] != current["schema_version"]:
            raise ValueError("Expense sheet headers changed. Refresh.")
        if before:
            check = next((r for r in latest["rows"] if r["row_number"] == row_number), None)
            if not check or check["version"] != before["version"]:
                raise ValueError("Expense row changed. Refresh and review.")
            changes = make_expense_updates(current["schema"], before["fields"], data, row_number, sheet_id)
            if not changes:
                return {"status":"unchanged"}
        else:
            if not latest["can_add"]:
                raise ValueError("Expense sheet changed. No append was attempted.")
            def identical(row):
                try:
                    from decimal import Decimal
                    return all(Decimal(row["fields"][k].replace(",","").replace("₹",""))==Decimal(v) if k=="amount" else row["fields"].get(k)==v for k,v in data.items())
                except (ArithmeticError, ValueError, KeyError):
                    return False
            if any(r["active"] and identical(r) for r in latest["rows"]):
                raise ValueError("An identical expense already exists. Review it before recording another; use a distinct reference or description for a legitimate separate expense.")
            changes = [make_expense_append(current["schema"], data, sheet_id)]
        service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id, body={"requests":changes}).execute()
        return {"status":"saved"}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception:
        raise HTTPException(status_code=503, detail="Save could not be confirmed. Refresh the expense list before retrying.")


@app.post("/api/expenses")
async def add_expense(payload: ExpenseWriteRequest, request: Request):
    return await write_expense(request, payload)


@app.patch("/api/expenses/{row_number}")
async def update_expense(row_number: int, payload: ExpenseWriteRequest, request: Request):
    return await write_expense(request, payload, row_number)


@app.post("/api/lrs/export")
async def download_lr_export(options: ExportRequest, request: Request):
    # The same fresh authorization as the ledger also protects direct export requests.
    data = await list_lrs(request)
    try:
        content = export_csv(data["records"], options.filters)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return Response(content, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="LR-Export-{entry_today()}.csv"'
    })


@app.get("/api/lrs/invoice")
async def download_invoice(request: Request, row_num: int, bill_to: str = "consignor"):
    if bill_to not in {"consignor", "consignee"}:
        raise HTTPException(status_code=400, detail="Choose consignor or consignee for billing.")
    data = await list_lrs(request)
    record = next((item for item in data["records"] if item["row_num"] == row_num), None)
    if record is None:
        raise HTTPException(status_code=404, detail="LR record no longer exists. Refresh the ledger.")
    try:
        content = build_invoice(record, bill_to, entry_today())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    filename = re.sub(r"[^A-Za-z0-9._-]+", "-", record["lr_number"])
    return Response(content, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="Invoice-{filename}.pdf"'
    })


@app.post("/api/lrs")
async def upsert_lr(record: LRRecord, request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if user["role"] not in {"admin", "editor"}:
        raise HTTPException(status_code=403, detail="Read-only visitor account cannot edit or add records.")

    spreadsheet_id = os.getenv("SPREADSHEET_ID")
    if not spreadsheet_id:
        raise HTTPException(status_code=500, detail="SPREADSHEET_ID not configured.")

    try:
        service = get_sheets_service()
        rows = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=f"'{SHEET_NAME}'!A10:AH")
            .execute()
            .get("values", [])
        )

        if record.is_new:
            record.lr_number = validate_new_lr(user, rows, record.lr_number)
            record.lr_date = record.lr_date or entry_today()
        elif not record.lr_number.strip():
            raise HTTPException(status_code=400, detail="LR Number is required for an existing entry.")

        if not user_can_access_lr(user, record.lr_number):
            raise HTTPException(status_code=403, detail="This LR is outside your assigned range.")
        target_row = None
        action = "created"
        created_by_user_id = user["user_id"] if record.is_new else ""
        if record.is_new:
            for i in range(500):
                row = rows[i] if i < len(rows) else []
                cell_value = str(row[0]).strip() if row else ""
                if not cell_value:
                    target_row = 10 + i
                    break
        else:
            for i, row in enumerate(rows):
                cell_value = str(row[0]).strip() if row else ""
                if cell_value.casefold() == record.lr_number.strip().casefold():
                    if not row_is_active(row):
                        raise HTTPException(status_code=404, detail="Active LR record not found.")
                    target_row = 10 + i
                    action = "updated"
                    padded_existing = row[:34] + [""] * max(0, 34 - len(row))
                    created_by_user_id = str(padded_existing[32]).strip()
                    break

        if target_row is None:
            if record.is_new:
                raise HTTPException(status_code=400, detail="Sheet capacity (500 rows) reached.")
            raise HTTPException(status_code=404, detail="LR record not found.")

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
            record.received_copy,
            int(created_by_user_id) if created_by_user_id else "",
            "A",
        ]

        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{SHEET_NAME}'!A{target_row}:AH{target_row}",
            valueInputOption="USER_ENTERED",
            body={"values": [row_values]},
        ).execute()

        return {
            "status": "success",
            "action": action,
            "row": target_row,
            "lr_number": record.lr_number.strip(),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/lrs/received-copy")
@app.post("/api/lrs/image")
async def upload_lr_image(
    request: Request,
    lr_number: str = Form(...),
    is_new: bool = Form(False),
    image: UploadFile = File(...),
):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if user["role"] not in {"admin", "editor"}:
        raise HTTPException(status_code=403, detail="Read-only visitor account cannot upload images.")

    if not user_can_access_lr(user, lr_number):
        raise HTTPException(status_code=403, detail="This LR is outside your assigned range.")
    if user["role"] in {"admin", "editor"}:
        spreadsheet_id = os.getenv("SPREADSHEET_ID")
        rows = (
            get_sheets_service()
            .spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=f"'{SHEET_NAME}'!A10:AH")
            .execute()
            .get("values", [])
        )
        if is_new:
            lr_number = validate_new_lr(user, rows, lr_number)
        else:
            if not any(row and row_is_active(row) and str(row[0]).strip().casefold() == lr_number.strip().casefold() for row in rows):
                raise HTTPException(status_code=404, detail="Active LR record not found.")

    received_copy = request.url.path == "/api/lrs/received-copy"
    allowed_types = {"image/jpeg", "image/png", "image/webp", "image/gif"}
    if received_copy:
        allowed_types.add("application/pdf")
    if image.content_type not in allowed_types:
        message = "Choose a PDF, JPEG, PNG, WebP, or GIF file." if received_copy else "Choose a JPEG, PNG, WebP, or GIF image."
        raise HTTPException(status_code=400, detail=message)

    max_size = 4 * 1024 * 1024
    content = await image.read(max_size + 1)
    if not content or len(content) > max_size:
        raise HTTPException(status_code=400, detail="Image must be between 1 byte and 4 MB.")

    try:
        lr_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", lr_number.strip()) or "lr"
        filename = Path(image.filename or "image").name
        filename = re.sub(r"[^A-Za-z0-9._-]+", "_", filename) or "image"
        if os.getenv("LR_DRIVE_UPLOADS") == "1":
            token = drive.key(lr_number, uuid.uuid4().hex)
            try:
                await run_in_threadpool(lambda: drive.save(drive.service(), lr_number, token,
                                                          filename, content, image.content_type))
            except Exception:
                return JSONResponse({"detail":"Private Drive upload failed. Retry before saving."}, status_code=502)
            return {"status":"success", "url":drive.PREFIX + token, "pathname":filename}
        uploaded = await blob.put_blob(
            f"{'received-copies' if received_copy else 'lr-images'}/{lr_slug}/{uuid.uuid4().hex}-{filename}",
            content,
            access="public",
            content_type=image.content_type,
        )
        return {"status": "success", "url": uploaded.url, "pathname": uploaded.pathname}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Vercel Blob upload failed: {e}")


app.include_router(payment_router(lambda request: get_current_user(request), list_lrs,
                                  lambda: get_sheets_service(), entry_today))

app.include_router(tracking.router(lambda request: get_current_user(request), lambda: get_sheets_service()))
app.include_router(transporter_accounts_router(lambda request: get_current_user(request), list_lrs,
                                               lambda: get_sheets_service()))


@app.get("/api/lr-file/{token}")
async def private_attachment(request: Request, token: str):
    if not re.fullmatch("[a-f0-9]{64}", token):
        raise HTTPException(404)
    ledger = await list_lrs(request)
    for row in ledger["records"]:
        for field in drive.FIELDS:
            source = row.get(field, "")
            lr = row["lr_number"]
            if source != drive.PREFIX + token:
                if not (os.getenv("LR_DRIVE_ARCHIVE") == "1" and source.startswith("https://")
                        and drive.key(lr, source) == token):
                    continue
            try:
                data, mime = await run_in_threadpool(lambda: drive.read(drive.service(), lr, source))
            except Exception:
                raise HTTPException(502, "Private file unavailable")
            return Response(data, media_type=mime, headers={"X-Content-Type-Options":"nosniff",
                            "Content-Security-Policy":"sandbox", "Content-Disposition":"inline"})
    raise HTTPException(404)


@app.get("/api/admin/drive-check")
async def drive_check(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(401)
    if user["role"] != "admin":
        raise HTTPException(403)
    state = "missing"
    if os.getenv("LR_DRIVE_OAUTH_JSON"):
        try:
            await run_in_threadpool(drive.service)
            state = "verified"
        except Exception:
            # Provider errors can contain sensitive metadata.
            state = "failed"
    return {"connection": state, "uploads": os.getenv("LR_DRIVE_UPLOADS") == "1",
            "archive": os.getenv("LR_DRIVE_ARCHIVE") == "1"}
