import ast
import asyncio
import base64
import os
import re
import unittest
import uuid
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from api.finance import canonical_lr,text


class Error(Exception):
    def __init__(self,status_code,detail):self.status_code=status_code;self.detail=detail


class Routes:
    def __init__(self):self.endpoints={}
    def get(self,path):return self.register('GET',path)
    def post(self,path):return self.register('POST',path)
    def register(self,method,path):
        def decorate(fn):self.endpoints[method,path]=fn;return fn
        return decorate


class TransporterTest(unittest.TestCase):
    def setUp(self):
        source=ast.parse(Path('api/transporter_accounts.py').read_text(encoding='utf-8'))
        nodes=[n for n in source.body if isinstance(n,(ast.FunctionDef,ast.Assign))]
        self.scope=dict(base64=base64,os=os,re=re,uuid=uuid,datetime=datetime,timezone=timezone,canonical_lr=canonical_lr,text=text,APIRouter=Routes,HTTPException=Error,Request=object,UploadFile=object,Form=lambda x:x,File=lambda x:x,Response=lambda content,**kwargs:SimpleNamespace(content=content,**kwargs))
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'transporter-accounts','exec'),self.scope)
        self.values=[];self.writes=[];owner=self
        class Sheets:
            def spreadsheets(self):return self
            def values(self):return self
            def get(self,**kwargs):self.op='read',kwargs;return self
            def batchUpdate(self,**kwargs):self.op='setup',kwargs;return self
            def append(self,**kwargs):self.op='append',kwargs;return self
            def execute(self):
                kind,args=self.op
                if kind=='read':
                    if 'range' not in args:return {'sheets':[{'properties':{'sheetId':9,'title':'Transporter Accounts'}}] if owner.values else []}
                    if args['range'].endswith('A1:L'):return {'values':[r[:12] for r in owner.values]}
                    row=int(re.search(r'!M(\d+)',args['range'])[1]);return {'values':[owner.values[row-1][12:]]}
                if kind=='setup':
                    self.title=args['body']['requests'][0]['addSheet']['properties']['title'];assert self.title=='Transporter Accounts';owner.values.append(owner.scope['HEADERS'])
                else:
                    assert args['valueInputOption']=='RAW';assert args['range']=="'Transporter Accounts'!A1:FD"
                    owner.values.extend(args['body']['values'])
                owner.writes.append(kind);return {}
        async def records(request):return {'records':[{'lr_number':'BLR-2026-1010'}]}
        self.routes=self.scope['router'](lambda req:dict(role=req.role,user_id='1') if req.role else None,records,Sheets)
        self.admin=SimpleNamespace(role='admin');self.path='/api/lrs/transporter-account'
        self.payload=dict(lr_number='BLR-2026-1010',version=0,update_id=str(uuid.uuid4()),account_holder='Transporter',bank='Example bank',account_number='001234567890',ifsc='ABCD0123456',remarks='Example',image=None)

    def call(self,method,path,request=None,**kwargs):
        with patch.dict(os.environ,SPREADSHEET_ID='synthetic'):
            return asyncio.run(self.routes.endpoints[method,path](request or self.admin,**kwargs))

    def test_roles_and_account_fields(self):
        for role in ('editor','visitor',''):
            for method,path,kwargs in [('GET',self.path,dict(lr_number='BLR-2026-1010')),('GET',self.path+'/image',dict(lr_number='BLR-2026-1010')),('POST',self.path,self.payload)]:
                with self.assertRaises(Error) as error:self.call(method,path,SimpleNamespace(role=role),**kwargs)
                self.assertEqual(error.exception.status_code,403 if role else 401)
        self.assertFalse(self.writes)
        self.call('POST',self.path,**self.payload);self.call('POST',self.path,**self.payload)
        self.assertEqual(len(self.values),2)
        data=self.call('GET',self.path,lr_number='BLR-2026-1010')
        self.assertEqual(data['account_number'],'001234567890');self.assertEqual(data['version'],1)
        with self.assertRaises(Error):self.call('POST',self.path,**dict(self.payload,update_id=str(uuid.uuid4())))
        with self.assertRaises(Error) as error:self.call('GET',self.path,lr_number='BLR-2026-2000')
        self.assertEqual(error.exception.status_code,404)

    def test_image_retained_and_download_is_authenticated(self):
        content=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jJbkAAAAASUVORK5CYII=')
        class Image:
            async def read(self,size):return content
        image_payload=dict(self.payload,image=Image())
        self.call('POST',self.path,**image_payload);self.call('POST',self.path,**image_payload)
        self.call('POST',self.path,**dict(self.payload,version=1,update_id=str(uuid.uuid4()),remarks='Updated note'))
        data=self.call('GET',self.path,lr_number=self.payload['lr_number']);self.assertTrue(data['has_image'])
        response=self.call('GET',self.path+'/image',lr_number=self.payload['lr_number'])
        self.assertEqual(response.content,content);self.assertEqual(response.headers['Cache-Control'],'private, no-store')

    def test_invalid_fields_images_and_partial_details(self):
        for changes in [dict(account_number='123x'),dict(ifsc='ABCD1234567'),dict(bank='')]:
            with self.assertRaises(Error):self.call('POST',self.path,**dict(self.payload,**changes))
        with self.assertRaises(ValueError):self.scope['image_type'](b'<svg>bad</svg>')
        self.assertFalse(self.writes)
