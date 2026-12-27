"""Driver page JavaScript test with synthetic geolocation and network only."""
import subprocess
import unittest
from pathlib import Path

class TrackingBrowserTest(unittest.TestCase):
    def test_consent_visibility_post_and_stop(self):
        raw=Path('templates/driver_track.html').read_text()
        script=raw.split('<script>')[1].split('</script>')[0]
        harness=r'''
const assert=require('node:assert/strict');
const nodes={start:{disabled:true},stop:{disabled:true},trip:{},status:{}};
const listeners={};global.document={hidden:false,getElementById:id=>nodes[id],addEventListener:(ev,fn)=>listeners[ev]=fn};
global.location={hash:'#token=test-only-no-real-device',pathname:'/driver-track'};global.history={replaceState(){}};
const mem={};global.sessionStorage={getItem:k=>mem[k],setItem:(k,v)=>mem[k]=v,removeItem:k=>delete mem[k]};
let gpsCb=null,watchCount=0,clears=0;
Object.defineProperty(global,'navigator',{value:{geolocation:{watchPosition(cb){gpsCb=cb;watchCount++;return watchCount;},clearWatch(){clears++;}}},configurable:true});
const requests=[];global.fetch=async(url,opt)=>{const body=JSON.parse(opt.body);requests.push(body);return {ok:true,json:async()=>body.action==='info'?{lr:'BLR-2099-9001',expires:'2099-12-31T00:00:00Z'}:body.action==='point'?{accepted:true}:{status:'ok'}};};
'''
        checks=r'''
(async()=>{await new Promise(setImmediate);assert.equal(watchCount,0);assert.deepEqual(requests.map(r=>r.action),['info']);assert.equal(nodes.start.disabled,false);
await nodes.start.onclick();assert.equal(watchCount,1);assert.deepEqual(requests.map(r=>r.action),['info','consent']);await gpsCb({coords:{latitude:12.9,longitude:79.8,accuracy:18}});assert.equal(requests.at(-1).action,'point');
await gpsCb({coords:{latitude:12.9,longitude:79.8,accuracy:18}});assert.equal(requests.filter(x=>x.action==='point').length,1);
document.hidden=true;listeners.visibilitychange();assert.equal(clears,1);await gpsCb({coords:{latitude:12.9,longitude:79.8,accuracy:18}});assert.equal(requests.filter(x=>x.action==='point').length,1);
document.hidden=false;listeners.visibilitychange();assert.equal(watchCount,2);await nodes.stop.onclick();assert.equal(clears,2);assert.equal(requests.at(-1).action,'stop');await gpsCb({coords:{latitude:12.9,longitude:79.8,accuracy:18}});assert.equal(requests.filter(x=>x.action==='point').length,1);assert.match(nodes.status.textContent,/stopped/);assert.equal(mem.blrGpsToken,undefined);
})().catch(e=>{console.error(e);process.exitCode=1});
'''
        result=subprocess.run(['node','-'],input=harness+script+checks,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

if __name__=='__main__':unittest.main()
