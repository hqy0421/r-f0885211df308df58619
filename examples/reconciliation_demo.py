"""
End-to-end demonstration of invoice/receipt reconciliation with agate.

Run with:

    python examples/reconciliation_demo.py

The script builds native agate tables for invoices and receipts, reconciles
them per customer and currency at a cutoff date using FIFO, prints the
allocation detail / document balances / aging tables, then applies a
correction (modify an old invoice, cancel a receipt) and shows that only the
affected account is recalculated while the previous snapshot stays intact.
"""

from datetime import date
from decimal import Decimal

import agate
from agate.recon import CANCEL, INVOICE, RECEIPT, UPDATE, DocumentChange, ReconciliationEngine

COLUMN_NAMES = ['customer', 'currency', 'document_no', 'document_date', 'amount']
COLUMN_TYPES = [agate.Text(), agate.Text(), agate.Text(), agate.Date(), agate.Number()]
CUTOFF = date(2026, 2, 1)


def main():
    invoices = agate.Table([
        ('Acme', 'USD', 'INV-1001', date(2026, 1, 1), Decimal('1000.00')),
        ('Acme', 'USD', 'INV-1002', date(2026, 1, 20), Decimal('1500.00')),
        ('Globex', 'EUR', 'INV-2001', date(2026, 1, 5), Decimal('800.00')),
        # Dated after the cutoff: held out, never matched or aged.
        ('Acme', 'USD', 'INV-1003', date(2026, 3, 1), Decimal('500.00')),
    ], COLUMN_NAMES, COLUMN_TYPES)

    receipts = agate.Table([
        # An advance receipt, dated before the first invoice.
        ('Acme', 'USD', 'RCP-5001', date(2025, 12, 28), Decimal('1200.00')),
        ('Acme', 'USD', 'RCP-5002', date(2026, 1, 15), Decimal('1000.00')),
        ('Globex', 'EUR', 'RCP-5003', date(2026, 1, 10), Decimal('800.00')),
    ], COLUMN_NAMES, COLUMN_TYPES)

    engine = ReconciliationEngine(invoices, receipts, CUTOFF)
    first = engine.snapshot

    print('=== Generation', first.generation, '— FIFO allocations (分摊明细) ===')
    first.allocations.print_table(max_columns=None)

    print('\n=== Document balances on both sides (两边单据余额) ===')
    first.balances.print_table(max_columns=None)

    print('\n=== Aging over open amounts only (账龄明细) ===')
    first.aging.print_table(max_columns=None)

    print('\n=== Aging summary (账龄汇总) ===')
    first.aging_summary.print_table(max_columns=None)

    print('\n=== Future documents (not participating) ===')
    first.future_documents.print_table(max_columns=None)

    # A correction batch touching both source tables at once. The batch is
    # validated atomically: if any change were illegal, nothing would apply.
    second = engine.apply_changes([
        DocumentChange(UPDATE, INVOICE, 'Acme', 'USD', 'INV-1001',
                       new_amount=Decimal('1100.00')),
        DocumentChange(CANCEL, RECEIPT, 'Acme', 'USD', 'RCP-5002'),
    ])

    print('\n=== Generation', second.generation, '— after correction (Acme/USD only) ===')
    second.balances.print_table(max_columns=None)
    second.aging_summary.print_table(max_columns=None)

    print('\nThe previous snapshot is untouched: generation', first.generation,
          'still has', len(first.balances.rows), 'balance rows.')
    print('The Globex/EUR account was not recomputed: its balances are unchanged.')


if __name__ == '__main__':
    main()
