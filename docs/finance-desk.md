# LR finance desk — isolated pilot

This change adds a separate, append-only **LR Finance Events** sheet and an administrator-only Finance desk in the existing LR Tracker. It does not modify the existing LR Traffic Tracker or Expenses tabs, trigger a bank payment, rewrite any advance, or import past bank notices automatically.

## Deployment guard

By default, the feature is disabled, including on preview deployments. For an isolated test spreadsheet with the application's existing LR and Users tabs configured:

- Set `FINANCE_DESK_ENABLED=true`.
- Set `FINANCE_SPREADSHEET_ID` and `SPREADSHEET_ID` to the **same isolated spreadsheet**. A missing or mismatched ID rejects finance API requests.
- Set a high-entropy `SESSION_SECRET` of at least 32 characters; never use example credentials or publish secrets.
- Give the configured Sheets service only the necessary access to the test workbook.
- Sign in with an admin test account, open Finance desk, then explicitly initialize the new finance tab. Setup adds the sheet and header atomically and never overwrites an existing tab.

Do not set the finance enable flag or allowed spreadsheet on production until the proposed change, test dataset and opening-balance method have been reviewed. Do not paste real invoices, bank messages, account details or Sheets IDs into this public GitHub repository.

## How to record

| Event | Effect |
| --- | --- |
| Actual customer invoice | Adds the actual verified invoice total, including applicable tax. Generated invoice PDFs are not automatically assumed issued. |
| Customer receipt | Records a verified, allocated incoming payment. The recorded receivable is the sum of recorded invoices minus recorded receipts. Without an invoice the balance is unknown. Historical receipts must be backfilled before calling a balance reconciled. |
| Confirm existing advance (opening) | Captures the currently stored LR advance on a defined cutover date. The source must contain an explicit valid amount, including explicit zero for a new LR. |
| Historical advance evidence | Links a unique outgoing bank reference to an advance already included in the opening. Does **not** reduce payable again. |
| Additional transporter payment | Records a verified new payment after the opening. Controlled payable = booking cost minus confirmed opening minus new payments. Legacy balance remains unchanged. |
| Reverse incorrect event | Appends a correction against one existing event, preserving the original and audit trail. It does not reverse a bank transfer. |

Only manually confirmed, LR-allocated events should be posted. If a bank transfer covers multiple LRs, hold it for reconciliation rather than copying the total onto every LR. The first version blocks reusing a transaction reference within its direction across LRs. If a user changes legacy advance after opening, the finance desk marks the controlled payable unknown until reconciled; it never silently subtracts both. Existing editor/visitor access remains unchanged; administrators alone can read or record finance-event details with references.

Customer receivables and controlled transporter payables are **recorded** balances, not external bank statements. Credit and overpayment balances appear as negative figures with a warning. The positive-outstanding totals don't net credits against other LRs. Cancelled LRs require manual review. Duplicate LR identities and unmatched events are flagged. The existing gross-profit calculation still excludes GST and overheads. Actual net profit needs verified LR-linked additional expenses, with no double counting against booking costs or the Expenses tab; this release deliberately does not imply it has those data.

Use the two CSV exports for finance reconciliation. Reference, note and identifier fields are written RAW and exported as text-safe CSV cells.

## Pilot test and rollout

- Run `python -m unittest discover -s tests -q` with dependencies installed.
- Validate user roles; open the desk against a separate workbook with synthetic LRs; initialize once; enter an invoice, partial customer receipt, opening advance, historical confirmation, additional transporter payment, and reversal. Verify the ledger's original LR values remain unchanged.
- Confirm a repeated request does not create a second logical event. Google Sheets is not a transactional database; simultaneous conflicting writes are flagged and totals fail closed. Avoid simultaneous admin posting in the pilot. A conflict requires manual inspection of the restricted finance tab before retrying; never delete financial evidence.
- Reconcile the opening and historical invoice/receipt values against accounting records before enabling the production feature. No business data migration is implicit. Reverting the feature flag hides the new desk and blocks API calls while preserving the finance-event tab.

The automated tests use only synthetic data, fake Sheets services, and local HTTP requests.
