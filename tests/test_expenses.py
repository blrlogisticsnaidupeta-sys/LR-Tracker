"""Expense editing against synthetic Sheets, including real FastAPI entry points."""
from copy import deepcopy
import os
import unittest
from unittest.mock import patch
from api.expenses import snapshot, validate_fields, make_append, make_updates
from api.reports import expense_data

try:
    from fastapi.testclient import TestClient
    from api import index
except ImportError:
    TestClient=None


class ExpenseSchemaTest(unittest.TestCase):
    def test_title_row_and_misspelling(self):
        values=[["Expenses register"],["Date","Desciption","Amount","Extra"],[46382,"Example courier",200,"preserve"]]
        result=snapshot(values,values)
        self.assertEqual(result["schema"]["header_row"],2)
        self.assertEqual(result["schema"]["positions"],{"date":0,"amount":2,"description":1})
        row=result["rows"][0]
        fields=dict(row["fields"],date="2026-12-20",amount="350",description="Correction")
        data=validate_fields(fields,result["schema"],"2026-12-21",[])
        changes=make_updates(result["schema"],row["fields"],data,3,8)
        self.assertNotIn(3,[r["updateCells"]["start"]["columnIndex"] for r in changes])
        self.assertEqual(make_append(result["schema"],data,8)["appendCells"]["rows"][0]["values"][3],{})
        self.assertEqual(make_append(result["schema"],data,8)["appendCells"]["rows"][0]["values"][0]["userEnteredFormat"]["numberFormat"]["type"],"DATE")

    def test_formula_and_summary_protected(self):
        values=[["Date","Description","Amount"],["2026-12-01","Sample",100],["2026-12-02","Formula",200],["","Total",300]]
        formulas=deepcopy(values);formulas[2][2]="=10*20";formulas[3][2]="=SUM(C2:C3)"
        result=snapshot(values,formulas)
        self.assertFalse(result["can_add"])
        self.assertEqual(len(result["rows"]),2)
        self.assertFalse(result["rows"][0]["editable"])
        self.assertTrue(result["rows"][1]["editable"])

    def test_invalid_schema_and_fields(self):
        with self.assertRaises(ValueError):snapshot([["Date","Description","Amount","Amount"]],[["Date","Description","Amount","Amount"]])
        values=[["Date","Description","Amount","LR No"]]
        result=snapshot(values,values)
        fields={"date":"2026-12-21","amount":"100","description":"Sample","lr":"BLR-2026-9001"}
        with self.assertRaises(ValueError):validate_fields(fields,result["schema"],"2026-12-21",[])
        self.assertEqual(validate_fields(fields,result["schema"],"2026-12-21",["BLR-2026-9001"])["amount"],"100.00")
        with self.assertRaises(ValueError):validate_fields(dict(fields,amount="-5"),result["schema"],"2026-12-21",["BLR-2026-9001"])

    def test_ambiguous_slash_dates_not_guessed(self):
        values=[["Date","Description","Amount"],["12/1/2026","Sample",200]]
        row=snapshot(values,values)["rows"][0]
        self.assertEqual(row["fields"]["date"],"")
        self.assertEqual(row["date_original"],"12/1/2026")


