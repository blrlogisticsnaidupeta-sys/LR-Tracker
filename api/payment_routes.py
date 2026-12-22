import json
import os
import uuid
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from api import payments


class PaymentUpdate(BaseModel):
    update_id: str = Field(max_length=36)
    lr_number: str = Field(max_length=40)
    version: int = Field(ge=0)
    stage: str = Field(max_length=30)
    submitted_date: str = Field(default='',max_length=10)
    due_date: str = Field(default='',max_length=10)
    invoice_total: str = Field(max_length=15)
    received_total: str = Field(default='0',max_length=15)
    credit_date: str = Field(default='',max_length=10)
    reference: str = Field(default='',max_length=100)
    remarks: str = Field(default='',max_length=240)


def router(current_user,list_lrs,sheets,today):
    routes=APIRouter()
    def user(request,write=False):
        account=current_user(request)
        if not account:raise HTTPException(401,'Authentication required.')
        if write and account['role']!='admin':raise HTTPException(403,'Only admins can update invoice payments.')
        return account

    def connection():
        sid=os.getenv('SPREADSHEET_ID')
        if not sid:raise HTTPException(503,'Spreadsheet is not configured.')
        return sheets(),sid

    def read(service,sid):
        properties=service.spreadsheets().get(spreadsheetId=sid,fields='sheets(properties(sheetId,title))').execute()
        exists=any(s['properties']['title']==payments.SHEET for s in properties.get('sheets',[]))
        if not exists:return None
        values=service.spreadsheets().values().get(spreadsheetId=sid,range=f"'{payments.SHEET}'!A1:F",valueRenderOption='UNFORMATTED_VALUE').execute().get('values',[])
        if not values:raise ValueError('Payment tracker headers are missing. Review the tracker sheet.')
        return payments.parse(values)

    @routes.get('/api/invoice-payments')
    async def get_payments(request:Request):
        account=user(request)
        ledger=await list_lrs(request)
        try:
            service,sid=connection();saved=read(service,sid)
            # Filter by freshly authorized active LRs before returning any data.
            return dict(ready=saved is not None,can_update=account['role']=='admin',
                        rows=payments.rows(ledger['records'],saved or {},today(),account['role']=='admin'))
        except HTTPException:raise
        except ValueError as exc:raise HTTPException(409,str(exc))
        except Exception:raise HTTPException(503,'Payment tracker could not be read. Refresh before using payment balances.')

    @routes.post('/api/invoice-payments')
    async def save_payment(payload:PaymentUpdate,request:Request):
        account=user(request,True)
        try:
            uid=str(uuid.UUID(payload.update_id));lr=payments.canonical_lr(payload.lr_number)
            ledger=await list_lrs(request)
            matching=[r for r in ledger['records'] if payments.canonical_lr(r['lr_number'])==lr]
            if len(matching)!=1:raise HTTPException(404,'Select one unique active LR.')
            if str(matching[0].get('current_status','')).casefold()=='cancelled':raise ValueError('Cancelled LR: review before updating payments.')
            details=payments.validate(payload.model_dump(),today())
            service,sid=connection();saved=read(service,sid)
            if saved is None:
                sheet_id=uuid.uuid4().int%2000000000+1
                service.spreadsheets().batchUpdate(spreadsheetId=sid,body={'requests':[
                    {'addSheet':{'properties':{'sheetId':sheet_id,'title':payments.SHEET,'gridProperties':{'rowCount':1000,'columnCount':6,'frozenRowCount':1}}}},
                    {'updateCells':{'start':{'sheetId':sheet_id,'rowIndex':0,'columnIndex':0},'rows':[{'values':[{'userEnteredValue':{'stringValue':h}} for h in payments.HEADERS]}],'fields':'userEnteredValue'}}
                ]}).execute()
                saved=read(service,sid)
            previous=(saved or {}).get(lr,{})
            if previous.get('update_id')==uid:
                if all(previous.get(k)==v for k,v in details.items()):return {'status':'saved'}
                raise ValueError('Update ID already used. Refresh before saving.')
            if previous.get('version',0)!=payload.version:raise ValueError('Payment details changed. Refresh and review before saving.')
            row=[uid,lr,payload.version+1,json.dumps(details),account['user_id'],datetime.now(timezone.utc).isoformat(timespec='seconds')]
            service.spreadsheets().values().append(spreadsheetId=sid,range=f"'{payments.SHEET}'!A1:F",valueInputOption='RAW',insertDataOption='INSERT_ROWS',body={'values':[row]}).execute()
            confirmed=read(service,sid)
            if not confirmed or confirmed.get(lr,{}).get('update_id')!=uid:raise HTTPException(409,'Another update occurred. Refresh and review payment history before retrying.')
            return {'status':'saved'}
        except HTTPException:raise
        except (ValueError,TypeError) as exc:raise HTTPException(409,str(exc))
        except Exception:raise HTTPException(503,'Save outcome is uncertain. Refresh and check payment details before retrying.')
    return routes
