"""Private, app-created Drive files. No sharing or deletion calls."""
import hashlib
import io
import json
import os
import re
from datetime import date
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

SCOPE = 'https://www.googleapis.com/auth/drive.file'
FOLDER = 'application/vnd.google-apps.folder'
FIELDS = ('lr_image', 'rc_book_image', 'pan_card_image', 'received_copy')
TYPES = {'image/jpeg','image/png','image/gif','image/webp','application/pdf'}
PREFIX = '/api/lr-file/'


BUSINESS_ACCOUNT = 'blrlogisticsnaidupeta@gmail.com'


def service():
    info = json.loads(os.environ['LR_DRIVE_OAUTH_JSON'])
    if info.get('scopes') != [SCOPE]:
        raise ValueError('Expected only drive.file')
    creds = Credentials.from_authorized_user_info(info, [SCOPE])
    client = build('drive', 'v3', credentials=creds, cache_discovery=False)
    # Fail closed before reading or creating any files in an unintended account.
    user = client.about().get(fields='user(emailAddress)').execute().get('user', {})
    if user.get('emailAddress', '').casefold() != BUSINESS_ACCOUNT:
        raise ValueError('Unexpected Drive account')
    return client.files()


def key(lr, source):
    return hashlib.sha256((lr.strip().upper() + '\n' + source).encode()).hexdigest()


def find(files, token):
    assert re.fullmatch('[0-9a-f]{64}', token)
    query = "trashed=false and appProperties has { key='blrKey' and value='%s' }" % token
    hits = files.list(q=query,fields='files(id,mimeType,sha256Checksum,appProperties),incompleteSearch',
                      pageSize=2).execute()
    if hits.get('incompleteSearch') or len(hits['files']) > 1:
        raise ValueError('Ambiguous Drive result')
    return next(iter(hits['files']), None)


def folder(files, parent, name):
    token = key(parent, 'folder:'+name)
    existing = find(files, token)
    if existing:
        if existing['mimeType'] != FOLDER:
            raise ValueError('Invalid folder')
        return existing['id']
    return files.create(body=dict(name=name, parents=[parent], mimeType=FOLDER,
                            appProperties={'blrKey':token}), fields='id').execute()['id']


def save(files, lr, token, name, data, mime):
    if mime not in TYPES or not 0 < len(data) <= 4194304:
        raise ValueError('Unsupported attachment')
    item = find(files, token)
    if not item:
        year = re.search(r'(?<!\d)20\d\d(?!\d)', lr)
        parent = 'root'
        for part in ['BLR Logistics','LR Tracker',year[0] if year else str(date.today().year),lr]:
            parent = folder(files, parent, part)
        item = files.create(body=dict(name=name,parents=[parent],appProperties={'blrKey':token,'lr':key(lr,'owner')}),
            media_body=MediaIoBaseUpload(io.BytesIO(data),mimetype=mime),
            fields='id,mimeType,sha256Checksum,appProperties').execute()
    if item['mimeType'] != mime or item.get('sha256Checksum') != hashlib.sha256(data).hexdigest():
        raise ValueError('Verification failed')
    return item['id']


def read(files, lr, source):
    token = source[len(PREFIX):] if source.startswith(PREFIX) else key(lr,source)
    item = find(files, token)
    if not item or item['mimeType'] not in TYPES or item['appProperties'].get('lr') != key(lr,'owner'):
        raise ValueError('Unavailable')
    data = files.get_media(fileId=item['id']).execute()
    if hashlib.sha256(data).hexdigest() != item.get('sha256Checksum'):
        raise ValueError('Checksum mismatch')
    return data, item['mimeType']
