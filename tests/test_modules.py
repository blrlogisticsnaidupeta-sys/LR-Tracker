import subprocess
import unittest
from pathlib import Path


class ModulesTest(unittest.TestCase):
    def test_navigation_is_role_scoped_and_preserves_forms(self):
        html=Path('templates/index.html').read_text(encoding='utf-8')
        code=html[html.index("    let activeModule='ledger';"):html.index('    function labelMobileTables()')]
        harness="""
const assert=require('node:assert/strict');let USER_ROLE='admin';
const ids=['dashboardModule','ledgerModule','invoicePanel','paymentsPanel','reportsPanel','userAdminPanel','expensesPanel','financePanel','entryFormHome','operationsTips'];
const nodes=Object.fromEntries(ids.map(id=>[id,{id,hidden:false,value:'unsaved',toggleAttribute(k,hidden){this.hidden=hidden;}}]));
const buttons=['dashboard','ledger','payments','reports','users','expenses','finance'].map(module=>({dataset:{module},setAttribute(k,v){this[k]=v},removeAttribute(k){delete this[k]}}));
global.document={getElementById:id=>nodes[id],querySelectorAll:()=>buttons};
const loaded=[];async function loadPayments(){loaded.push('payments')}async function loadReports(){loaded.push('reports')}async function loadUsers(){loaded.push('users')}async function loadExpenses(){loaded.push('expenses')}async function loadFinance(){loaded.push('finance')}
function populateInvoiceOptions(){}
"""
        checks="""
(async()=>{
await openModule('payments');assert.equal(nodes.paymentsPanel.hidden,false);assert.equal(nodes.ledgerModule.hidden,true);assert.equal(nodes.entryFormHome.hidden,true);assert.deepEqual(loaded,['payments']);
await openModule('ledger');assert.equal(nodes.entryFormHome.hidden,false);assert.equal(nodes.entryFormHome.value,'unsaved');assert.equal(buttons.find(b=>b.dataset.module==='ledger')['aria-current'],'page');
await openModule('invoices');assert.equal(nodes.invoicePanel.hidden,false);assert.equal(nodes.ledgerModule.hidden,true);
await openModule('reports');await openModule('expenses');await openModule('users');assert.deepEqual(loaded,['payments','reports','expenses','users']);
for(const role of ['editor','visitor']){USER_ROLE=role;await openModule('ledger');for(const restricted of ['users','expenses','finance']){await openModule(restricted);assert.equal(activeModule,'ledger');}await openModule('payments');assert.equal(activeModule,'payments');}
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        result=subprocess.run(['node','-'],input=harness+code+checks,text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
