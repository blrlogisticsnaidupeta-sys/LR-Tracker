"""Role-scoped report builders; callers supply only authorized active LRs."""
import csv
import re
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import StringIO
from api.export import month_key, safe_cell
from api.lr_access import lr_identity, user_can_access_lr


def money(value, blank=False):
    text=str(value if value is not None else '').replace(',', '').replace('₹','').strip()
    if not text:return Decimal('0') if blank else None
    try:
        number=Decimal(text)
        return number.quantize(Decimal('.01'),rounding=ROUND_HALF_UP) if number.is_finite() else None
    except InvalidOperation:return None


def num(value):return float(value) if value is not None else None

def report(key,title,columns,rows,note='',numeric=()):
    return dict(id=key,title=title,columns=columns,rows=rows,note=note,numeric_columns=list(numeric))


def normalize(value):return re.sub(r'[^a-z0-9]','',str(value).casefold())


def expense_data(values,user,visible_lrs,month='',operating_only=False):
    aliases={
        'lr':{'lr','lrno','lrnumber','lorryreceiptnumber'},
        'date':{'date','expensedate','transactiondate'},
        'amount':{'amount','expenseamount','totalamount','amountinr','amountpaid'},
        'category':{'category','expensetype','expensecategory','head','expensehead'},
        'description':{'description','desciption','particulars','details'},
        'active':{'activeflag','activeinactiveflag','isactive','active'},
        'included_booking':{'includedinbooking','includedinbookingamount','alreadyinbooking'},
    }
    if not values:return [],[],[], 'Expenses tab is empty.'
    # Permit a title or notes above the header, without guessing column positions.
    candidates=[(i,row) for i,row in enumerate(values[:10]) if any(normalize(v) in aliases['amount']|aliases['lr']|aliases['category'] for v in row)]
    if not candidates:return [],[],[], 'Expenses headers were not recognized. Use LR Number, Date, Amount and Category headers for linked reporting.'
    index,headers=max(candidates,key=lambda pair:sum(normalize(v) in set().union(*aliases.values()) for v in pair[1]))
    positions={key:next((i for i,h in enumerate(headers) if normalize(h) in names),None) for key,names in aliases.items()}
    # Infer slash-date order from the entire column, including rows outside a
    # selected month. Sheets normally supplies serial dates, but text dates may
    # use US month/day order (for example 12/17/2026).
    date_index=positions['date']
    slash_dates=[str(row[date_index]).strip().split('/') for row in values[index+1:] if date_index is not None and date_index<len(row) and re.fullmatch(r'\d{1,2}/\d{1,2}/\d{4}',str(row[date_index]).strip())]
    month_first=any(int(parts[1])>12 for parts in slash_dates) and not any(int(parts[0])>12 for parts in slash_dates)
    if user['role']!='admin' and positions['lr'] is None:
        return [],[],[], 'Expense access requires an LR Number column linking each expense to an active LR in your range.'
    allowed={lr_identity(r['lr_number']) for r in visible_lrs}
    output=[];summary=defaultdict(lambda:[0,Decimal('0'),0]);months=set();missing_dates=0
    def get(row,key):
        i=positions[key]
        return row[i] if i is not None and i<len(row) else ''
    def expense_month(value):
        if isinstance(value,(int,float)) and not isinstance(value,bool):
            try:return (datetime(1899,12,30)+timedelta(days=value)).strftime('%Y-%m')
            except (ValueError,OverflowError):return 'undated'
        for fmt in ['%Y-%m-%d','%m/%d/%Y' if month_first else '%d/%m/%Y','%d-%b-%y','%d-%b-%Y','%d-%m-%Y','%Y-%m-%d %H:%M:%S']:
            try:return datetime.strptime(str(value).strip(),fmt).strftime('%Y-%m')
            except ValueError:pass
        return 'undated'
    for raw in values[index+1:]:
        if not any(str(v).strip() for v in raw):continue
        row=(list(raw)+['']*len(headers))[:len(headers)]
        if positions['active'] is not None and normalize(get(row,'active')) not in {'a','true','1','active','yes'}:continue
        if operating_only and normalize(get(row,'included_booking')) in {'yes','y','true','1','included'}:continue
        linked=str(get(row,'lr')).strip()
        if linked and lr_identity(linked) not in allowed:continue
        if not linked and user['role']!='admin':continue
        key=expense_month(get(row,'date'));months.add(key)
        if month and key!=month:continue
        # Render date serials as dates, preserving other observed sheet values.
        if positions['date'] is not None and isinstance(get(row,'date'),(int,float)):
            try:row[positions['date']]=(datetime(1899,12,30)+timedelta(days=get(row,'date'))).date().isoformat()
            except (ValueError,OverflowError):pass
        output.append(row)
        category=str(get(row,'category') if positions['category'] is not None else get(row,'description')).strip() or 'Uncategorized'
        bucket=summary[(key,category)];bucket[0]+=1
        amount=money(get(row,'amount'))
        if amount is None:bucket[2]+=1
        else:bucket[1]+=amount
    grouped=[[key,category,items[0],num(items[1]) if positions['amount'] is not None and items[0]>items[2] else None,items[2]] for (key,category),items in sorted(summary.items(),reverse=True)]
    note='Expense months use the Expenses date column. Unlinked expenses are admin-only. Expenses are reported separately from booking costs; no net-profit deduction is assumed.'
    if positions['amount'] is None:note+=' Amount column not recognized; expense totals are unavailable.'
    return [str(h or f'Column {i+1}') for i,h in enumerate(headers)],output,grouped,note,sorted(months,reverse=True),positions['amount']


