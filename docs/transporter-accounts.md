# Transporter bank details

Admins open **Bank details** beside Edit in the LR Ledger. For LRs that have
already left the live ledger, select the LR in Invoice PDF and use
**Transporter bank details for selected LR**. A new LR must be saved first.

Enter account holder, bank name, account number and IFSC, attach an image, or
provide both. All four text fields must be completed when entering bank details.
Account numbers stay text to preserve leading zeros. JPEG, PNG and WebP images
are supported up to 4 MB. A blank file selection preserves the existing image.
Uploading a new image replaces the current attachment while retaining history.

The first admin save creates a separate **Transporter Accounts** sheet.
Existing LR, Users, Expenses and payment columns are unchanged. Versioned
snapshots use columns A:L. Image bytes are base64-encoded in chunks in M:FD;
ordinary account reads fetch only A:L. Image content is fetched on demand.
Data is written RAW, and previous snapshots remain available for audit.
Stale or conflicting versions block subsequent saves until reviewed.

Only authenticated admins can use the read, save and image download endpoints.
Bank details are not included in general LR API responses, reports, exports,
invoices or public blob URLs. Spreadsheet-level sharing still controls who can
access this information directly in Google Sheets. The feature records details
only and does not initiate bank payments or verify account ownership.

No real bank details or images are used by automated tests. Tests use synthetic
account values and an embedded one-pixel image. Google Sheets is not a
transactional database; avoid simultaneous admin updates to the same LR.
