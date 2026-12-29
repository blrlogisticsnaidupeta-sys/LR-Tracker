"""Admin-only transporter bank records and authenticated image downloads."""
import base64
import os
import re
import uuid
from datetime import datetime, timezone
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from api.finance import canonical_lr, text

SHEET='Transporter Accounts'
HEADERS=['Update ID','LR Number','Account holder','Bank','Account number','IFSC','Remarks','Image type','Image update ID','Version','Updated by','Updated at UTC']
LIMIT=4*1024*1024


def validate(holder,bank,account,ifsc,remarks):
    data=dict(account_holder=text(holder,'Account holder',120),bank=text(bank,'Bank',120),
              account_number=text(account,'Account number',40),ifsc=text(ifsc,'IFSC',11).upper(),remarks=text(remarks,'Remarks',240))
    if data['account_number'] and not re.fullmatch(r'[0-9]{6,40}',data['account_number']):raise ValueError('Account number must contain 6 to 40 digits.')
    if data['ifsc'] and not re.fullmatch(r'[A-Z]{4}0[A-Z0-9]{6}',data['ifsc']):raise ValueError('Enter an 11-character IFSC, such as ABCD0123456.')
    if any(data[k] for k in ('account_holder','bank','account_number','ifsc')) and not all(data[k] for k in ('account_holder','bank','account_number','ifsc')):raise ValueError('Complete all four bank fields, or attach an image without bank fields.')
    return data


def image_type(content):
    if content.startswith(b'\x89PNG\r\n\x1a\n'):return 'image/png'
    if content.startswith(b'\xff\xd8\xff'):return 'image/jpeg'
    if len(content)>=12 and content[:4]==b'RIFF' and content[8:12]==b'WEBP':return 'image/webp'
    raise ValueError('Choose a JPEG, PNG or WebP image.')


def parse(values):
    if not values or values[0]!=HEADERS:raise ValueError('Transporter Accounts headers do not match. No account details have been assumed.')
    latest={};history={}
    for rownum,raw in enumerate(values[1:],2):
        if not any(str(v).strip() for v in raw):continue
        row=list(raw)+['']*max(0,12-len(raw))
        uid=str(uuid.UUID(str(row[0])));lr=canonical_lr(row[1]);version=int(row[9])
        if uid in history:
            if history[uid]['raw']!=row:raise ValueError('Conflicting transporter account update ID.')
            continue
        if version!=latest.get(lr,{}).get('version',0)+1:raise ValueError('Conflicting transporter account versions. Review the sheet before saving.')
        data=validate(*row[2:7])
        data.update(lr_number=lr,update_id=uid,image_type=row[7],image_id=row[8],version=version,row=rownum,raw=row)
        if data['image_id']:
            target=data if data['image_id']==uid else history.get(data['image_id'])
            if not target or target['lr_number']!=lr or target['image_type']!=data['image_type']:raise ValueError('Invalid bank image reference.')
        history[uid]=data;latest[lr]=data
    return latest,history


