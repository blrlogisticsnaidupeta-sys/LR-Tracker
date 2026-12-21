"""Conservative schema-aware edits to the existing Expenses sheet.

No header changes, no row deletion, no rewriting formula or unrecognized cells.
Rows are checked against their latest content before an update.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from api.lr_access import lr_identity
from api.reports import normalize

EXPENSE_SHEET = "Expenses"
ALIASES = {
    "date": {"date","expensedate","transactiondate"},
    "amount": {"amount","expenseamount","totalamount","amountinr","amountpaid"},
    "category": {"category","expensetype","expensecategory","head","expensehead"},
    "description": {"description","desciption","particulars","details"},
    "lr": {"lr","lrno","lrnumber","lorryreceiptnumber"},
    "payee": {"payee","paidto","vendor","supplier","beneficiary"},
    "reference": {"reference","ref","referenceno","referencenumber","transactionreference","paymentreference","invoiceno","billno","voucher","voucherno","utr"},
    "notes": {"notes","note","remarks","remark"},
    "active": {"activeflag","activeinactiveflag","isactive","active"},
}
ACTIVE = {"a","true","1","active","yes"}
EPOCH = date(1899, 12, 30)


def cell(row, index):
    return row[index] if index is not None and index < len(row) and row[index] is not None else ""


def detect_schema(values):
    candidates = []
    for i, row in enumerate(values[:10]):
        matches = {k:[j for j,h in enumerate(row) if normalize(h) in names] for k,names in ALIASES.items()}
        if matches["date"] and matches["amount"] and (matches["description"] or matches["category"]):
            score = sum(bool(cols) for cols in matches.values())
            candidates.append((score, i, matches, row))
    if not candidates:
        raise ValueError("Expenses headers must include Date, Amount and Description or Category. No changes made.")
    best = max(c[0] for c in candidates)
    choices = [c for c in candidates if c[0] == best]
    if len(choices) != 1:
        raise ValueError("Multiple possible expense headers. No changes made.")
    _, i, matches, headers = choices[0]
    if any(len(cols)>1 for cols in matches.values()):
        raise ValueError("Duplicate expense column names. No changes made.")
    positions = {k:cols[0] for k,cols in matches.items() if cols}
    return {"header_row":i+1,"headers":list(headers),"positions":positions}


def date_order(values, schema):
    idx=schema["positions"]["date"]
    dates=[str(cell(r,idx)).strip().split("/") for r in values[schema["header_row"]:]
           if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}",str(cell(r,idx)).strip())]
    dmy=any(int(p[0])>12 for p in dates);mdy=any(int(p[1])>12 for p in dates)
    return "mdy" if mdy and not dmy else "dmy" if dmy and not mdy else "unknown"


def iso_display(value, order):
    if isinstance(value,(float,int)) and not isinstance(value,bool):
        try: return (EPOCH+timedelta(days=int(value))).isoformat()
        except (OverflowError,ValueError): return ""
    raw=str(value).strip()
    formats=["%Y-%m-%d","%d-%b-%y","%d-%b-%Y","%d-%m-%Y","%Y-%m-%d %H:%M:%S"]
    if order=="mdy":formats.append("%m/%d/%Y")
    elif order=="dmy":formats.append("%d/%m/%Y")
    for fmt in formats:
        try:return datetime.strptime(raw,fmt).date().isoformat()
        except ValueError:pass
    return ""


def token(schema, row_number, row, formula_row):
    data=[schema["header_row"],schema["headers"],row_number,row,formula_row]
    return hashlib.sha256(json.dumps(data,ensure_ascii=False,separators=(",",":"),default=str).encode()).hexdigest()


def text_value(value):
    return str(value if value is not None else "").strip()


def snapshot(values, formulas):
    schema = detect_schema(values)
    # Headers must be literal; fail closed if two independent reads disagree.
    header = schema["header_row"]
    if len(formulas)<header or list(formulas[header-1])!=schema["headers"]:
        raise ValueError("Expense headers changed while loading. Refresh before editing.")
    pos=schema["positions"];order=date_order(values,schema);rows=[]
    has_formulas=any(isinstance(v,str) and v.startswith("=") for row in formulas[header:] for v in row)
    for i,row in enumerate(values[header:],start=header+1):
        if not any(text_value(v) for v in row):continue
        frow=formulas[i-1] if i<=len(formulas) else []
        fields={k:text_value(cell(row,j)) for k,j in pos.items() if k!="active"}
        fields["date"]=iso_display(cell(row,pos["date"]),order)
        raw_date=text_value(cell(row,pos["date"]))
        descriptive=fields.get("description","") or fields.get("category","")
        summary=bool(re.fullmatch(r"(?:grand\s+)?(?:sub\s*)?total(?:\s+expenses)?",descriptive,re.I))
        if summary or not (raw_date or (fields.get("amount") and descriptive)):continue
        is_active="active" not in pos or normalize(cell(row,pos["active"])) in ACTIVE
        # Refuse to edit formula-backed values. Unrecognized cells are left untouched.
        formula_backed=any(isinstance(cell(frow,j),str) and cell(frow,j).startswith("=") for j in pos.values())
        rows.append({"row_number":i,"version":token(schema,i,row,frow),"fields":fields,
                     "date_original":raw_date,"editable":is_active and not formula_backed,
                     "active":is_active})
    display_fields=[{"key":k,"label":str(schema["headers"][j])} for k,j in sorted(pos.items(),key=lambda p:p[1]) if k!="active"]
    schema_version=hashlib.sha256(json.dumps([header,schema["headers"]],default=str).encode()).hexdigest()
    return {"schema":schema,"schema_version":schema_version,"fields":display_fields,"rows":list(reversed(rows)),
            # An append after a formula/summary line can break totals. Fail closed instead of guessing.
            "can_add":not has_formulas and not any(re.fullmatch(r"(?:grand\s+)?(?:sub\s*)?total(?:\s+expenses)?",text_value(v),re.I) for row in values[header:] for v in row)}


def validate_fields(fields, schema, today, lr_numbers, previous=None):
    pos=schema["positions"]; allowed=set(pos)-{"active"}
    if set(fields)!=allowed:
        raise ValueError("Expense fields do not match the current sheet headers. Refresh first.")
    data={k:text_value(v) for k,v in fields.items()}
    try:
        day=date.fromisoformat(data["date"])
        if day.isoformat()!=data["date"] or day>date.fromisoformat(today) or day.year<2000:raise ValueError
    except ValueError:raise ValueError("Enter an actual expense date no later than today.")
    val=data["amount"].replace(",","").replace("₹","").strip()
    try:
        if not re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?",val):raise InvalidOperation
        amount=Decimal(val)
        if amount<=0:raise InvalidOperation
    except (InvalidOperation,ValueError):raise ValueError("Enter a positive rupee amount with at most two decimal places.")
    if not (data.get("description") or data.get("category")):
        raise ValueError("Enter a description or category.")
    for k,v in data.items():
        if k in ("date","amount"):continue
        if len(v)>300 or any(ord(c)<32 for c in v):raise ValueError("Text must be 300 characters or fewer, without control characters.")
    if data.get("lr"):
        identity=lr_identity(data["lr"])
        matches=[lr for lr in lr_numbers if lr_identity(lr)==identity]
        if len(matches)!=1 and (not previous or data["lr"]!=previous.get("lr")):
            raise ValueError("Select a unique active LR or leave LR blank for overhead expenses.")
        if len(matches)==1:data["lr"]=matches[0]
    data["amount"]=format(amount,".2f")
    return data


def cell_data(key, value):
    if key=="date":
        return {"userEnteredValue":{"numberValue":(date.fromisoformat(value)-EPOCH).days},
                "userEnteredFormat":{"numberFormat":{"type":"DATE","pattern":"dd/mm/yyyy"}}}
    if key=="amount":
        return {"userEnteredValue":{"numberValue":float(Decimal(value))}}
    return {"userEnteredValue":{"stringValue":value}} if value else {}


def make_append(schema, data, sheet_id):
    values=[{} for _ in schema["headers"]]
    for key,idx in schema["positions"].items():
        values[idx]=cell_data(key,"A" if key=="active" else data[key])
    return {"appendCells":{"sheetId":sheet_id,"rows":[{"values":values}],"fields":"userEnteredValue,userEnteredFormat.numberFormat"}}


def make_updates(schema, before, data, row_number, sheet_id):
    updates=[]
    for key, value in data.items():
        old=before.get(key,"")
        # Compare only editable fields; do not touch other data or formulas.
        if key=="amount":
            try:
                if Decimal(old.replace(",","").replace("₹","").strip())==Decimal(value):continue
            except (InvalidOperation,ValueError):pass
        elif old==value:continue
        cellval=cell_data(key,value)
        fields="userEnteredValue,userEnteredFormat.numberFormat" if key=="date" else "userEnteredValue"
        updates.append({"updateCells":{"start":{"sheetId":sheet_id,"rowIndex":row_number-1,"columnIndex":schema["positions"][key]},
                                        "rows":[{"values":[cellval]}],"fields":fields}})
    return updates
