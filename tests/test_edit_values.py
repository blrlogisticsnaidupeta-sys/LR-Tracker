"""Regression checks for values from BLR-2026-1010 (no live Sheets writes)."""
import ast
import subprocess
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class EditValuesTest(unittest.TestCase):
    def test_initial_page_load_renders_without_filter_change(self):
        html = (ROOT / 'templates/index.html').read_text(encoding='utf-8')
        script = html.split('<script>')[-1].split('</script>')[0]
        harness = r"""
const assert=require('node:assert/strict');
class Element {
 constructor(){this.value='';this.textContent='';this.innerHTML='';this.options=[];this.dataset={};this.style={};this.elements={lr_number:{value:''},lr_date:{value:''}};}
 classList={toggle(){},add(){},remove(){}};remove(){} after(){} scrollIntoView(){} addEventListener(){} setAttribute(){} removeAttribute(){} append(){} querySelectorAll(){return []}
 replaceChildren(...children){this.options=children} add(option){this.options.push(option)}
}
const elements=new Map();
global.document={getElementById(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id)},createElement(){return new Element()},querySelectorAll(){return []}};
global.Option=function(text,value){this.text=text;this.value=value;};
global.fetch=async()=>({ok:true,status:200,json:async()=>({next_lr_number:'BLR-2026-1015',records:[{lr_number:'BLR-2026-1014',lr_date:'2026-12-03',current_status:'In Transit',booking_amount:'42000',balance_amount:'4000'}]})});
const requested=[];const fakeFetch=global.fetch;global.fetch=async(...args)=>{requested.push(args[0]);return fakeFetch(...args)};
"""
        checks = r"""
setImmediate(()=>{
assert.deepEqual(requested,['/api/lrs?include_payments=true']);
assert.equal(document.getElementById('filterSummary').textContent,'Showing 1 of 1 records');
assert.match(document.getElementById('recordsBody').innerHTML,/BLR-2026-1014/);
assert.match(document.getElementById('analysisBooking').textContent,/42,000/);
assert.equal(document.getElementById('filter-lr_number').options.length,2);
assert.equal(document.getElementById('refreshLedger').disabled,false);
assert.equal(document.getElementById('lrForm').elements.lr_number.readOnly,false);
document.getElementById('lrForm').elements.lr_number.value='BLR-2026-1018';lrNumberChanged=true;
newEntryDefaults();assert.equal(document.getElementById('lrForm').elements.lr_number.value,'BLR-2026-1018');
assert.equal(displayFilterValue(0),'0');assert.equal(displayFilterValue(null),'—');
document.getElementById('filter-current_status').value='In Transit';
renderRecords();assert.equal(document.getElementById('filterSummary').textContent,'Showing 1 of 1 records');
});
"""
        for role in ('admin', 'visitor'):
            result = subprocess.run(['node', '-'], input=harness + script.replace('{{ role }}', role) + checks, encoding='utf-8', capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_profit_and_loss(self):
        html = (ROOT / 'templates/index.html').read_text(encoding='utf-8')
        code = html[html.index('    function profitAndLoss('):html.index('    function dashboardStats(')]
        harness = "const assert=require('node:assert/strict');function lrMonth(r){return r.lr_date ? r.lr_date.slice(0,7) : 'undated'};"
        checks = """
const rows=[
{freight_amount:'42,000.00',others_amount:'1000',booking_amount:'41000',lr_date:'2026-12-01',advance_amount:'999999',balance_amount:'999999'},
{freight_amount:'10000',booking_amount:'12000',others_amount:'',lr_date:'2026-11-01'},
{freight_amount:'99999',booking_amount:'0',current_status:'Cancelled'},
{freight_amount:'1000',booking_amount:''},
{freight_amount:'bad',booking_amount:'200'}];
const p=profitAndLoss(rows);
assert.equal(p.revenue,53000);assert.equal(p.cost,53000);assert.equal(p.profit,0);assert.equal(p.margin,0);
assert.equal(p.included,2);assert.equal(p.incomplete,2);assert.equal(p.cancelled,1);
assert.equal(p.months[0].month,'2026-12');assert.equal(p.months[0].profit,2000);assert.equal(p.months[1].profit,-2000);
assert.equal(profitAndLoss([rows[0]]).profit,2000);
assert.equal(profitAndLoss([{freight_amount:'0',booking_amount:'100'}]).margin,null);
assert.equal(profitAndLoss([]).margin,null);assert.equal(profitAndLoss([]).months.length,0);
assert.equal(profitAndLoss([{freight_amount:'0.10',others_amount:'0.20',booking_amount:'0.05'}]).profit,0.25);
assert.equal(profitAndLoss([{freight_amount:'100',booking_amount:'0',others_amount:'bad'}]).included,0);
assert.equal(profitAndLoss([{freight_amount:'100',booking_amount:0}]).profit,100);
"""
        result=subprocess.run(['node','-'],input=harness+code+checks,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_dashboard_totals_and_counts(self):
        html = (ROOT / 'templates/index.html').read_text(encoding='utf-8')
        code = html[html.index('    function ledgerAmount('):html.index('    function dashboardBars(')]
        harness = "const assert=require('node:assert/strict');function lrMonth(r){return r.lr_date ? r.lr_date.slice(0,7) : 'undated'};"
        checks = """
const records=[{booking_amount:'42,000.00',advance_amount:'38000',balance_amount:'4000',others_amount:'500',lr_date:'2026-11-29',current_status:'Delivered',pod_status:'Pending',origin:'A',destination:'B',needs_review:'Check'}, {booking_amount:'1000',balance_amount:0,others_amount:'25',current_status:'In Transit',sla_status:'Overdue'}];
const stats=dashboardStats(records);
assert.equal(stats.booking,43000);assert.equal(stats.advance,38000);assert.equal(stats.balance,4000);assert.equal(stats.others,525);
assert.deepEqual(stats.followup.map(x=>x[1]),[1,1,1,1]);assert.equal(stats.months.length,2);
assert.equal(dashboardStats([records[0]]).booking,42000);
assert.equal(dashboardStats([]).booking,0);assert.equal(dashboardStats([]).routes.length,0);
assert.equal(ledgerAmount(''),0);assert.equal(ledgerAmount('bad'),0);assert.equal(ledgerAmount('-100'),-100);
"""
        result = subprocess.run(['node', '-'], input=harness + code + checks, encoding='utf-8', capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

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
const USER_ROLE = 'admin';let activeEditRow=null;let editingRecord=false;
const record = {row_num:10,lr_number:'BLR-2026-1010', current_status:'In Transit', owner:'', origin:'Naidupeta', destination:'Krishnagiri', eta_date:'', pod_status:'Pending', lr_date:'29-Nov-26', consignor:'Greenlam Ltd', consignee:'Vimal Ltd', load_type:'FTL', vehicle_no:'AP07TN1399', material_goods:'MFC/panel', eway_bill_no:'102630025494/182630025513', dispatch_date:'', actual_delivery_date:'', freight_amount:'', booking_amount:'42,000.00', advance_amount:'38,000.00'};
const fields = Object.keys(record).map(name => {
 let stored = '';
 const type = name.endsWith('_date') ? 'date' : name.endsWith('_amount') ? 'number' : 'text';
 return {name, type, dataset:{}, get value(){return stored}, set value(v){ stored = this.type === 'number' && v !== '' && !Number.isFinite(Number(v)) ? '' : this.type === 'date' && v !== '' && !/^\d{4}-\d{2}-\d{2}$/.test(v) ? '' : v; }};
});
const allRecords=[record];
fields.lr_number=fields.find(f=>f.name==='lr_number') || {};
const form={elements:fields,classList:{add(){},remove(){}},append(){},remove(){},after(){},scrollIntoView(){},setAttribute(){},reset(){fields.forEach(f=>f.value='')},querySelectorAll(){return []}};
global.document={getElementById(){return form},createElement(){return {append(){},scrollIntoView(){}}},querySelectorAll(){return []}};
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