def net_profit_report(records,expense_values,month='',expenses_unavailable=False):
    buckets=defaultdict(lambda:dict(revenue=Decimal('0'),cost=Decimal('0'),expenses=Decimal('0'),incomplete=0,invalid_expenses=0))
    for row in records:
        key=month_key(row)
        if (month and key!=month) or str(row.get('current_status','')).strip().casefold()=='cancelled':continue
        bucket=buckets[key]
        freight,others,cost=money(row.get('freight_amount')),money(row.get('others_amount'),True),money(row.get('booking_amount'))
        if None in (freight,others,cost):bucket['incomplete']+=1;continue
        bucket['revenue']+=freight+others;bucket['cost']+=cost
    expense=expense_data(expense_values,{'role':'admin'},records,month,operating_only=True)
    schema_unknown=bool(expense_values) and (len(expense)<6 or expense[5] is None)
    if len(expense)>4:
        for key,category,count,total,missing in expense[2]:
            buckets[key]['expenses']+=money(total) or Decimal('0')
            buckets[key]['invalid_expenses']+=missing
    rows=[]
    totals=dict(revenue=Decimal('0'),cost=Decimal('0'),expenses=Decimal('0'),incomplete=0,invalid_expenses=0)
    for key,bucket in sorted(buckets.items(),reverse=True):
        for field in totals:totals[field]+=bucket[field]
        gross=bucket['revenue']-bucket['cost'] if not bucket['incomplete'] else None
        expenses=bucket['expenses'] if not (bucket['invalid_expenses'] or schema_unknown or expenses_unavailable) else None
        net=gross-expenses if gross is not None and expenses is not None else None
        rows.append([key,num(bucket['revenue']),num(bucket['cost']),num(gross),num(expenses),num(net),num(net/bucket['revenue']*100) if net is not None and bucket['revenue'] else None,bucket['incomplete'],bucket['invalid_expenses']])
    gross=totals['revenue']-totals['cost'] if not totals['incomplete'] else None
    expenses=totals['expenses'] if not (totals['invalid_expenses'] or schema_unknown or expenses_unavailable) else None
    net=gross-expenses if gross is not None and expenses is not None else None
    note=('Company-wide active LRs: Freight + Others minus Booking Amount minus recorded operating expenses. Revenue uses LR Date; expenses use expense date. GST is excluded from revenue; expenses use amounts as entered. '
          'Expenses are treated as additional costs unless an optional Included in Booking column is Yes, which excludes them from this deduction. Verify this classification to avoid double counting. Cancelled LR revenue and booking are excluded. Undated entries are grouped separately; unknown amounts leave net profit unavailable.')
    if schema_unknown or expenses_unavailable:note+=' Expenses could not be read reliably; net profit is unavailable.'
    result=report('net-profit','Monthly Net Profit / Loss',['Month','Revenue (INR)','Booking cost (INR)','Gross profit/loss (INR)','Operating expenses (INR)','Net profit/loss (INR)','Net margin (%)','Incomplete LRs','Invalid expense amounts'],rows,note,list(range(1,9)))
    result['summary']=dict(revenue=num(totals['revenue']),cost=num(totals['cost']),gross=num(gross),expenses=num(expenses),net=num(net),incomplete=totals['incomplete'],invalid_expenses=totals['invalid_expenses'])
    result['months']=sorted({month_key(r) for r in records}|set(expense[4] if len(expense)>4 else []),reverse=True)
    return result


