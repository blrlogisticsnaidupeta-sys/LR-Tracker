"""HTTP and rendered-page integration against a fake Sheets service.

Run with the app requirements installed. Never uses real Google credentials.
"""
from copy import deepcopy
import os
import unittest
from unittest.mock import patch
import uuid

try:
    from fastapi.testclient import TestClient
    from api import index
except (ImportError, RuntimeError):
    TestClient = None

from api.finance import HEADERS, SHEET


@unittest.skipIf(TestClient is None, "Install requirements.txt to run HTTP integration")
class FinanceHttpTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "FINANCE_DESK_ENABLED":"true", "FINANCE_SPREADSHEET_ID":"synthetic-only",
            "SPREADSHEET_ID":"synthetic-only", "SESSION_SECRET":"synthetic-test-key-not-used-in-production-123"
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.data = None
        self.writes = []
        self.lr = "BLR-2099-9001"
        row=[""]*34
        for k,v in {0:self.lr,1:"Delivered",2:"Test",3:"A",4:"B",8:"2026-12-01",9:"Example customer",
                    12:"TEST-VEHICLE",22:252000,23:243000,24:223000,25:20000,32:"1",33:"A"}.items():row[k]=v
        self.rows=[row]
        owner=self
        class Fake:
            def spreadsheets(self):return self
            def values(self):return self
            def get(self,**kwargs):self.op=("read" if "range" in kwargs else "meta",kwargs);return self
            def batchUpdate(self,**kwargs):self.op=("setup",kwargs);return self
            def append(self,**kwargs):self.op=("append",kwargs);return self
            def execute(self):
                op,args=self.op
                assert args["spreadsheetId"]=="synthetic-only"
                if op=="meta": return {"sheets": [] if owner.data is None else [{"properties":{"sheetId":12,"title":SHEET}}]}
                if op=="read":
                    if args["range"]==f"'{SHEET}'!A1:J": return {"values":deepcopy(owner.data)}
                    if args["range"]=="'LR Traffic Tracker'!A10:AH":return {"values":deepcopy(owner.rows)}
                    raise AssertionError("Unexpected sheet read")
                if op=="setup":
                    assert owner.data is None
                    req=args["body"]["requests"]
                    assert req[0]["addSheet"]["properties"]["title"]==SHEET
                    owner.data=[[v["userEnteredValue"]["stringValue"] for v in req[1]["updateCells"]["rows"][0]["values"]]]
                if op=="append":
                    assert args["range"]==f"'{SHEET}'!A1:J"
                    assert args["valueInputOption"]=="RAW"
                    owner.data.extend(deepcopy(args["body"]["values"]))
                owner.writes.append(op);return {}
        service_patch=patch.object(index,"get_sheets_service",Fake);service_patch.start();self.addCleanup(service_patch.stop)
        pw=index.password_hasher.hash("synthetic-only-password")
        self.users=[dict(user_id="1",username="test-admin",display_name="Test admin",role="admin",active=True,password_hash=pw),
                    dict(user_id="2",username="test-editor",display_name="Test editor",role="editor",active=True,password_hash=pw,lr_from="9001",lr_to="9001")]
        user_patch=patch.object(index,"read_users",lambda *a:deepcopy(self.users));user_patch.start();self.addCleanup(user_patch.stop)
        self.client=TestClient(index.app,base_url="https://testserver")

    def login(self, name):
        result=self.client.post("/api/login",json={"username":name,"password":"synthetic-only-password"})
        self.assertEqual(result.status_code,200,result.text)

    def test_rendered_admin_workflow(self):
        self.assertEqual(self.client.get("/api/finance").status_code,401)
        self.login("test-admin")
        page=self.client.get("/")
        self.assertEqual(page.status_code,200)
        self.assertIn('id="financePanel"',page.text)
        self.assertIn("Finance desk",page.text)
        self.assertFalse(self.client.get("/api/finance").json()["ready"])
        self.assertEqual(self.writes,[])
        self.assertTrue(self.client.post("/api/finance/setup",json={}).json()["created"])
        self.assertEqual(self.data,[HEADERS])
        payload={"id":str(uuid.uuid4()),"lr_number":self.lr,"kind":"transporter_opening","date":"2026-12-20",
                 "amount":"223000","reference":"SYNTHETIC-OPEN","note":""}
        result=self.client.post("/api/finance/events",json=payload)
        self.assertEqual(result.status_code,200,result.text)
        payload=dict(payload,id=str(uuid.uuid4()),kind="transporter_payment",date="2026-12-21",amount="5000",reference="SYNTHETIC-PAY")
        self.assertEqual(self.client.post("/api/finance/events",json=payload).status_code,200)
        self.assertFalse(self.client.post("/api/finance/events",json=payload).json()["created"])
        payload=dict(payload,id=str(uuid.uuid4()),kind="customer_invoice",amount="297360",reference="SYNTHETIC-INV")
        self.assertEqual(self.client.post("/api/finance/events",json=payload).status_code,200)
        payload=dict(payload,id=str(uuid.uuid4()),kind="customer_receipt",amount="50000",reference="SYNTHETIC-RECEIPT")
        self.assertEqual(self.client.post("/api/finance/events",json=payload).status_code,200)
        row=self.client.get("/api/finance").json()["rows"][0]
        self.assertEqual(row["receivable"],"247360.00")
        self.assertEqual(row["payable"],"15000.00")
        self.assertEqual(self.rows[0][24],223000)
        self.assertIn("SYNTHETIC-RECEIPT",self.client.get("/api/finance/export?report=history").text)
        self.assertEqual(self.writes,["setup","append","append","append","append"])

    def test_editor_and_disabled_preview_cannot_access_finance(self):
        self.login("test-editor")
        self.assertNotIn('id="financePanel"',self.client.get("/").text)
        self.assertEqual(self.client.get("/api/finance").status_code,403)
        self.assertEqual(self.client.post("/api/finance/setup",json={}).status_code,403)
        self.login("test-admin")
        with patch.dict(os.environ,FINANCE_DESK_ENABLED="false"):
            self.assertNotIn('id="financePanel"',self.client.get("/").text)
            self.assertEqual(self.client.get("/api/finance").status_code,404)
        self.assertEqual(self.writes,[])


if __name__=="__main__":unittest.main()
