import unittest
from decimal import Decimal
import fitz
from api.invoice import invoice_amounts, build_invoice


class InvoiceTest(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(invoice_amounts('42,000.00'), (Decimal('42000.00'), Decimal('0.00'), Decimal('42000.00'), Decimal('7560.00'), Decimal('49560.00')))
        self.assertEqual(invoice_amounts('100.03'), (Decimal('100.03'), Decimal('0.00'), Decimal('100.03'), Decimal('18.01'), Decimal('118.04')))
        for value in ['', 'bad', 'NaN', 'Infinity', '-10', '0']:
            with self.assertRaises(ValueError):
                invoice_amounts(value)

    def test_others_is_taxable(self):
        self.assertEqual(invoice_amounts('42,000', '1,000'), (Decimal('42000.00'), Decimal('1000.00'), Decimal('43000.00'), Decimal('7740.00'), Decimal('50740.00')))
        for value in ('bad', 'NaN', 'Infinity', '-1'):
            with self.assertRaises(ValueError):invoice_amounts('42000',value)
        record=dict(lr_number='BLR-2026-1010',freight_amount='42000',others_amount='1000',consignor='Greenlam Ltd')
        with fitz.open(stream=build_invoice(record,'consignor','2026-12-09'),filetype='pdf') as pdf:
            self.assertEqual(len(pdf),1)
            text=pdf[0].get_text()
            for value in ('Others', '1,000.00', '43,000.00', '7,740.00', '50,740.00'):
                self.assertIn(value,text)

    def test_party_choice_and_letterhead(self):
        record = dict(lr_number='BLR-2026-1010',freight_amount='42000',consignor='Greenlam Ltd',consignee='Vimal Ltd',lr_date='2026-11-29')
        for party, name, other in [('consignor','Greenlam Ltd','Vimal Ltd'),('consignee','Vimal Ltd','Greenlam Ltd')]:
            content=build_invoice(record,party,'2026-12-09')
            with fitz.open(stream=content,filetype='pdf') as pdf:
                self.assertEqual(len(pdf),1)
                text=pdf[0].get_text()
                self.assertIn(name,text)
                self.assertNotIn(other,text)
                self.assertIn('7,560.00',text)
                self.assertIn('49,560.00',text)
                for detail in ('BANK DETAILS FOR PAYMENT','BLR ENTERPRISES','Kotak Mahindra Bank','9008064643','KKBK0009807','Current Account','Sands Gateway, Sarjapura Main Road'):
                    self.assertIn(detail,text)
                self.assertAlmostEqual(pdf[0].rect.width,595.28,places=1)
                self.assertTrue(pdf[0].get_images())
        with self.assertRaises(ValueError):build_invoice(record,'other','2026-12-09')
        with self.assertRaises(ValueError):build_invoice({**record,'consignee':''},'consignee','2026-12-09')

    def test_endpoint_uses_authenticated_fresh_record(self):
        import ast, asyncio
        from pathlib import Path
        source=ast.parse(Path('api/index.py').read_text(encoding='utf-8'))
        endpoint=next(n for n in source.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='download_invoice')
        endpoint.decorator_list=[]
        class HTTPError(Exception):
            def __init__(self,status_code,detail):self.status_code=status_code
        async def denied(request):raise HTTPError(401,'Authentication required')
        scope=dict(Request=object,HTTPException=HTTPError,list_lrs=denied)
        exec(compile(ast.Module(body=[endpoint],type_ignores=[]),'endpoint','exec'),scope)
        with self.assertRaises(HTTPError) as error:asyncio.run(scope['download_invoice'](None,10,'consignor'))
        self.assertEqual(error.exception.status_code,401)
        async def missing(request):return {'records':[]}
        scope['list_lrs']=missing
        with self.assertRaises(HTTPError) as error:asyncio.run(scope['download_invoice'](None,999,'consignor'))
        self.assertEqual(error.exception.status_code,404)


if __name__ == '__main__':unittest.main()
