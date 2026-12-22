# Invoice Payment Tracker

Open **Invoice payments** from the navigation. Admins can update any active,
unique, non-cancelled LR. Editors and visitors can view active LRs within the
range assigned in Users G/H. Their API response excludes bank references,
remarks and the recording administrator. Direct write requests are admin-only.

Select Update, confirm the actual invoice total (the initial suggestion includes
18% GST on Freight + Others), and enter submission and optional due dates.
Choose Submitted or Awaiting credit. When money credits the bank, enter the
cumulative received amount, latest bank credit date and UTR/reference. A partial
amount displays Partially paid; the full amount displays Cleared. An unpaid
balance past its due date is flagged Overdue. Unknown totals are not treated as
zero. No status implies that a bank statement has been imported or reconciled.

On the first admin save, the app creates **Invoice Payment Tracker** in the
configured spreadsheet. Each save appends a versioned snapshot with update ID,
LR, payment details, administrator ID and timestamp. Existing LR, Expenses and
LR Finance Events tabs are unchanged. Previous snapshots remain available in
the sheet for corrections and audit. Refresh before correcting an existing
entry; describe the reason in Remarks. Conflicting versions stop further saves
until the history has been reviewed. Avoid simultaneous admin updates to the
same LR; Sheets is not a transactional database.

The tracker is independent of the existing Finance desk. A payment saved here
does not post a finance event or change LR advance/balance formulas. Multiple
credits use a cumulative received total; each snapshot preserves the reference
and date entered at that update. No bank transfers are initiated.
