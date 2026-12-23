import subprocess
import unittest
from pathlib import Path


class InlineEditTest(unittest.TestCase):
    def test_toggle_switch_reset_and_park(self):
        html=Path('templates/index.html').read_text(encoding='utf-8')
        code=html[html.index('    async function openNewLR()'):html.index('    function updateKPIs(')]
        harness=r'''
const assert=require('node:assert/strict');
class Node {
 constructor(id=''){this.id=id;this.children=[];this.parent=null;this.hidden=false;this.dataset={};this.attributes={};this.classList={add(){},remove(){}};}
 append(child){child.remove();this.children.push(child);child.parent=this;}
 remove(){if(this.parent){this.parent.children=this.parent.children.filter(c=>c!==this);this.parent=null;}}
 after(child){child.remove();const parent=this.parent;parent.children.splice(parent.children.indexOf(this)+1,0,child);child.parent=parent;}
 setAttribute(key,value){this.attributes[key]=value;}
 scrollIntoView(){} querySelectorAll(){return []}
}
const root=new Node(),home=new Node('entryFormHome'),body=new Node('recordsBody'),form=new Node('lrForm');
root.append(home);root.append(body);home.append(form);form.hidden=true;
const fields=[{name:'lr_number',value:'',type:'text',dataset:{}},{name:'owner',value:'',type:'text',dataset:{}}];fields.lr_number=fields[0];form.elements=fields;form.reset=()=>fields.forEach(f=>f.value='');
const row10=new Node('lr-row-10'),row11=new Node('lr-row-11');body.append(row10);body.append(row11);
const button10=new Node(),button11=new Node();button10.dataset.editRow='10';button11.dataset.editRow='11';
for(const id of ['submitBtn','alertBox','entryAlert','entryFormTitle'])root.append(new Node(id));
function find(node,id){return node.id===id?node:node.children.map(n=>find(n,id)).find(Boolean);}
global.document={getElementById:id=>find(root,id),createElement:()=>new Node(),querySelectorAll:()=>[button10,button11]};
let activeEditRow=null,editingRecord=false,lrNumberChanged=false,recordsLoaded=true,nextLRNumber='LR3';const USER_ROLE='admin';
const allRecords=[{row_num:10,lr_number:'LR1',owner:'First'},{row_num:11,lr_number:'LR2',owner:'Second'}];
function openModule(name){assert.equal(name,'ledger');}
function newEntryDefaults(){fields[0].value='LR3';}async function loadRecords(){};
'''
        checks=r'''
(async()=>{
editRecord('LR1');assert.equal(activeEditRow,10);assert.equal(body.children[1].id,'inlineEditor');assert.equal(form.parent.parent.id,'inlineEditor');assert.equal(button10.attributes['aria-expanded'],'true');assert.equal(fields[1].value,'First');
editRecord('LR1');assert.equal(activeEditRow,null);assert.equal(form.parent,home);assert.equal(form.hidden,true);assert.equal(find(root,'inlineEditor'),undefined);
editRecord('LR1');editRecord('LR2');assert.equal(activeEditRow,11);assert.equal(body.children.filter(n=>n.id==='inlineEditor').length,1);assert.equal(fields[1].value,'Second');assert.equal(button10.attributes['aria-expanded'],'false');
fields[1].value='Changed';parkInlineEditor();mountInlineEditor();assert.equal(fields[1].value,'Changed');assert.equal(form.parent.parent.id,'inlineEditor');
resetForm();assert.equal(activeEditRow,11);assert.equal(fields[1].value,'Second');
await openNewLR();assert.equal(activeEditRow,null);assert.equal(form.parent,home);assert.equal(form.hidden,false);assert.equal(fields[0].readOnly,false);assert.equal(fields[0].value,'LR3');
})().catch(error=>{console.error(error);process.exitCode=1});
'''
        # The real new-entry initializer unlocks the LR field; model that behavior here.
        harness=harness.replace("function newEntryDefaults(){fields[0].value='LR3';}","function newEntryDefaults(){fields[0].value='LR3';fields[0].readOnly=false;}")
        result=subprocess.run(['node','-'],input=harness+code+checks,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)


if __name__=='__main__':unittest.main()
