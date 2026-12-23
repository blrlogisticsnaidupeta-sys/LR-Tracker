"""Invoice collection snapshots, stored separately from LR and finance balances."""
from decimal import Decimal
import json
from api.finance import canonical_lr, amount, iso_date, text
from api.invoice import invoice_amounts

SHEET = 'Invoice Payment Tracker'
HEADERS = ['Update ID', 'LR Number', 'Version', 'Details JSON', 'Updated By', 'Updated At UTC']


def read_sheet(service,sid):
    properties=service.spreadsheets().get(spreadsheetId=sid,fields='sheets(properties(title))').execute()
    if not any(s['properties']['title']==SHEET for s in properties.get('sheets',[])):return None
    values=service.spreadsheets().values().get(spreadsheetId=sid,range=f"'{SHEET}'!A1:F",valueRenderOption='UNFORMATTED_VALUE').execute().get('values',[])
    if not values:raise ValueError('Payment tracker headers are missing. Review the tracker sheet.')
    return parse(values)


def parse(values):
    if not values:return {}
    if values[0] != HEADERS:raise ValueError('Invoice Payment Tracker headers do not match. No payment status has been assumed.')
    result={}; seen={}
    for raw in values[1:]:
        if not any(str(v).strip() for v in raw):continue
        if len(raw)!=6:raise ValueError('Incomplete payment history row. Review the tracker sheet.')
        uid,lr,version,details,actor,stamp=raw
        if uid in seen:
            if seen[uid]!=raw:raise ValueError('Conflicting payment update ID.')
            continue
        seen[uid]=raw
        lr=canonical_lr(lr);version=int(version)
        previous=result.get(lr,{}).get('version',0)
        if version!=previous+1:raise ValueError('Conflicting payment updates. Review history before saving again.')
        data=validate(json.loads(details),'9999-12-31')
        result[lr]=dict(data,version=version,update_id=uid,updated_by=actor,updated_at=stamp)
    return result


def validate(payload,today):
    stage=payload.get('stage','Not submitted')
    if stage not in {'Not submitted','Submitted','Awaiting credit'}:raise ValueError('Choose a valid submission status.')
    def day(key):return iso_date(payload[key]) if payload.get(key) else ''
    submitted,due,credit=day('submitted_date'),day('due_date'),day('credit_date')
    total=amount(payload.get('invoice_total'))
    received=amount(payload.get('received_total','0'),allow_zero=True)
    if received>total:raise ValueError('Amount received cannot exceed the invoice total.')
    if stage!='Not submitted' and not submitted:raise ValueError('Enter the invoice submission date.')
    if stage=='Not submitted' and (submitted or received):raise ValueError('Mark the invoice Submitted before recording submission or credit.')
    if submitted and submitted>today:raise ValueError('Submission date cannot be in the future.')
    if due and (not submitted or due<submitted):raise ValueError('Due date must be on or after submission.')
    reference=text(payload.get('reference'),'Bank reference',100)
    if received and (not credit or not reference):raise ValueError('Enter the bank credit date and UTR/reference for the received amount.')
    if credit and (not received or credit>today or (submitted and credit<submitted)):raise ValueError('Credit date must be between submission and today, with a received amount.')
    if not received and reference:raise ValueError('Bank reference requires a received amount.')
    return dict(stage=stage,submitted_date=submitted,due_date=due,credit_date=credit,
                invoice_total=str(total),received_total=str(received),reference=reference,
                remarks=text(payload.get('remarks'),'Remarks',240))


def rows(records,saved,today,admin=False):
    result=[]
    for record in records:
        lr=canonical_lr(record['lr_number']);item=saved.get(lr)
        suggestion=None
        try:suggestion=str(invoice_amounts(record.get('freight_amount'),record.get('others_amount'))[-1])
        except ValueError:pass
        data=dict(item or {},lr_number=lr,customer=record.get('consignor',''),vehicle=record.get('vehicle_no',''),suggested_total=suggestion)
        data.setdefault('version',0);data.setdefault('stage','Not submitted')
        total=Decimal(data['invoice_total']) if item else None
        received=Decimal(data.get('received_total','0'))
        balance=total-received if total is not None else None
        data['outstanding']=str(balance) if balance is not None else None
        data['status']='Cleared' if balance==0 else 'Partially paid' if received else data['stage']
        data['overdue']=bool(balance and balance>0 and data.get('due_date') and data['due_date']<today)
        if not admin:
            for field in ('reference','remarks','updated_by','update_id'):data.pop(field,None)
        result.append(data)
    return result
