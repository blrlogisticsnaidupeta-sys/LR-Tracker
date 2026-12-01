import os
import json
import secrets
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
from googleapiclient.http import MediaIoBaseUpload
from io import BytesIO

app = FastAPI()

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]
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


def get_drive_service():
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

    return build("drive", "v3", credentials=creds)


class LoginRequest(BaseModel):
    username: str
    password: str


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
            .get(spreadsheetId=spreadsheet_id, range=f"'{SHEET_NAME}'!A10:AA509")
            .execute()
        )
        rows = result.get("values", [])
        records = []
        for idx, row in enumerate(rows, start=10):
            if not row or not row[0].strip():
                continue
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
        return {"records": records, "role": user["role"]}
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
            .get(spreadsheetId=spreadsheet_id, range=f"'{SHEET_NAME}'!A10:A509")
            .execute()
            .get("values", [])
        )

        target_row = None
        action = "created"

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
            record.remarks,
        ]

        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{SHEET_NAME}'!A{target_row}:AA{target_row}",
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

    folder_id = os.getenv("GOOGLE_DRIVE_FOLDER_ID")
    if not folder_id:
        raise HTTPException(status_code=500, detail="GOOGLE_DRIVE_FOLDER_ID not configured.")
    if image.content_type not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
        raise HTTPException(status_code=400, detail="Choose a JPEG, PNG, WebP, or GIF image.")

    content = await image.read(10 * 1024 * 1024 + 1)
    if not content or len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Image must be between 1 byte and 10 MB.")

    try:
        drive = get_drive_service()
        created = drive.files().create(
            body={
                "name": f"{lr_number.strip()} - {Path(image.filename or 'image').name}",
                "mimeType": image.content_type,
                "parents": [folder_id],
            },
            media_body=MediaIoBaseUpload(BytesIO(content), mimetype=image.content_type),
            fields="id, name, webViewLink",
        ).execute()
        return {"status": "success", "file": created}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Drive upload failed: {e}")
