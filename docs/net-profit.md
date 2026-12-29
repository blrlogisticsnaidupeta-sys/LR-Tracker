# Monthly net profit

Admins have a company-wide Net Profit / Loss section on Dashboard, plus a
Monthly Net Profit / Loss report with month selection and CSV export.
Editors and visitors retain their existing assigned-LR gross profit views;
company net-profit requests and exports are denied for those roles.

Revenue is Freight + Others, excluding GST. Booking Amount is transport cost.
Gross profit is revenue minus booking cost. Net profit deducts recorded
operating expenses from that gross profit. This view uses recorded amounts,
not bank balances, receipts or a tax calculation. Expense tax is not separately
adjusted: expense amounts are deducted as entered.

Revenue and booking use LR Date; expenses use expense date. Accounting month
is independent of dashboard LR-column filters. Expense-only months are included.
Undated entries appear separately. Cancelled LR revenue and booking are excluded;
recorded expenses remain costs. Only active LRs are included, consistent with
other reports. Linked expenses follow that active LR scope; unlinked company
expenses are included for admins.

Expenses are assumed additional to Booking Amount. To prevent subtracting the
same cost twice, optionally add an **Included in Booking** column to Expenses
and mark an already-covered cost **Yes**. Those rows remain in the expense
register but are excluded from the net-profit deduction. No existing sheet or
classification is changed automatically. Review classification before relying
on net profit.

Missing LR amounts, invalid expense amounts, unrecognized headers or an expense
read failure leave net profit unavailable rather than reporting an assumed zero.
An empty, successfully read Expenses tab counts as zero expenses. Incomplete
counts are included in the monthly report.
