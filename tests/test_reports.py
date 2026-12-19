import csv
import io
import unittest
from api.reports import build_reports, report_csv, expense_data


class ReportsTest(unittest.TestCase):
    def setUp(self):
        self.admin={'role':'admin','user_id':'1'}
        self.editor={'role':'editor','user_id':'2','lr_from':'1010','lr_to':'1020'}
        self.records=[dict(lr_number='BLR-2026-1010',lr_date='2026-12-01',freight_amount='42000',others_amount='1000',booking_amount='41000',advance_amount='38000',balance_amount='3000',current_status='Delivered',pod_status='Pending',needs_review='Check POD')]
        self.expenses=[['LR Number','Expense Date','Category','Amount (₹)','Active'],['BLR-2026-1010','2026-12-02','Toll',100,'A'],['BLR-2026-2000','2026-12-02','Toll',999,'A'],['','2026-12-02','Office',300,'A'],['BLR-2026-1010','2026-12-02','Toll',500,'I']]

    def item(self,data,key):return next(r for r in data['reports'] if r['id']==key)

    def test_finance_and_followup(self):
        data=build_reports(self.records,self.editor,self.expenses)
        self.assertEqual(self.item(data,'monthly')['rows'][0][:5],['2026-12',1,43000,41000,2000])
        self.assertEqual(len(self.item(data,'outstanding')['rows']),1)
        self.assertIn('POD not received',self.item(data,'follow-up')['rows'][0][-1])
        self.assertNotIn('user-access',[r['id'] for r in data['reports']])
        self.assertEqual(self.item(build_reports(self.records,self.editor,self.expenses,month='2026-11'),'monthly')['rows'],[])

    def test_linked_expenses_and_active_scope(self):
        for role in ['editor','visitor']:
            data=build_reports(self.records,{**self.editor,'role':role},self.expenses)
            register=self.item(data,'expenses');self.assertEqual(len(register['rows']),1)
            self.assertNotIn('999',report_csv(register).decode())
            self.assertEqual(self.item(data,'expense-summary')['rows'][0][3],100)
        data=build_reports(self.records,self.admin,self.expenses)
        self.assertEqual(len(self.item(data,'expenses')['rows']),2)
        # Linked expenses for inactive or out-of-scope LRs never appear.
        self.assertEqual(self.item(build_reports([],self.editor,self.expenses),'expenses')['rows'],[])

    def test_unlinked_expenses_are_admin_only_and_schema_failure_is_explicit(self):
        raw=[['Date','Category','Amount'],['2026-12-01','Office',300]]
        self.assertEqual(len(self.item(build_reports(self.records,self.admin,raw),'expenses')['rows']),1)
        self.assertEqual(self.item(build_reports(self.records,self.editor,raw),'expenses')['rows'],[])
        unknown=[['X','Y'],['A','B']]
        self.assertIn('not recognized',self.item(build_reports(self.records,self.admin,unknown),'expenses')['note'])

    def test_user_access_never_includes_passwords(self):
        users=[dict(user_id='2',display_name='Sample',username='editor',role='editor',active=True,lr_from='1010',lr_to='1020',password_hash='secret-hash'),dict(user_id='3',display_name='Inactive',username='visitor',role='visitor',active=False,lr_from='1010',lr_to='1020',password_hash='other-secret')]
        data=build_reports(self.records,self.admin,self.expenses,users)
        item=self.item(data,'user-access');self.assertEqual(item['rows'][0][-1],1);self.assertEqual(item['rows'][1][-1],0)
        text=report_csv(item).decode();self.assertNotIn('secret',text);self.assertNotIn('Password',text)
        self.assertNotIn('user-access',[r['id'] for r in build_reports(self.records,self.editor,self.expenses,users)['reports']])

    def test_actual_expense_columns_and_month_day_dates(self):
        values=[['Date','Desciption','Amount'],['12/01/2026','Recharge - Prasad',3604],['12/17/2026','Get together Exp 17/12',10000],['12/01/2026','Couriers',800],['12/01/2026','LR Books',2400]]
        data=build_reports(self.records,self.admin,values,month='2026-12')
        self.assertEqual(len(self.item(data,'expenses')['rows']),4)
        summary=self.item(data,'expense-summary')['rows']
        self.assertEqual(sum(row[3] for row in summary),16804)
        self.assertEqual({row[0] for row in summary},{'2026-12'})
        self.assertEqual({row[1] for row in summary},{row[1] for row in values[1:]})
        for role in ['editor','visitor']:
            self.assertEqual(self.item(build_reports(self.records,{**self.editor,'role':role},values),'expenses')['rows'],[])

    def test_invalid_amounts_cancelled_and_missing_date(self):
        records=self.records+[dict(lr_number='X',freight_amount='100',booking_amount='0',current_status='Cancelled'),dict(lr_number='Y',freight_amount='',booking_amount='10')]
        data=build_reports(records,self.editor,[])
        self.assertIn('1 incomplete and 1 cancelled',self.item(data,'monthly')['note'])
        values=[['LR Number','Category','Amount'],['BLR-2026-1010','Toll','bad']]
        summary=self.item(build_reports(self.records,self.editor,values),'expense-summary')['rows'][0]
        self.assertEqual(summary[0],'undated');self.assertIsNone(summary[3]);self.assertEqual(summary[4],1)

    def test_report_csv_escapes_cells(self):
        data=build_reports(self.records,self.admin,[['Category','Amount'],['=CMD',-10]])
        item=self.item(data,'expenses')
        rows=list(csv.reader(io.StringIO(report_csv(item).decode('utf-8-sig'))))
        self.assertEqual(rows[1],["'=CMD",'-10'])


if __name__=='__main__':unittest.main()
