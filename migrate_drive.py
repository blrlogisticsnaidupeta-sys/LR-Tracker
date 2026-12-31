"""Read-only Sheets inventory. Copy only from the operator-confirmed Blob hostname."""
import argparse
import os
import re
from urllib.parse import urlsplit
import requests
from api import drive_store as drive


def download(url, host):
    parts = urlsplit(url)
    if (not re.fullmatch(r'[a-zA-Z0-9-]+\.public\.blob\.vercel-storage\.com', host)
            or parts.scheme != 'https' or parts.netloc != host):
        raise ValueError('Unexpected origin')
    with requests.get(url,stream=True,timeout=30,allow_redirects=False) as r:
        if r.status_code != 200:
            raise ValueError('Download failed')
        return r.raw.read(4194305), r.headers['Content-Type'].split(';')[0]


def main():
    from api.index import get_sheets_service, SHEET_NAME
    parser = argparse.ArgumentParser()
    parser.add_argument('--copy-from',help='Exact verified Blob store hostname')
    args = parser.parse_args()
    rows = get_sheets_service().spreadsheets().values().get(
        spreadsheetId=os.environ['SPREADSHEET_ID'],range=f"'{SHEET_NAME}'!A10:AF").execute().get('values',[])
    files = drive.service() if args.copy_from else None
    count = verified = failed = 0
    for number,row in enumerate(rows,10):
        for field,url in zip(drive.FIELDS,row[28:32]):
            if not url or str(url).startswith(drive.PREFIX):
                continue
            count += 1
            if not files:
                continue
            try:
                lr = str(row[0]).strip()
                if not lr:
                    raise ValueError('Missing LR')
                data,mime = download(url,args.copy_from)
                token = drive.key(lr,url)
                drive.save(files,lr,token,field+'-'+token[:12]+'.'+mime.split('/')[-1],data,mime)
                if drive.read(files,lr,url) != (data,mime):
                    raise ValueError('Readback mismatch')
                verified += 1
            except Exception as error:
                print(number,field,type(error).__name__)
                failed += 1
    print('References',count,'Verified',verified,'Failed',failed)
    if failed:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
