import ast
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
import uuid
import subprocess
from unittest.mock import patch
from api import payments


class PaymentTest(unittest.TestCase):
    def test_only_fully_cleared_invoices_leave_live_list(self):
        html=Path('templates/index.html').read_text(encoding='utf-8')
        code=html[html.index('    let clearedInvoiceLRs='):html.index('    let paymentData=')]
        checks="""
const assert=require('node:assert/strict');
const records=[{lr_number:'BLR-2026-1010'},{lr_number:'BLR-2026-1011'},{lr_number:'BLR-2026-1012'}];
applyPaymentVisibility([{lr_number:'BLR-2026-01010',submitted_date:'2026-12-01',status:'Cleared',outstanding:'0.00'},{lr_number:'BLR-2026-1011',submitted_date:'2026-12-02',status:'Partially paid',outstanding:'1000'},{lr_number:'BLR-2026-1012',status:'Not submitted'}]);
assert.deepEqual(liveLedgerRecords(records),[records[1],records[2]]);
assert.equal(records.length,3);
for(const status of ['Submitted','Awaiting credit','Partially paid']){applyPaymentVisibility([{lr_number:records[0].lr_number,submitted_date:'2026-12-01',status,outstanding:'1000'}]);assert.equal(liveLedgerRecords(records).length,3);}
for(const outstanding of [null,undefined,'','bad','1000']){applyPaymentVisibility([{lr_number:records[0].lr_number,submitted_date:'2026-12-01',status:'Cleared',outstanding}]);assert.equal(liveLedgerRecords(records).length,3);}
applyPaymentVisibility([]);assert.equal(liveLedgerRecords(records).length,3);
"""
        result=subprocess.run(['node','-'],input=code+checks,text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def setUp(self):
        self.details=dict(stage='Submitted',submitted_date='2026-12-01',due_date='2026-12-10',invoice_total='11800',received_total='0',credit_date='',reference='',remarks='')
        self.records=[dict(lr_number='BLR-2026-1010',freight_amount='10000',consignor='Customer'),dict(lr_number='BLR-2026-2000',freight_amount='20000')]

    def test_status_amounts_and_privacy(self):
        for received,status in [('0','Submitted'),('100','Partially paid'),('11800','Cleared')]:
            data=payments.validate(dict(self.details,received_total=received,credit_date='2026-12-02' if received!='0' else '',reference='bank-ref' if received!='0' else ''),'2026-12-19')
            row=payments.rows(self.records[:1],{'BLR-2026-1010':data},'2026-12-19')[0]
            self.assertEqual(row['status'],status)
            self.assertEqual(row['overdue'],status!='Cleared')
            self.assertNotIn('reference',row)
        blank=payments.rows(self.records,{},'2026-12-19')[0]
        self.assertEqual(blank['suggested_total'],'11800.00');self.assertIsNone(blank['outstanding'])

    def test_invalid_credit_and_dates(self):
        for change in [dict(received_total='12000'),dict(submitted_date=''),dict(submitted_date='2026-12-30'),dict(due_date='2026-11-30'),dict(received_total='10'),dict(invoice_total='NaN'),dict(stage='Cleared'),dict(stage='Not submitted')]:
            with self.assertRaises(ValueError):payments.validate(dict(self.details,**change),'2026-12-19')

    def test_history_and_conflicting_writes(self):
        uid=str(uuid.uuid4());row=[uid,'BLR-2026-1010',1,json.dumps(self.details),'admin','2026-12-19']
        self.assertEqual(payments.parse([payments.HEADERS,row,row])['BLR-2026-1010']['version'],1)
        with self.assertRaises(ValueError):payments.parse([payments.HEADERS,row,[str(uuid.uuid4()),*row[1:]]])
        with self.assertRaises(ValueError):payments.parse([['wrong header']])

    def test_api_roles_ranges_save_and_stale_version(self):
        # Run the actual router callbacks with an in-memory Sheets service.
        class HTTPError(Exception):
            def __init__(self,status_code,detail):self.status_code=status_code
        class Routes:
            def __init__(self):self.endpoints={}
            def get(self,path):return self.register('GET',path)
            def post(self,path):return self.register('POST',path)
            def register(self,method,path):
                def decorate(fn):self.endpoints[method]=fn;return fn
                return decorate
        owner=self; stored=[]
        class Service:
            def spreadsheets(self):return self
            def values(self):return self
            def get(self,**kwargs):self.op=('get',kwargs);return self
            def batchUpdate(self,**kwargs):self.op=('setup',kwargs);return self
            def append(self,**kwargs):self.op=('append',kwargs);return self
            def execute(self):
                op,args=self.op
                if op=='get':return {'values':stored} if 'range' in args else {'sheets':[{'properties':{'title':payments.SHEET}}] if stored else []}
                if op=='setup':stored.append(payments.HEADERS)
                if op=='append':
                    self.assert_raw=args['valueInputOption']=='RAW'
                    stored.extend(args['body']['values'])
                return {}
        async def ledger(req):return {'records':owner.records if req.role=='admin' else owner.records[:1]}
        tree=ast.parse(Path('api/payment_routes.py').read_text(encoding='utf-8'))
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='router')
        scope=dict(APIRouter=Routes,HTTPException=HTTPError,Request=object,PaymentUpdate=object,payments=payments,os=os,uuid=uuid,json=json)
        from datetime import datetime,timezone
        scope.update(datetime=datetime,timezone=timezone)
        exec(compile(ast.Module(body=[node],type_ignores=[]),'payments','exec'),scope)
        routes=scope['router'](lambda req:dict(role=req.role,user_id='1') if req.role else None,ledger,Service,lambda:'2026-12-19')
        payload=SimpleNamespace(**self.details,lr_number='BLR-2026-1010',version=0,update_id=str(uuid.uuid4()))
        payload.model_dump=lambda:vars(payload)
        with patch.dict(os.environ,SPREADSHEET_ID='sample'):
            for role in ('editor','visitor',''):
                with self.assertRaises(HTTPError) as error:asyncio.run(routes.endpoints['POST'](payload,SimpleNamespace(role=role)))
                self.assertEqual(error.exception.status_code,403 if role else 401)
            self.assertFalse(stored)
            asyncio.run(routes.endpoints['POST'](payload,SimpleNamespace(role='admin')))
            asyncio.run(routes.endpoints['POST'](payload,SimpleNamespace(role='admin')))
            self.assertEqual(len(stored),2)
            for role in ('editor','visitor'):
                result=asyncio.run(routes.endpoints['GET'](SimpleNamespace(role=role)))
                self.assertEqual(len(result['rows']),1);self.assertFalse(result['can_update'])
                self.assertNotIn('reference',result['rows'][0])
            payload.update_id=str(uuid.uuid4())
            with self.assertRaises(HTTPError):asyncio.run(routes.endpoints['POST'](payload,SimpleNamespace(role='admin')))
            payload.lr_number='BLR-2026-9999'
            with self.assertRaises(HTTPError) as error:asyncio.run(routes.endpoints['POST'](payload,SimpleNamespace(role='admin')))
            self.assertEqual(error.exception.status_code,404)


if __name__=='__main__':unittest.main()
