"""Finance calculations and real endpoint logic with synthetic data only."""
import ast
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
import uuid

from api.finance import (HEADERS, SHEET, amount, event_row, make_event, parse_events,
                         summary)
from api.reports import report_csv

LR = "BLR-2099-9001"
OTHER = "BLR-2099-9002"
TODAY = "2099-12-21"
NOW = "2099-12-21T09:00:00+00:00"

def record(lr=LR, status="Delivered", booking="243000", advance="223000"):
    return dict(lr_number=lr, current_status=status, lr_date="2099-12-01", origin="A",
                destination="B", vehicle_no="TEST-VEHICLE", consignor="Test customer",
                freight_amount="252000", others_amount="", booking_amount=booking,
                advance_amount=advance)


def event(kind, value, ref, lr=LR, day=TODAY, **extra):
    return dict(id=str(uuid.uuid4()), lr_number=lr, kind=kind, date=day,
                amount=str(value), reference=ref, note="", reverses="", **extra)


class FinanceTest(unittest.TestCase):
    def setUp(self):
        self.records = [record(), record(OTHER)]
        self.events = []

    def add(self, payload):
        e, created = make_event(payload, self.records, self.events, "1", TODAY, NOW)
        if created:
            self.events.append(e)
        return e, created

    def test_receivables_unknown_until_actual_invoice_and_excess_receipts(self):
        result = summary(self.records, self.events)["rows"][0]
        self.assertIsNone(result["receivable"])
        self.assertIsNone(result["payable"])
        self.add(event("customer_invoice", "297360", "INV-1"))
        self.add(event("customer_receipt", "150000.01", "PAY-1"))
        row = summary(self.records, self.events)["rows"][0]
        self.assertEqual(row["receivable"], "147359.99")
        self.assertEqual(row["gross_profit"], "9000.00")  # Cash, invoice/GST and margin are distinct.
        self.add(event("customer_receipt", "150000", "PAY-2"))
        row = summary(self.records, self.events)["rows"][0]
        self.assertEqual(row["receivable"], "-2640.01")
        self.assertIn("Customer credit / overpayment", row["flags"])

    def test_opening_and_historical_payment_never_double_count(self):
        with self.assertRaises(ValueError):
            self.add(event("transporter_payment", 100, "BANK-0"))
        self.add(event("transporter_opening", 223000, "OPENING", day="2099-12-20"))
        self.add(event("transporter_advance_match", 223000, "BANK-1", day="2099-12-19"))
        row = summary(self.records, self.events)["rows"][0]
        self.assertEqual(row["payable"], "20000.00")
        with self.assertRaises(ValueError):
            self.add(event("transporter_payment", 223000, "bank-1"))
        self.add(event("transporter_payment", "5000.55", "BANK-2"))
        row = summary(self.records, self.events)["rows"][0]
        self.assertEqual(row["payable"], "14999.45")
        self.records[0]["advance_amount"] = "228000.55"
        row = summary(self.records, self.events)["rows"][0]
        self.assertIsNone(row["payable"])
        self.assertIn("Advance changed since opening; reconcile", row["flags"])

    def test_lr_normalization_and_duplicate_reference_across_lrs(self):
        self.add(event("customer_receipt", 10, "BANK 123", lr="BLR 2099-9001"))
        self.assertEqual(self.events[0]["lr_number"], LR)
        with self.assertRaises(ValueError):
            self.add(event("customer_receipt", 10, "bank123", lr=OTHER))
        self.records += [record("BLR 2099-9001")]
        with self.assertRaises(ValueError):
            self.add(event("customer_invoice", 100, "INV-2"))
        self.assertEqual(summary(self.records, self.events)["duplicate_lrs"], [LR])

    def test_idempotent_retry_and_reversal(self):
        payload = event("customer_invoice", 100, "INV-1")
        original, created = self.add(payload)
        self.assertTrue(created)
        _, created = self.add(payload)
        self.assertFalse(created)
        with self.assertRaises(ValueError):
            self.add(dict(payload, amount="999"))
        rev = event("reverse", 0, "")
        rev["reverses"], rev["note"] = original["id"], "Incorrect invoice amount"
        self.add(rev)
        result = summary(self.records, self.events)
        self.assertIsNone(result["rows"][0]["invoice_total"])
        self.assertTrue(result["history"][1]["reversed"])
        with self.assertRaises(ValueError):
            self.add(dict(rev, id=str(uuid.uuid4())))
        self.add(event("customer_invoice", 110, "INV-1"))

    def test_risk_cases_and_dates(self):
        for value in ("-1", "1.001", "NaN", "1e10", "", "0", "1000000000"):
            with self.assertRaises(ValueError):
                amount(value)
        with self.assertRaises(ValueError):
            self.add(event("customer_receipt", 1, "R", day="2099-12-25"))
        self.records[0]["advance_amount"] = ""
        with self.assertRaises(ValueError):
            self.add(event("transporter_opening", 0, "OPEN"))
        self.records[0]["advance_amount"] = "0"
        self.add(event("transporter_opening", 0, "OPEN"))
        self.assertEqual(summary(self.records, self.events)["rows"][0]["payable"], "243000.00")
        with self.assertRaises(ValueError):
            self.add(event("transporter_payment", 1, "BEFORE", day="2099-12-20"))
        self.records[0]["current_status"] = "Cancelled"
        with self.assertRaises(ValueError):
            self.add(event("customer_receipt", 1, "NOT-ALLOWED"))

    def test_sheet_validation_and_atomic_deduplication(self):
        e, _ = self.add(event("customer_invoice", 100, "INV-1"))
        rows = [HEADERS, event_row(e), event_row(dict(e, recorded_at=NOW+"x"))]
        self.assertEqual(len(parse_events(rows)), 1)
        rows[-1][4] = "200"
        with self.assertRaises(ValueError):
            parse_events(rows)
        with self.assertRaises(ValueError):
            parse_events([["wrong header"]])
        e2 = dict(e, id=str(uuid.uuid4()), lr_number=OTHER)
        with self.assertRaises(ValueError):
            parse_events([HEADERS,event_row(e),event_row(e2)])