def build_reports(records,user,expense_values,users=None,month='',expenses_unavailable=False):
    selected=[r for r in records if not month or month_key(r)==month]
    months={month_key(r) for r in records}
    complete=[];missing=0;cancelled=0;monthly=defaultdict(lambda:[0,Decimal('0'),Decimal('0')])
    for row in selected:
        if str(row.get('current_status','')).strip().casefold()=='cancelled':cancelled+=1;continue
        freight,others,cost=money(row.get('freight_amount')),money(row.get('others_amount'),True),money(row.get('booking_amount'))
        if None in (freight,others,cost):missing+=1;continue
        revenue=freight+others;profit=revenue-cost
        complete.append([row['lr_number'],row.get('lr_date',''),row.get('vehicle_no',''),row.get('origin',''),row.get('destination',''),num(revenue),num(cost),num(profit),num(profit/revenue*100) if revenue else None])
        bucket=monthly[month_key(row)];bucket[0]+=1;bucket[1]+=revenue;bucket[2]+=cost
    financial=[[key,count,num(revenue),num(cost),num(revenue-cost),num((revenue-cost)/revenue*100) if revenue else None] for key,(count,revenue,cost) in sorted(monthly.items(),reverse=True)]
    note=f'Revenue = Freight + Others; cost = Booking Amount; GST excluded. {missing} incomplete and {cancelled} cancelled LRs excluded. Gross profit before overheads.'
    reports=[report('monthly','Monthly profitability',['LR Date month','LRs','Revenue (INR)','Booking cost (INR)','Gross profit/loss (INR)','Margin (%)'],financial,note,[1,2,3,4,5]),
             report('lr-profit','LR profitability',['LR Number','LR Date','Vehicle','Source','Destination','Revenue (INR)','Booking cost (INR)','Gross profit/loss (INR)','Margin (%)'],complete,note,[5,6,7,8])]
    outstanding=[];followup=[];operations=defaultdict(int)
    for row in selected:
        status=str(row.get('current_status') or 'No status').strip();operations[(month_key(row),status)]+=1
        balance=money(row.get('balance_amount'))
        if status.casefold()!='cancelled' and balance is not None and balance>0:
            outstanding.append([row['lr_number'],row.get('lr_date',''),row.get('consignee',''),row.get('vehicle_no',''),num(money(row.get('booking_amount'))),num(money(row.get('advance_amount'))),num(balance)])
        issues=[]
        if row.get('needs_review'):issues.append(str(row['needs_review']))
        if str(row.get('sla_status','')).strip()=='Overdue':issues.append('Overdue SLA')
        if status=='Delivered' and row.get('pod_status') not in ('Received','Not Applicable'):issues.append('POD not received')
        if issues and status.casefold()!='cancelled':followup.append([row['lr_number'],row.get('lr_date',''),status,row.get('owner',''),row.get('origin',''),row.get('destination',''),row.get('eta_date',''),row.get('pod_status',''),'; '.join(issues)])
    reports += [report('operations','Shipment status by month',['LR Date month','Status','LRs'],[[m,s,c] for (m,s),c in sorted(operations.items(),reverse=True)],'Active LRs only; includes cancelled status for operational reconciliation.',[2]),
                report('outstanding','Transporter balances',['LR Number','LR Date','Consignee','Vehicle','Booking (INR)','Advance (INR)','Balance (INR)'],outstanding,'Positive saved booking balances; cancelled LRs excluded. These are transporter balances, not customer receivables.',[4,5,6]),
                report('follow-up','Delivery, POD and review follow-up',['LR Number','LR Date','Status','Owner','Source','Destination','ETA','POD status','Follow-up'],followup,'Open review flags, overdue SLA and delivered LRs with missing POD; cancelled LRs excluded.')]
    expense=expense_data(expense_values,user,records,month)
    headers,items,grouped,expense_note=expense[:4]
    if len(expense)>4:months.update(expense[4])
    reports += [report('expenses','Expense register',headers,items,expense_note,[expense[5]] if len(expense)>5 and expense[5] is not None else []),
                report('expense-summary','Expenses by month and category / description',['Expense month','Category / description','Entries','Recorded amount (INR)','Missing/invalid amounts'],grouped,expense_note,[2,3,4])]
    if user['role']=='admin':
        net=net_profit_report(records,expense_values,month,expenses_unavailable)
        reports.insert(0,net);months.update(net['months'])
        access=[]
        for account in users or []:
            assigned=sum(user_can_access_lr(account,r['lr_number']) for r in selected) if account.get('active') else 0
            access.append([account['user_id'],account['display_name'],account['username'],account['role'],'Active' if account.get('active') else 'Inactive','All LRs' if account['role']=='admin' else account.get('lr_from',''),'All LRs' if account['role']=='admin' else account.get('lr_to',''),assigned])
        reports.append(report('user-access','User access and assigned LR coverage',['User ID','Name','Username','Role','Account status','LR from','LR to','Assigned active LRs'],access,'Admin-only. Counts reflect the report month, not user activity. Passwords and hashes are never exported.',[7]))
    return dict(reports=reports,months=sorted(months,reverse=True),month=month,scope='All active LRs' if user['role']=='admin' else f"Assigned active LRs: {user.get('lr_from','')} to {user.get('lr_to','')}")


def report_csv(item):
    stream=StringIO(newline='');writer=csv.writer(stream);writer.writerow(item['columns'])
    numeric=set(item['numeric_columns'])
    for row in item['rows']:writer.writerow([safe_cell(value,i in numeric) for i,value in enumerate(row)])
    return ('\ufeff'+stream.getvalue()).encode('utf-8')