def router(current_user,list_lrs,sheets):
    routes=APIRouter()
    def admin(request):
        user=current_user(request)
        if not user:raise HTTPException(401,'Authentication required.')
        if user['role']!='admin':raise HTTPException(403,'Transporter bank details are restricted to admins.')
        return user
    async def active(request,lr):
        records=(await list_lrs(request))['records']
        if len([r for r in records if canonical_lr(r['lr_number'])==lr])!=1:raise HTTPException(404,'Select one unique active LR.')
    def read(service,sid):
        props=service.spreadsheets().get(spreadsheetId=sid,fields='sheets(properties(sheetId,title))').execute().get('sheets',[])
        sheet=next((s['properties'] for s in props if s['properties']['title']==SHEET),None)
        if sheet is None:return None,{},{}
        values=service.spreadsheets().values().get(spreadsheetId=sid,range=f"'{SHEET}'!A1:L",valueRenderOption='UNFORMATTED_VALUE').execute().get('values',[])
        latest,history=parse(values);return sheet,latest,history
    def connection():
        sid=os.getenv('SPREADSHEET_ID')
        if not sid:raise HTTPException(503,'Spreadsheet is not configured.')
        return sheets(),sid

    @routes.get('/api/lrs/transporter-account')
    async def get_account(request:Request,lr_number:str):
        admin(request)
        try:
            lr=canonical_lr(lr_number);await active(request,lr)
            service,sid=connection();_,latest,_=read(service,sid);data=latest.get(lr,{})
            return dict(lr_number=lr,version=data.get('version',0),has_image=bool(data.get('image_id')),
                        **{k:data.get(k,'') for k in ('account_holder','bank','account_number','ifsc','remarks')})
        except HTTPException:raise
        except ValueError as exc:raise HTTPException(409,str(exc))
        except Exception:raise HTTPException(503,'Bank details could not be read. Refresh before saving.')

    @routes.get('/api/lrs/transporter-account/image')
    async def get_image(request:Request,lr_number:str):
        admin(request)
        try:
            lr=canonical_lr(lr_number);await active(request,lr)
            service,sid=connection();_,latest,history=read(service,sid);data=latest.get(lr,{})
            source=history.get(data.get('image_id'))
            if not source:raise HTTPException(404,'No transporter bank image is attached.')
            row=source['row'];values=service.spreadsheets().values().get(spreadsheetId=sid,range=f"'{SHEET}'!M{row}:FD{row}",valueRenderOption='UNFORMATTED_VALUE').execute().get('values',[])
            content=base64.b64decode(''.join(values[0]) if values else '',validate=True)
            if not content or len(content)>LIMIT or image_type(content)!=source['image_type']:raise ValueError('Bank image is invalid.')
            return Response(content,media_type=source['image_type'],headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff','Content-Disposition':f'attachment; filename="Transporter-{lr}.{source["image_type"].split("/")[1]}"'})
        except HTTPException:raise
        except ValueError as exc:raise HTTPException(409,str(exc))
        except Exception:raise HTTPException(503,'Bank image could not be read.')

    @routes.post('/api/lrs/transporter-account')
    async def save_account(request:Request,lr_number:str=Form(...),version:int=Form(...),update_id:str=Form(...),
                           account_holder:str=Form(''),bank:str=Form(''),account_number:str=Form(''),ifsc:str=Form(''),remarks:str=Form(''),image:UploadFile=File(None)):
        user=admin(request)
        try:
            lr=canonical_lr(lr_number);uid=str(uuid.UUID(update_id));await active(request,lr)
            details=validate(account_holder,bank,account_number,ifsc,remarks)
            content=await image.read(LIMIT+1) if image else b''
            if image and (not content or len(content)>LIMIT):raise ValueError('Image must be between 1 byte and 4 MB.')
            mime=image_type(content) if content else ''
            service,sid=connection();sheet,latest,history=read(service,sid);previous=latest.get(lr,{})
            if previous.get('update_id')==uid:
                same_image=not content
                if content and previous.get('image_id')==uid:
                    rownum=previous['row'];stored=service.spreadsheets().values().get(spreadsheetId=sid,range=f"'{SHEET}'!M{rownum}:FD{rownum}",valueRenderOption='UNFORMATTED_VALUE').execute().get('values',[])
                    same_image=bool(stored) and ''.join(stored[0])==base64.b64encode(content).decode()
                if all(previous.get(k)==v for k,v in details.items()) and same_image:return {'status':'saved'}
                raise ValueError('Update ID already used. Refresh before saving.')
            if uid in history:raise ValueError('Update ID already used. Reopen before saving.')
            if previous.get('version',0)!=version:raise ValueError('Bank details changed. Reopen and review before saving.')
            if not details['account_holder'] and not content and not previous.get('image_id'):raise ValueError('Enter bank details or attach an image.')
            if sheet is None:
                sheet_id=uuid.uuid4().int%2000000000+1
                service.spreadsheets().batchUpdate(spreadsheetId=sid,body={'requests':[
                    {'addSheet':{'properties':{'sheetId':sheet_id,'title':SHEET,'gridProperties':{'rowCount':1000,'columnCount':160,'frozenRowCount':1}}}},
                    {'updateCells':{'start':{'sheetId':sheet_id,'rowIndex':0,'columnIndex':0},'rows':[{'values':[{'userEnteredValue':{'stringValue':h}} for h in HEADERS]}],'fields':'userEnteredValue'}}]}).execute()
            encoded=base64.b64encode(content).decode() if content else ''
            row=[uid,lr,*[details[k] for k in ('account_holder','bank','account_number','ifsc','remarks')],mime or previous.get('image_type',''),uid if content else previous.get('image_id',''),version+1,user['user_id'],datetime.now(timezone.utc).isoformat(timespec='seconds')]
            row += [encoded[i:i+40000] for i in range(0,len(encoded),40000)]
            service.spreadsheets().values().append(spreadsheetId=sid,range=f"'{SHEET}'!A1:FD",valueInputOption='RAW',insertDataOption='INSERT_ROWS',body={'values':[row]}).execute()
            _,confirmed,_=read(service,sid)
            if confirmed.get(lr,{}).get('update_id')!=uid:raise ValueError('Save could not be verified. Reopen before retrying.')
            return {'status':'saved'}
        except HTTPException:raise
        except (ValueError,TypeError) as exc:raise HTTPException(409,str(exc))
        except Exception:raise HTTPException(503,'Save outcome is uncertain. Reopen and check bank details before retrying.')
    return routes
