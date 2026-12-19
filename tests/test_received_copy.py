import ast
import asyncio
import os
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
from datetime import datetime, timedelta, timezone
from api.lr_access import user_can_access_lr, next_assigned_lr, lr_identity, row_is_active


class AttachmentTest(unittest.TestCase):
    def test_received_copy_column_and_editor_ownership(self):
        tree=ast.parse(Path('api/index.py').read_text(encoding='utf-8'))
        names={'list_lrs','upsert_lr','sheet_date_for_form','to_number_or_str','build_row_formulas','entry_today','next_lr_number','validate_new_lr','next_lr_for_user'}
        nodes=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
        for n in nodes:n.decorator_list=[]
        row=['BLR-2026-1010']+['']*30+['https://example.public.blob.vercel-storage.com/received.pdf',101,'A']
        class Service:
            def spreadsheets(self):return self
            def values(self):return self
            def get(self,**kw):self.range=kw['range'];return self
            def update(self,**kw):self.saved=kw;return self
            def execute(self):return {'values':[row]}
        service=Service()
        scope=dict(Request=object,LRRecord=object,Optional=Optional,datetime=datetime,timedelta=timedelta,timezone=timezone,os=os,re=re,SHEET_NAME='test',get_current_user=lambda r:{'role':'editor','user_id':'101','lr_from':'1010','lr_to':'1020'},get_sheets_service=lambda:service,HTTPException=Exception,user_can_access_lr=user_can_access_lr,next_assigned_lr=next_assigned_lr,lr_identity=lr_identity,row_is_active=row_is_active)
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'attachment-check','exec'),scope)
        old=os.environ.get('SPREADSHEET_ID');os.environ['SPREADSHEET_ID']='test'
        try:
            records=asyncio.run(scope['list_lrs'](None))['records']
            self.assertEqual(len(records),1)
            self.assertEqual(records[0]['received_copy'],row[31])
            self.assertEqual(records[0]['created_by_user_id'],'101')
            self.assertTrue(service.range.endswith('AH'))
            model=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='LRRecord')
            fields=[n.target.id for n in model.body if isinstance(n,ast.AnnAssign)]
            record=SimpleNamespace(**{key:records[0].get(key,'') for key in fields});record.is_new=False
            asyncio.run(scope['upsert_lr'](record,None))
            saved=service.saved['body']['values'][0]
            self.assertEqual(len(saved),34)
            self.assertEqual(saved[31],row[31]);self.assertEqual(saved[32],101)
            self.assertTrue(service.saved['range'].endswith('AH10'))
            scope['get_current_user']=lambda r:{'role':'editor','user_id':'999','lr_from':'2000','lr_to':'3000'}
            self.assertEqual(asyncio.run(scope['list_lrs'](None))['records'],[])
        finally:
            if old is None:os.environ.pop('SPREADSHEET_ID',None)
            else:os.environ['SPREADSHEET_ID']=old


if __name__=='__main__':unittest.main()
