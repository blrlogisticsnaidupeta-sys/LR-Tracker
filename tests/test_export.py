import csv
import io
import unittest
from api.export import export_csv, filtered_records


class ExportTest(unittest.TestCase):
    def test_columns_amounts_and_excel_safety(self):
        record=dict(lr_number='BLR-2026-1010',lr_date='2026-12-01',vehicle_no='AP07TN1399',origin='Naidupeta, AP',destination='=unsafe',freight_amount='42,000.50',booking_amount='41000',advance_amount=0,balance_amount='-100',others_amount='')
        content=export_csv([record],{})
        self.assertTrue(content.startswith(b'\xef\xbb\xbf'))
        rows=list(csv.reader(io.StringIO(content.decode('utf-8-sig'))))
        self.assertEqual(len(rows[0]),10)
        self.assertEqual(rows[1],['BLR-2026-1010','2026-12-01','AP07TN1399','Naidupeta, AP',"'=unsafe",'42000.50','41000','0','-100',''])

    def test_filters_sort_and_empty(self):
        records=[dict(lr_number='LR-10',lr_date='2026-12-01',current_status='Delivered'),dict(lr_number='LR-2',lr_date='2026-12-02',current_status='In Transit'),dict(lr_number='LR-3',lr_date='2026-11-01'),dict(lr_number='LR-0',lr_date='')]
        self.assertEqual([r['lr_number'] for r in filtered_records(records,{})],['LR-2','LR-10','LR-3','LR-0'])
        self.assertEqual(len(filtered_records(records,{'month':'2026-12','current_status':'Delivered'})),1)
        self.assertEqual(len(filtered_records(records,{'month':'undated'})),1)
        self.assertEqual(len(list(csv.reader(io.StringIO(export_csv([],{}).decode('utf-8-sig'))))),1)
        with self.assertRaises(ValueError):export_csv(records,{'user_id':'1'})


if __name__=='__main__':unittest.main()
