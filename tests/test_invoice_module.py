import subprocess
import unittest
from pathlib import Path


class InvoiceModuleTest(unittest.TestCase):
    def test_selection_refresh_and_invalid_amount(self):
        html=Path('templates/index.html').read_text(encoding='utf-8')
        code=html[html.index('    let invoiceRow = null'):html.index('    document.getElementById("invoiceForm").addEventListener')]
        harness="""
const assert=require('node:assert/strict');
const nodes=new Map();global.document={getElementById(id){if(!nodes.has(id))nodes.set(id,{value:'',textContent:'',disabled:false,options:[],addEventListener(){},replaceChildren(...items){this.options=items},add(item){this.options.push(item)}});return nodes.get(id)}};
global.Option=function(text,value){this.text=text;this.value=value;};
function ledgerAmount(value){return Number(String(value||'').replaceAll(',',''));}
let allRecords=[{row_num:11,lr_number:'BLR-2026-1011',freight_amount:'0'},{row_num:10,lr_number:'BLR-2026-1010',freight_amount:'42000',others_amount:'1000'}];
"""
        checks="""
populateInvoiceOptions();assert.equal(document.getElementById('invoiceSelect').options[1].text,'BLR-2026-1010');assert.equal(document.getElementById('invoiceDownload').disabled,true);
openInvoice(10);assert.equal(invoiceSelectedLR,'BLR-2026-1010');assert.match(document.getElementById('invoiceTotal').textContent,/50,740/);assert.equal(document.getElementById('invoiceDownload').disabled,false);
allRecords[1].row_num=20;populateInvoiceOptions();assert.equal(invoiceRow,20);
openInvoice(11);assert.equal(document.getElementById('invoiceDownload').disabled,true);
allRecords=[];populateInvoiceOptions();assert.equal(invoiceRow,null);assert.equal(document.getElementById('invoiceDownload').disabled,true);
"""
        result=subprocess.run(['node','-'],input=harness+code+checks,text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