@unittest.skipIf(TestClient is None,"Install app requirements")
class ExpenseHTTPTest(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{"FINANCE_DESK_ENABLED":"true","FINANCE_SPREADSHEET_ID":"synthetic-expenses","SPREADSHEET_ID":"synthetic-expenses","SESSION_SECRET":"synthetic-test-key-not-used-in-production-456"})
        self.env.start();self.addCleanup(self.env.stop)
        self.values=[["Expense ledger"],["Date","Description","Amount","Private extension","Remarks"],
                     ["2026-12-01","Sample courier",200,"preserve existing","old note"]]
        self.formulas=deepcopy(self.values)
        self.writes=[]
        owner=self
        class Fake:
            def spreadsheets(self):return self
            def values(self):return self
            def get(self,**kwargs):self.op=("get",kwargs);return self
            def batchUpdate(self,**kwargs):self.op=("write",kwargs);return self
            def execute(self):
                op,args=self.op
                assert args["spreadsheetId"]=="synthetic-expenses"
                if op=="get":
                    if "range" not in args:return {"sheets":[{"properties":{"sheetId":7,"title":"Expenses"}}]}
                    assert args["range"]=="'Expenses'!A1:AZ"
                    return {"values":deepcopy(owner.formulas if args.get("valueRenderOption")=="FORMULA" else owner.values)}
                owner.writes.append(deepcopy(args["body"]))
                for req in args["body"]["requests"]:
                    if "appendCells" in req:
                        app=req["appendCells"];assert app["sheetId"]==7
                        vals=[next(iter(c.get("userEnteredValue",{}).values()),"") for c in app["rows"][0]["values"]]
                        owner.values.append(vals);owner.formulas.append(deepcopy(vals))
                    else:
                        up=req["updateCells"];assert up["start"]["sheetId"]==7
                        r,c=up["start"]["rowIndex"],up["start"]["columnIndex"]
                        val=next(iter(up["rows"][0]["values"][0].get("userEnteredValue",{}).values()),"")
                        owner.values[r][c]=val;owner.formulas[r][c]=val
                return {}
        svc=patch.object(index,"get_sheets_service",Fake);svc.start();self.addCleanup(svc.stop)
        pw=index.password_hasher.hash("synthetic-password")
        users=[dict(user_id="1",username="admin-test",display_name="Admin Test",role="admin",active=True,password_hash=pw),
               dict(user_id="2",username="editor-test",display_name="Editor Test",role="editor",active=True,password_hash=pw)]
        up=patch.object(index,"read_users",lambda *a:deepcopy(users));up.start();self.addCleanup(up.stop)
        self.client=TestClient(index.app,base_url="https://testserver")
    def login(self,username):
        self.assertEqual(self.client.post("/api/login",json={"username":username,"password":"synthetic-password"}).status_code,200)
    def test_read_append_update_report(self):
        self.assertEqual(self.client.get("/api/expenses").status_code,401)
        self.login("admin-test")
        self.assertIn('id="expensesPanel"',self.client.get("/").text)
        current=self.client.get("/api/expenses").json()
        self.assertEqual(current["rows"][0]["fields"]["description"],"Sample courier")
        fields={"date":"2026-12-20","amount":"450","description":"New sample","notes":"new note"}
        payload={"schema_version":current["schema_version"],"fields":fields}
        self.assertEqual(self.client.post("/api/expenses",json=payload).status_code,200)
        self.assertEqual(len(self.values),4)
        self.assertEqual(self.client.post("/api/expenses",json=payload).status_code,409)
        old=current["rows"][0]
        update={"schema_version":current["schema_version"],"version":old["version"],"fields":dict(old["fields"],amount="300")}
        self.assertEqual(self.client.patch("/api/expenses/3",json=update).status_code,200)
        self.assertEqual(self.values[2][2],300)
        self.assertEqual(self.values[2][3],"preserve existing")
        self.assertEqual(self.client.patch("/api/expenses/3",json=update).status_code,409)
        self.assertEqual(len(self.writes),2)
        _,_,groups,*_=expense_data(self.values,{"role":"admin"},[],"2026-12")
        self.assertEqual(sum(g[3] for g in groups),750)
    def test_role_and_configuration(self):
        self.login("editor-test")
        self.assertNotIn('id="expensesPanel"',self.client.get("/").text)
        self.assertEqual(self.client.get("/api/expenses").status_code,403)
        self.assertEqual(self.client.post("/api/expenses",json={"schema_version":"a"*64,"fields":{}}).status_code,403)
        self.login("admin-test")
        with patch.dict(os.environ,FINANCE_SPREADSHEET_ID="wrong"):
            self.assertEqual(self.client.get("/api/expenses").status_code,503)
        with patch.dict(os.environ,FINANCE_DESK_ENABLED="false"):
            self.assertNotIn('id="expensesPanel"',self.client.get("/").text)
            self.assertEqual(self.client.get("/api/expenses").status_code,404)
        self.assertEqual(self.writes,[])
