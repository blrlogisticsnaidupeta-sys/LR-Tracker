import unittest
from api.reports import net_profit_report,build_reports


class NetProfitTest(unittest.TestCase):
    def setUp(self):
        self.records=[dict(lr_number='BLR-2026-1010',lr_date='2026-12-01',freight_amount='42000',others_amount='1000',booking_amount='41000')]
        self.expenses=[['Date','Desciption','Amount'],['12/01/2026','Recharge - Prasad',3604],['12/17/2026','Get together',10000],['12/01/2026','Couriers',800],['12/01/2026','LR Books',2400]]

    def test_actual_expenses_reduce_net_not_gross(self):
        item=net_profit_report(self.records,self.expenses)
        self.assertEqual(item['summary']['gross'],2000)
        self.assertEqual(item['summary']['expenses'],16804)
        self.assertEqual(item['summary']['net'],-14804)
        self.assertEqual(item['rows'][0][:6],['2026-12',43000,41000,2000,16804,-14804])
        self.assertEqual(net_profit_report(self.records,self.expenses,'2026-11')['rows'],[])

    def test_booking_duplicates_and_expense_only_months(self):
        expenses=[['Date','Amount','Included in Booking'],['2026-12-01',500,'Yes'],['2026-12-01',100,'No'],['2026-11-01',200,'']]
        item=net_profit_report(self.records,expenses)
        self.assertEqual(item['summary']['expenses'],300)
        self.assertEqual(item['summary']['net'],1700)
        self.assertEqual(net_profit_report(self.records,expenses,'2026-11')['summary']['net'],-200)

    def test_unknown_values_are_not_zero(self):
        for expenses in [[['Date','Amount'],['2026-12-01','bad']],[['Unknown','Headers'],['x',100]]]:
            self.assertIsNone(net_profit_report(self.records,expenses)['summary']['net'])
        self.assertIsNone(net_profit_report(self.records,[],expenses_unavailable=True)['summary']['net'])
        self.assertEqual(net_profit_report(self.records,[])['summary']['net'],2000)
        missing=[dict(self.records[0],freight_amount='')]
        self.assertIsNone(net_profit_report(missing,self.expenses)['summary']['net'])

    def test_admin_only_report_and_cancelled_exclusion(self):
        for role in ('editor','visitor'):
            data=build_reports(self.records,dict(role=role,lr_from='1010',lr_to='1020'),self.expenses)
            self.assertNotIn('net-profit',[r['id'] for r in data['reports']])
        self.assertIn('net-profit',[r['id'] for r in build_reports(self.records,{'role':'admin'},self.expenses)['reports']])
        cancelled=[dict(self.records[0],current_status='Cancelled')]
        self.assertEqual(net_profit_report(cancelled,self.expenses)['summary']['net'],-16804)
