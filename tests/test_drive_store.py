import asyncio
import hashlib
import unittest
from unittest.mock import MagicMock, AsyncMock, patch
from api import drive_store as d, index
from migrate_drive import download


class DriveTests(unittest.TestCase):
    def test_copy_preview_replay_and_corruption(self):
        f = MagicMock()
        lr, url, data = 'LR-2026-1010','https://sample','sample'.encode()
        token = d.key(lr,url)
        item = dict(id='id',mimeType='image/jpeg',sha256Checksum=hashlib.sha256(data).hexdigest(),
                    appProperties={'lr':d.key(lr,'owner')})
        f.list.return_value.execute.side_effect = [{'files':[]}]*5 + [{'files':[item]}]*4
        f.create.return_value.execute.return_value = item
        f.get_media.return_value.execute.return_value = data
        for _ in range(2):
            d.save(f,lr,token,'test.jpg',data,'image/jpeg')
        self.assertEqual(f.create.call_count,5)
        self.assertEqual(d.read(f,lr,url),(data,'image/jpeg'))
        with self.assertRaises(ValueError):
            d.read(f,'another',d.PREFIX+token)
        f.get_media.return_value.execute.return_value = b'corrupt'
        with self.assertRaises(ValueError):
            d.read(f,lr,d.PREFIX+token)

    def test_origin(self):
        with self.assertRaises(ValueError):
            download('https://other.example/a','test.public.blob.vercel-storage.com')

    def test_unassigned(self):
        with patch.object(index,'list_lrs',AsyncMock(return_value={'records':[]})):
            with self.assertRaises(index.HTTPException) as error:
                asyncio.run(index.private_attachment(None,'a'*64))
            self.assertEqual(error.exception.status_code,404)


class ProductionCheckTests(unittest.TestCase):
    def test_manual_check(self):
        from fastapi.testclient import TestClient
        route = '/api/admin/drive-check'
        with TestClient(index.app) as client, patch.object(index, 'get_current_user') as user, \
                patch.object(d, 'service') as service, patch.dict(d.os.environ, {}, clear=True):
            user.return_value = None
            self.assertEqual(client.get(route).status_code, 401)
            for role in ['visitor','editor','admin']:
                user.return_value = dict(role=role,display_name='Sample')
                self.assertEqual('id="checkDrive"' in client.get('/').text, role=='admin')
                if role != 'admin':
                    self.assertEqual(client.get(route).status_code, 403)
            self.assertEqual(client.get(route).json(),dict(connection='missing',uploads=False,archive=False))
            service.assert_not_called()
            d.os.environ['LR_DRIVE_OAUTH_JSON']='mock'
            self.assertEqual(client.get(route).json()['connection'],'verified')
            service.side_effect = RuntimeError('private provider detail')
            result=client.get(route)
            self.assertEqual(result.json()['connection'],'failed')
            self.assertNotIn('private provider detail',result.text)
            self.assertIn('no-store',result.headers['cache-control'])

    def test_business_only(self):
        with patch.dict(d.os.environ,{'LR_DRIVE_OAUTH_JSON':'{}'},clear=True), \
                patch.object(d,'Credentials') as credentials, patch.object(d,'build') as build:
            with self.assertRaises(ValueError):
                d.service()
            credentials.from_authorized_user_info.assert_not_called()
            d.os.environ['LR_DRIVE_OAUTH_JSON']=d.json.dumps({'scopes':[d.SCOPE]})
            about=build.return_value.about.return_value.get.return_value.execute
            about.return_value={'user':{'emailAddress':'other@example.invalid'}}
            with self.assertRaises(ValueError):
                d.service()
            build.return_value.files.assert_not_called()
            about.return_value={'user':{'emailAddress':d.BUSINESS_ACCOUNT}}
            self.assertIs(d.service(),build.return_value.files.return_value)
