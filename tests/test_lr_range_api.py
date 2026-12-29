"""Exercise actual endpoint functions with fake Sheets and Blob services."""
import ast
import asyncio
import os
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
from datetime import datetime, timedelta, timezone
from api.export import export_csv
from api.reports import build_reports, report_csv, net_profit_report
from api.lr_access import user_can_access_lr, next_assigned_lr, lr_identity, row_is_active


class HTTPError(Exception):
    def __init__(self,status_code,detail):self.status_code=status_code;self.detail=detail


class RangeAPITest(unittest.TestCase):
    def setUp(self):
        tree=ast.parse(Path('api/index.py').read_text(encoding='utf-8'))
        names={'read_users','sheet_truthy','validate_new_lr','next_lr_for_user','list_lrs','upsert_lr','upload_lr_image','sheet_date_for_form','entry_today','next_lr_number','to_number_or_str','build_row_formulas','download_invoice','download_lr_export','load_report_data','list_reports','download_report'}
        nodes=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
        for n in nodes:n.decorator_list=[]
        self.user={'role':'editor','user_id':'101','lr_from':'1010','lr_to':'1020'}
        self.row=['BLR-2026-1010']+['']*31+['999','A']
        self.saved=None
        owner=self
        class Sheets:
            def spreadsheets(self):return self
            def values(self):return self
            def get(self,**kwargs):self.range=kwargs['range'];return self
            def update(self,**kwargs):owner.saved=kwargs;return self
            def execute(self):return {'values':owner.rows}
        self.service=Sheets();self.rows=[self.row]
        self.scope=dict(Request=object,LRRecord=object,ExportRequest=object,export_csv=export_csv,build_reports=build_reports,report_csv=report_csv,Response=lambda content,media_type,headers:SimpleNamespace(content=content,headers=headers),UploadFile=object,Optional=Optional,datetime=datetime,timedelta=timedelta,timezone=timezone,os=os,re=re,SHEET_NAME='LR Traffic Tracker',USERS_SHEET_NAME='Users',USER_HEADERS=['UserId','DisplayName','Username','PasswordHash','Role','Active'],ALLOWED_ROLES={'admin','editor','visitor'},get_current_user=lambda request:self.user,get_sheets_service=lambda:self.service,HTTPException=HTTPError,user_can_access_lr=user_can_access_lr,next_assigned_lr=next_assigned_lr,lr_identity=lr_identity,row_is_active=row_is_active,Form=lambda value:value,File=lambda value:value)
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'range-api','exec'),self.scope)
        self.scope['net_profit_report']=net_profit_report
        net_endpoint=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='get_net_profit')
        net_endpoint.decorator_list=[]
        exec(compile(ast.Module(body=[net_endpoint],type_ignores=[]),'net-profit-api','exec'),self.scope)
        self.original=os.environ.get('SPREADSHEET_ID');os.environ['SPREADSHEET_ID']='test'
        fields=[n.target.id for model in tree.body if isinstance(model,ast.ClassDef) and model.name=='LRRecord' for n in model.body if isinstance(n,ast.AnnAssign)]
        self.record=SimpleNamespace(**{key:'' for key in fields});self.record.is_new=False;self.record.lr_number=self.row[0]

    def tearDown(self):
        if self.original is None:os.environ.pop('SPREADSHEET_ID',None)
        else:os.environ['SPREADSHEET_ID']=self.original

    def call(self,name,*args,**kwargs):return asyncio.run(self.scope[name](*args,**kwargs))

    def test_read_users_uses_g_h(self):
        self.rows=[self.scope['USER_HEADERS']+['First LR','Last LR'],[101,'Test','test','hash','editor','TRUE','1010','1020']]
        users=self.scope['read_users'](self.service)
        self.assertEqual(users[0]['lr_from'],'1010');self.assertEqual(users[0]['lr_to'],'1020')
        self.assertTrue(self.service.range.endswith('A1:H'))

    def test_company_net_profit_requires_admin(self):
        for role in ('editor','visitor'):
            self.user['role']=role
            with self.assertRaises(HTTPError) as error:self.call('get_net_profit',None)
            self.assertEqual(error.exception.status_code,403)
            with self.assertRaises(HTTPError) as error:self.call('download_report',None,'net-profit','')
            self.assertEqual(error.exception.status_code,404)
        self.scope['get_current_user']=lambda request:None
        with self.assertRaises(HTTPError) as error:self.call('get_net_profit',None)
        self.assertEqual(error.exception.status_code,401)

    def test_net_profit_endpoint_reads_expenses_without_writes(self):
        self.user['role']='admin';self.row[8]='2026-12-01';self.row[22]='100';self.row[23]='90';self.row[26]='0'
        original=self.service.execute
        def execute():
            if self.service.range.startswith("'Expenses'"):return {'values':[['Date','Amount'],['2026-12-01',3]]}
            return original()
        self.service.execute=execute
        result=self.call('get_net_profit',None,'2026-12')
        self.assertEqual(result['summary']['net'],7);self.assertIsNone(self.saved)
        def unavailable():
            if self.service.range.startswith("'Expenses'"):raise RuntimeError('offline')
            return original()
        self.service.execute=unavailable
        self.assertIsNone(self.call('get_net_profit',None)['summary']['net'])

    def test_list_all_roles(self):
        self.rows=[self.row,['BLR-2026-2000']+['']*32+['A']]
        for role,count in [('admin',2),('editor',1),('visitor',1)]:
            self.user['role']=role
            result=self.call('list_lrs',None)
            self.assertEqual(len(result['records']),count)
        self.user.pop('lr_from');self.assertEqual(self.call('list_lrs',None)['records'],[])

    def test_combined_initial_load_reads_lr_once_and_scopes_payments(self):
        from api import payments
        from unittest.mock import patch
        self.scope['invoice_payments']=payments
        self.rows=[self.row,['BLR-2026-2000']+['']*32+['A']]
        details=payments.validate(dict(stage='Submitted',submitted_date='2026-01-01',invoice_total='118',received_total='0'),'2026-12-31')
        saved={lr:dict(details,reference='private-ref') for lr in ('BLR-2026-1010','BLR-2026-2000')}
        original=self.service.get;calls=[]
        def tracked(**kwargs):calls.append(kwargs);return original(**kwargs)
        self.service.get=tracked
        with patch.object(payments,'read_sheet',return_value=saved) as read:
            for role,count in [('admin',2),('editor',1),('visitor',1)]:
                self.user['role']=role;calls.clear()
                result=self.call('list_lrs',None,include_payments=True)
                self.assertEqual(len(calls),1)
                self.assertEqual(len(result['payments']['rows']),count)
                if role!='admin':self.assertNotIn('reference',result['payments']['rows'][0])
            self.assertEqual(read.call_count,3)
        with patch.object(payments,'read_sheet',side_effect=ValueError('bad header')):
            result=self.call('list_lrs',None,include_payments=True)
            self.assertEqual(len(result['records']),1);self.assertIn('payments_error',result)

    def test_editor_range_replaces_creator_restriction(self):
        self.call('upsert_lr',self.record,None)
        self.assertIsNotNone(self.saved)
        self.assertEqual(self.saved['body']['values'][0][32],999)
        self.saved=None;self.record.lr_number='BLR-2026-2000'
        with self.assertRaises(HTTPError) as error:self.call('upsert_lr',self.record,None)
        self.assertEqual(error.exception.status_code,403);self.assertIsNone(self.saved)

    def test_visitor_cannot_write_or_upload(self):
        self.user['role']='visitor'
        with self.assertRaises(HTTPError) as error:self.call('upsert_lr',self.record,None)
        self.assertEqual(error.exception.status_code,403)
        with self.assertRaises(HTTPError) as error:self.call('upload_lr_image',None,'BLR-2026-1010',False,None)
        self.assertEqual(error.exception.status_code,403)

    def test_new_record_and_exhausted_range(self):
        self.record.is_new=True;self.record.lr_number=''
        self.call('upsert_lr',self.record,None)
        self.assertEqual(self.saved['body']['values'][0][0],'BLR-2026-1011')
        self.rows=[['BLR-2026-1020']+['']*32+['A']];self.saved=None;self.record.lr_number=''
        with self.assertRaises(HTTPError) as error:self.call('upsert_lr',self.record,None)
        self.assertEqual(error.exception.status_code,403);self.assertIsNone(self.saved)

    def test_export_enforces_role_range_and_authentication(self):
        import csv,io
        self.rows=[self.row,['BLR-2026-2000']+['']*32+['A']]
        for role,count in [('admin',2),('editor',1),('visitor',1)]:
            self.user['role']=role
            response=self.call('download_lr_export',SimpleNamespace(filters={}),None)
            rows=list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
            self.assertEqual(len(rows)-1,count)
            if role!='admin':self.assertNotIn('BLR-2026-2000',response.content.decode())
        self.scope['get_current_user']=lambda request:None
        with self.assertRaises(HTTPError) as error:self.call('download_lr_export',SimpleNamespace(filters={}),None)
        self.assertEqual(error.exception.status_code,401)

    def test_user_access_report_download_is_admin_only(self):
        for role in ['editor','visitor']:
            self.user['role']=role
            with self.assertRaises(HTTPError) as error:self.call('download_report',None,'user-access','')
            self.assertEqual(error.exception.status_code,404)
        self.scope['get_current_user']=lambda request:None
        with self.assertRaises(HTTPError) as error:self.call('list_reports',None,'')
        self.assertEqual(error.exception.status_code,401)

    def test_only_active_rows_are_visible_to_all_roles(self):
        import csv,io
        active=list(self.row);inactive=list(self.row);inactive[0]='BLR-2026-1011';inactive[33]='I'
        blank=list(self.row);blank[0]='BLR-2026-1012';blank[33]=''
        self.rows=[active,inactive,blank]
        for role in ['admin','editor','visitor']:
            self.user['role']=role
            result=self.call('list_lrs',None)
            self.assertEqual([r['lr_number'] for r in result['records']],['BLR-2026-1010'])
            response=self.call('download_lr_export',SimpleNamespace(filters={}),None)
            exported=list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
            self.assertEqual(len(exported),2)
            with self.assertRaises(HTTPError) as error:self.call('download_invoice',None,11,'consignor')
            self.assertEqual(error.exception.status_code,404)

    def test_inactive_rows_cannot_be_updated_uploaded_or_reused(self):
        self.row[33]='I'
        for role in ['admin','editor']:
            self.user['role']=role
            with self.assertRaises(HTTPError) as error:self.call('upsert_lr',self.record,None)
            self.assertEqual(error.exception.status_code,404);self.assertIsNone(self.saved)
            with self.assertRaises(HTTPError) as error:self.call('upload_lr_image',None,self.record.lr_number,False,None)
            self.assertEqual(error.exception.status_code,404)
            self.record.is_new=True
            with self.assertRaises(HTTPError) as error:self.call('upsert_lr',self.record,None)
            self.assertEqual(error.exception.status_code,409)
            self.record.is_new=False

    def test_new_records_default_to_active(self):
        self.record.is_new=True;self.record.lr_number='BLR-2026-1018'
        self.call('upsert_lr',self.record,None)
        self.assertEqual(self.saved['body']['values'][0][33],'A')
        self.assertTrue(self.saved['range'].endswith('AH11'))

    def test_manual_number_is_preserved_and_duplicates_rejected(self):
        self.record.is_new=True;self.record.lr_number='BLR-2026-1018'
        self.call('upsert_lr',self.record,None)
        self.assertEqual(self.saved['body']['values'][0][0],'BLR-2026-1018')
        self.saved=None;self.record.lr_number='BLR 2026-1010'
        with self.assertRaises(HTTPError) as error:self.call('upsert_lr',self.record,None)
        self.assertEqual(error.exception.status_code,409);self.assertIsNone(self.saved)
        self.record.lr_number='BLR-2026-2000'
        with self.assertRaises(HTTPError) as error:self.call('upsert_lr',self.record,None)
        self.assertEqual(error.exception.status_code,403)
        self.record.lr_number='bad'
        with self.assertRaises(HTTPError) as error:self.call('upsert_lr',self.record,None)
        self.assertEqual(error.exception.status_code,400)
        self.user['role']='admin';self.record.lr_number='BLR-2026-2000'
        self.call('upsert_lr',self.record,None)
        self.assertEqual(self.saved['body']['values'][0][0],'BLR-2026-2000')

    def test_new_upload_accepts_unused_manual_number(self):
        self.assertEqual(self.scope['validate_new_lr'](self.user,self.rows,'BLR-2026-1018'),'BLR-2026-1018')
        # Reach file validation rather than the obsolete "must equal suggested number" check.
        request=SimpleNamespace(url=SimpleNamespace(path='/api/lrs/image'))
        with self.assertRaises(HTTPError) as error:
            self.call('upload_lr_image',request,'BLR-2026-1018',True,SimpleNamespace(content_type='invalid'))
        self.assertEqual(error.exception.status_code,400)

    def test_invoice_cannot_read_outside_range(self):
        self.rows=[['BLR-2026-2000']+['']*32+['A']]
        with self.assertRaises(HTTPError) as error:self.call('download_invoice',None,10,'consignor')
        self.assertEqual(error.exception.status_code,404)

    def test_editor_cannot_upload_outside_range(self):
        with self.assertRaises(HTTPError) as error:self.call('upload_lr_image',None,'BLR-2026-2000',False,None)
        self.assertEqual(error.exception.status_code,403)


if __name__=='__main__':unittest.main()
