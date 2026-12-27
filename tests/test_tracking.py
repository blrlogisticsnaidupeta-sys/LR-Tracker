"""GPS pilot tests use only synthetic LR / Sheets data."""
import copy
from datetime import timedelta
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from api import index, tracking


class TrackingTest(unittest.TestCase):
    def setUp(self):
        env=patch.dict(os.environ,{'GPS_TRACKING_ENABLED':'true','GPS_TRACKING_SPREADSHEET_ID':'synthetic-gps','SPREADSHEET_ID':'synthetic-ledger','SESSION_SECRET':'synthetic-privacy-test-secret-never-production'})
        env.start();self.addCleanup(env.stop)
        self.lr='BLR-2099-9001';self.other='BLR-2099-9002';self.rows=[];self.data=None;self.writes=[]
        for lr,status in [(self.lr,'In Transit'),(self.other,'Delivered')]:
            row=['']*34;row[0]=lr;row[1]=status;row[3]='Example A';row[4]='Example B';row[12]='TEST-ONLY';row[33]='A';self.rows.append(row)
        owner=self
        class Fake:
            def spreadsheets(self):return self
            def values(self):return self
            def get(self,**kw):self.op=('read' if 'range' in kw else 'meta',kw);return self
            def batchUpdate(self,**kw):self.op=('setup',kw);return self
            def append(self,**kw):self.op=('append',kw);return self
            def execute(self):
                op,kw=self.op
                if kw['spreadsheetId']=='synthetic-ledger':
                    assert op=='read' and kw['range']=="'LR Traffic Tracker'!A10:AH";return {'values':copy.deepcopy(owner.rows)}
                assert kw['spreadsheetId']=='synthetic-gps',kw
                if op=='meta':return {'sheets':[] if owner.data is None else [{'properties':{'title':tracking.SHEET}}]}
                if op=='read':assert kw['range']==tracking.RANGE;return {'values':copy.deepcopy(owner.data)}
                if op=='setup':
                    req=kw['body']['requests'];assert req[0]['addSheet']['properties']['title']==tracking.SHEET
                    owner.data=[[v['userEnteredValue']['stringValue'] for v in req[1]['updateCells']['rows'][0]['values']]]
                if op=='append':
                    assert kw['range']==tracking.RANGE and kw['valueInputOption']=='RAW';owner.data.extend(copy.deepcopy(kw['body']['values']))
                owner.writes.append(op);return {}
        f=patch.object(index,'get_sheets_service',Fake);f.start();self.addCleanup(f.stop)
        self.role='admin';u=patch.object(index,'get_current_user',lambda req: {'role':self.role,'display_name':'Synthetic User','user_id':'99'} if self.role else None);u.start();self.addCleanup(u.stop)
        self.client=TestClient(index.app,base_url='https://testserver')

    def create_trip(self):
        self.assertTrue(self.client.post('/api/tracking/setup').json()['created'])
        r=self.client.post('/api/tracking/trips',json={'lr_number':self.lr});self.assertEqual(r.status_code,200,r.text);return r.json()

    def driver(self,t,action,**kw):return self.client.post('/api/tracking/driver',json={'token':t['token'],'action':action,**kw})

    def test_full_consent_trip_lifecycle(self):
        self.assertIn('GPS Tracking',self.client.get('/').text)
        self.assertIn('I agree',self.client.get('/driver-track').text)
        self.assertFalse(self.client.get('/api/tracking').json()['ready'])
        t=self.create_trip();self.assertNotIn(t['token'],str(self.data))
        self.assertEqual(self.client.post('/api/tracking/trips',json={'lr_number':self.lr}).status_code,409)
        self.assertEqual(self.client.post('/api/tracking/trips',json={'lr_number':self.other}).status_code,409)
        self.assertNotIn('token',self.client.get('/api/tracking').json()['trips'][0])
        self.role=None
        info=self.driver(t,'info').json();self.assertEqual(info['lr'],self.lr);self.assertNotIn('last',info)
        self.assertEqual(self.driver(t,'point',latitude=12.9,longitude=79.8,accuracy=20).status_code,403)
        self.assertEqual(self.driver(t,'consent').status_code,200)
        self.assertEqual(self.driver(t,'point',latitude=120,longitude=79.8,accuracy=20).status_code,400)
        self.assertTrue(self.driver(t,'point',latitude=12.9,longitude=79.8,accuracy=20).json()['accepted'])
        self.assertFalse(self.driver(t,'point',latitude=12.91,longitude=79.81,accuracy=20).json()['accepted'])
        self.assertEqual(self.client.get('/api/tracking').status_code,401)
        self.role='admin';trip=self.client.get('/api/tracking').json()['trips'][0];self.assertEqual(trip['last']['latitude'],12.9);self.assertEqual(trip['status'],'Sharing')
        self.role=None;self.assertEqual(self.driver(t,'stop').json()['status'],'Stopped');self.assertEqual(self.driver(t,'point',latitude=12.9,longitude=79.8,accuracy=20).status_code,410)
        self.role='admin';self.assertEqual(self.client.get('/api/tracking').json()['trips'][0]['status'],'Stopped')
        self.assertEqual(self.writes,['setup','append','append','append','append'])

    def test_closed_lr_revokes_and_expiration(self):
        t=self.create_trip();self.driver(t,'consent');self.rows[0][1]='Delivered';self.assertEqual(self.driver(t,'point',latitude=12,longitude=79,accuracy=4).status_code,410)
        self.rows[0][1]='In Transit';self.assertEqual(self.driver(t,'info').status_code,410)
        self.assertEqual(self.client.get('/api/tracking').json()['trips'][0]['status'],'Stopped')
        self.assertEqual(self.client.post('/api/tracking/trips',json={'lr_number':self.lr}).status_code,200)
        with patch.object(tracking,'now_utc',lambda: tracking.datetime.now(tracking.timezone.utc)+timedelta(days=4)):
            self.assertEqual(self.client.get('/api/tracking').json()['trips'][0]['status'],'Expired')

    def test_disabled_roles_invalid_token_and_storage_isolation(self):
        self.role='visitor';self.assertEqual(self.client.get('/api/tracking').status_code,403);self.assertNotIn('id="gpsTrackingPanel"',self.client.get('/').text)
        self.role='admin'
        with patch.dict(os.environ,GPS_TRACKING_ENABLED='false'):
            self.assertEqual(self.client.get('/driver-track').status_code,404);self.assertEqual(self.client.get('/api/tracking').status_code,404);self.assertNotIn('id="gpsTrackingPanel"',self.client.get('/').text)
        with patch.dict(os.environ,GPS_TRACKING_SPREADSHEET_ID='synthetic-ledger'):
            self.assertEqual(self.client.post('/api/tracking/setup').status_code,503)
        self.assertEqual(self.driver({'token':'bogus-token-no-access'},'info').status_code,403)
        self.assertEqual(self.writes,[])

    def test_admin_revocation_and_stale_badge(self):
        t=self.create_trip();self.driver(t,'consent');self.driver(t,'point',latitude=12,longitude=79,accuracy=20)
        with patch.object(tracking,'now_utc',lambda:tracking.datetime.now(tracking.timezone.utc)+timedelta(minutes=8)):
            self.assertEqual(self.client.get('/api/tracking').json()['trips'][0]['status'],'Stale / offline')
        self.assertEqual(self.client.post('/api/tracking/trips/'+t['id']+'/stop').status_code,200)
        self.assertEqual(self.driver(t,'info').status_code,410)

if __name__=='__main__':unittest.main()
