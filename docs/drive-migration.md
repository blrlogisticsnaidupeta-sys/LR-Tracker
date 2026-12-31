# Private Drive rollout

Use the BLR account on a trusted desktop. Enable Drive API and configure a production OAuth desktop client for the business account. Authorize only drive.file. Keep the client file and resulting authorized-user JSON outside the repository. Using the project dependencies, run the following locally with a new private output path.

```python
from google_auth_oauthlib.flow import InstalledAppFlow
import os
flow = InstalledAppFlow.from_client_secrets_file(os.path.expanduser('~/client.json'), ['https://www.googleapis.com/auth/drive.file'])
creds = flow.run_local_server(port=0,access_type='offline',prompt='consent')
if not creds.refresh_token:
    raise RuntimeError('Offline access required')
with open(os.open(os.path.expanduser('~/lr-drive.json'), os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600),'w') as out:
    out.write(creds.to_json())
```

Store that JSON as LR_DRIVE_OAUTH_JSON through secure environment settings for the migration process and Vercel. Keep the same OAuth client and account. Existing Sheets settings stay separate. No secrets in chat or Git.

1. Use a test sheet and isolated account first. Enable LR_DRIVE_UPLOADS=1 in preview. Check image and PDF previews from mobile, assigned and unassigned accounts, folder ownership and privacy. Avoid sharing parent folders. Test concurrent uploads as Drive allows duplicate folder names.
2. With production settings run python migrate_drive.py to count references including inactive rows. Confirm the exact public hostname against the Vercel store. Inventory unreferenced blobs separately. The script covers sheet-linked files only.
3. After live authorization and preview verification enable LR_DRIVE_UPLOADS=1 in production. New attachment values use relative app paths. Keep this version's read handler when rolling back uploads.
4. Run python migrate_drive.py --copy-from HOSTNAME as one process. Repeat after any interruption. Investigate every failure and compare totals. Only enable LR_DRIVE_ARCHIVE=1 after full verification. This switches legacy HTTPS previews without writing back to Sheets. Check all four fields and PDF previews again.
5. Unset LR_DRIVE_ARCHIVE to restore original previews. Unset LR_DRIVE_UPLOADS to resume Blob uploads. Redeploy after flag changes. Preserve Drive credentials for new records. Original Blob URLs remain public to anyone with a link. Never delete originals without separate authorization.

## Code-only production smoke test

Before release confirm Vercel project lr-tracker, domain lr-tracker.vercel.app,
Git repository and production branch. Record the current deployment for rollback.
Verify both LR_DRIVE_UPLOADS and LR_DRIVE_ARCHIVE are absent or disabled.
Do not expose credentials or use the migration command during this check.

After a separately approved release, sign in as an administrator. Expand
Drive connection and select Check connection. With no OAuth configuration the
expected result is missing credentials and both switches disabled. With owner-supplied
authorized-user configuration, the scopes list must contain exactly drive.file
(full URL). The check queries Drive About for the expected business account.
It can refresh authorization in memory. It neither lists files nor tests write access.
A failure can indicate an incorrect account, missing scope metadata, expired
consent, disabled API or provider outage. Never paste provider responses into chat.

Check the ledger without saving or uploading anything. With both switches off,
existing Blob behavior continues, including writes if a user uploads a real file.
For rollback before any Drive writes, restore the recorded previous deployment.
After Drive writes, retain the private read handler and disable the switches instead.
