"""Regression checks for values from BLR-2026-1010 (no live Sheets writes)."""
import ast
import subprocess
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class EditValuesTest(unittest.TestCase):
    def test_next_lr_after_1014(self):
        import re
        tree = ast.parse((ROOT / 'api/index.py').read_text(encoding='utf-8'))
        helper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'next_lr_number')
        scope = {'re': re}
        exec(compile(ast.Module(body=[helper], type_ignores=[]), 'number-helper', 'exec'), scope)
        self.assertEqual(scope['next_lr_number'](['BLR-2026-1010', 'BLR-2026-1014'], 2026), 'BLR-2026-1015')
        # The recording shows a space after BLR on the latest saved record.
        self.assertEqual(scope['next_lr_number'](['BLR-2026-1013', 'BLR 2026-1014'], 2026), 'BLR-2026-1015')
        self.assertEqual(scope['next_lr_number'](['BLR-2026-1013', 'BLR\u00a02026-1014'], 2026), 'BLR-2026-1015')
        self.assertEqual(scope['next_lr_number'](['BLR-2026-1013', ' BLR – 2026 – 1014 '], 2026), 'BLR-2026-1015')
        self.assertEqual(scope['next_lr_number']([''] * 501 + ['BLR-2026-1014'], 2026), 'BLR-2026-1015')

    def test_sheet_date_text_and_serial(self):
        tree = ast.parse((ROOT / 'api/index.py').read_text(encoding='utf-8'))
        helper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'sheet_date_for_form')
        scope = dict(datetime=datetime, timedelta=timedelta)
        exec(compile(ast.Module(body=[helper], type_ignores=[]), 'date-helper', 'exec'), scope)
        convert = scope['sheet_date_for_form']
        self.assertEqual(convert('29-Nov-26'), '2026-11-29')
        self.assertEqual(convert('29-Nov-2026'), '2026-11-29')
        self.assertEqual(convert((datetime(2026, 11, 29) - datetime(1899, 12, 30)).days), '2026-11-29')
        self.assertEqual(convert(''), '')

    def test_exact_record_edit_and_save_values(self):
        html = (ROOT / 'templates/index.html').read_text(encoding='utf-8')
        script = html.split('<script>')[-1].split('</script>')[0]
        code = script[script.index('    function editFieldValue('):script.index('    function updateKPIs(')]
        harness = r'''
const assert = require('node:assert/strict');
const USER_ROLE = 'admin';
const record = {lr_number:'BLR-2026-1010', current_status:'In Transit', owner:'', origin:'Naidupeta', destination:'Krishnagiri', eta_date:'', pod_status:'Pending', lr_date:'29-Nov-26', consignor:'Greenlam Ltd', consignee:'Vimal Ltd', load_type:'FTL', vehicle_no:'AP07TN1399', material_goods:'MFC/panel', eway_bill_no:'102630025494/182630025513', dispatch_date:'', actual_delivery_date:'', freight_amount:'', booking_amount:'42,000.00', advance_amount:'38,000.00'};
const fields = Object.keys(record).map(name => {
 let stored = '';
 const type = name.endsWith('_date') ? 'date' : name.endsWith('_amount') ? 'number' : 'text';
 return {name, type, dataset:{}, get value(){return stored}, set value(v){ stored = this.type === 'number' && v !== '' && !Number.isFinite(Number(v)) ? '' : this.type === 'date' && v !== '' && !/^\d{4}-\d{2}-\d{2}$/.test(v) ? '' : v; }};
});
const allRecords=[record];
const form={elements:fields,reset(){fields.forEach(f=>f.value='')},querySelectorAll(){return []}};
global.document={getElementById(){return form}};
global.window={scrollTo(){}};
function showAlert(){}
'''
        checks = r'''
editRecord(record.lr_number);
const payload=Object.fromEntries(fields.map(f=>[f.name,f.value]));
assert.equal(payload.lr_date,'2026-11-29');
assert.equal(payload.booking_amount,'42000');
assert.equal(payload.advance_amount,'38000');
assert.equal(payload.freight_amount,'');
for (const key of ['lr_number','origin','destination','consignor','consignee','vehicle_no','eway_bill_no']) assert.equal(payload[key],record[key]);
assert.equal(editFieldValue({type:'number',dataset:{}},0),'0');
assert.equal(editFieldValue({type:'number',dataset:{}},'invalid'),'invalid');
'''
        result = subprocess.run(['node', '-'], input=harness + code + checks, encoding='utf-8', capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