class HTTPError(Exception):
    def __init__(self,status_code,detail):
        self.status_code=status_code; self.detail=detail

class FinanceAPITest(unittest.TestCase):
    def setUp(self):
        self.user = dict(role="admin",user_id="1")
        self.active_records = [record()]
        self.data = None
        self.saved = []
        self.baseline = {k:os.environ.get(k) for k in ("FINANCE_DESK_ENABLED","SPREADSHEET_ID","FINANCE_SPREADSHEET_ID","SESSION_SECRET")}
        os.environ.update(FINANCE_DESK_ENABLED="true", SPREADSHEET_ID="synthetic-test", FINANCE_SPREADSHEET_ID="synthetic-test", SESSION_SECRET="synthetic-test-secret-not-used-live")
        owner=self
        class Fake:
            def spreadsheets(self):return self
            def values(self):return self
            def get(self,**kwargs):
                self.job=("values" if "range" in kwargs else "metadata",kwargs);return self
            def append(self,**kwargs):self.job=("append",kwargs);return self
            def batchUpdate(self,**kwargs):self.job=("batch",kwargs);return self
            def execute(self):
                kind,kw=self.job
                assert kw["spreadsheetId"]=="synthetic-test"
                if kind=="metadata":
                    return {"sheets": [] if owner.data is None else [{"properties":{"sheetId":1,"title":SHEET}}]}
                if kind=="values":
                    assert kw["range"]==f"'{SHEET}'!A1:J"
                    return {"values":deepcopy(owner.data)}
                if kind=="batch":
                    assert owner.data is None
                    requests=kw["body"]["requests"]
                    assert requests[0]["addSheet"]["properties"]["title"]==SHEET
                    owner.data=[[v["userEnteredValue"]["stringValue"] for v in requests[1]["updateCells"]["rows"][0]["values"]]]
                    owner.saved.append(kind);return {}
                if kind=="append":
                    assert kw["range"]==f"'{SHEET}'!A1:J"
                    assert kw["valueInputOption"]=="RAW"
                    owner.data.extend(deepcopy(kw["body"]["values"]));owner.saved.append(kind);return {}
                raise AssertionError("Unexpected Sheets operation")
        async def list_lrs(_):return {"records":deepcopy(owner.active_records)}
        names={"finance_enabled","require_finance_admin","finance_sheet_properties","finance_read_events",
               "finance_connection","get_finance","initialize_finance","record_finance_event","export_finance"}
        tree=ast.parse(Path("api/index.py").read_text())
        nodes=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
        for n in nodes:n.decorator_list=[]
        self.scope=dict(Request=object,FinanceEventRequest=object,os=os,uuid=uuid,datetime=datetime,timezone=timezone,
                        HTTPException=HTTPError,FINANCE_SHEET=SHEET,FINANCE_HEADERS=HEADERS,parse_events=parse_events,
                        finance_summary=summary,make_event=make_event,event_row=event_row,report_csv=report_csv,
                        get_current_user=lambda _:owner.user,get_sheets_service=Fake,list_lrs=list_lrs,entry_today=lambda:TODAY,
                        Response=lambda content,**kwargs:SimpleNamespace(content=content,**kwargs))
        exec(compile(ast.Module(body=nodes,type_ignores=[]),"<finance-api>","exec"),self.scope)
    def tearDown(self):
        for key,val in self.baseline.items():
            if val is None:os.environ.pop(key,None)
            else:os.environ[key]=val
    def call(self,name,*args):return asyncio.run(self.scope[name](*args,None) if name=="record_finance_event" else self.scope[name](None,*args))
    def test_admin_only_feature_and_isolation_guard(self):
        for user,code in ((None,401),({"role":"editor"},403),({"role":"visitor"},403)):
            self.user=user
            with self.assertRaises(HTTPError) as e:self.call("get_finance")
            self.assertEqual(e.exception.status_code,code)
        self.user={"role":"admin","user_id":"1"}
        os.environ["FINANCE_DESK_ENABLED"]="false"
        with self.assertRaises(HTTPError) as e:self.call("get_finance")
        self.assertEqual(e.exception.status_code,404)
        os.environ["FINANCE_DESK_ENABLED"]="true";os.environ["FINANCE_SPREADSHEET_ID"]="different"
        with self.assertRaises(HTTPError) as e:self.call("get_finance")
        self.assertEqual(e.exception.status_code,503)
        self.assertEqual(self.saved,[])
    def test_setup_and_append_are_isolated_from_lr_sheet(self):
        self.assertFalse(self.call("get_finance")["ready"])
        self.assertTrue(self.call("initialize_finance")["created"])
        self.assertFalse(self.call("initialize_finance")["created"])
        payload=event("customer_invoice",100,"SYNTHETIC")
        request=SimpleNamespace(model_dump=lambda:payload)
        self.assertTrue(self.call("record_finance_event",request)["created"])
        self.assertFalse(self.call("record_finance_event",request)["created"])
        self.assertEqual(self.call("get_finance")["rows"][0]["receivable"],"100.00")
        self.assertEqual(self.saved,["batch","append"])
        exported=self.call("export_finance","history")
        self.assertIn(b"SYNTHETIC",exported.content)

if __name__=="__main__":unittest.main()
