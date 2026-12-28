import subprocess
import unittest
from pathlib import Path


class NotificationTest(unittest.TestCase):
    def test_new_messages_replace_old_timers_and_errors_remain(self):
        html=Path('templates/index.html').read_text(encoding='utf-8')
        code=html[html.index('    let alertDismissTimer ='):html.index('    document.getElementById("lrForm")?.addEventListener("input"')]
        harness="""
const assert=require('node:assert/strict');let activeEditRow=null;
const boxes=Object.fromEntries(['alertBox','entryAlert'].map(id=>[id,{textContent:'',hidden:true,setAttribute(k,v){this[k]=v},classList:{add(){boxes[id].hidden=true},remove(){boxes[id].hidden=false}}}]));
global.document={getElementById:id=>boxes[id]};let next=0;const timers=new Map();
global.setTimeout=(fn,delay)=>{assert.equal(delay,5000);timers.set(++next,fn);return next};global.clearTimeout=id=>timers.delete(id);
"""
        checks="""
showAlert('LR 1010 updated successfully.');assert.equal(boxes.alertBox.hidden,false);assert.equal(timers.size,1);
showAlert('LR 1024 updated successfully.');assert.equal(timers.size,1);assert.match(boxes.alertBox.textContent,/1024/);
[...timers.values()][0]();assert.equal(boxes.alertBox.hidden,true);assert.equal(boxes.alertBox.textContent,'');
showAlert('Saved');activeEditRow=34;showAlert('Save failed',true);assert.equal(timers.size,0);assert.equal(boxes.alertBox.hidden,true);assert.equal(boxes.entryAlert.role,'alert');assert.equal(boxes.entryAlert.hidden,false);
clearNotifications();assert.equal(boxes.entryAlert.hidden,true);
"""
        result=subprocess.run(['node','-'],input=harness+code+checks,text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
