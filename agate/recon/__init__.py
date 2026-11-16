"""
Invoice/receipt reconciliation (核销) built on top of agate.

This subpackage reconciles sales invoices against receipts *per customer and
per currency*. At a configurable cutoff date it matches the two sides in FIFO
order (document date, then document number) and exposes the result as native
agate :class:`agate.Table` objects:

* the FIFO allocation detail (分摊明细),
* the post-matching balances of the documents on both sides (两边单据余额),
* aging detail and bucket summaries over **open amounts only** (账龄).

Receipts dated before the invoices they clear (advances / 预收) keep their
unapplied remainder as an open, aged receipt balance. Documents dated after
the cutoff never participate.

Corrections — inserting, modifying or cancelling an old document — are applied
in validated, atomic batches. The batch is checked in full before anything
changes, an illegal batch leaves the previous result intact, and only the
accounts touched by the batch are re-matched: the downstream allocations of the
changed account are withdrawn and recalculated while every other account keeps
its cached result. All amounts stay exact :class:`decimal.Decimal` values.

Example:

    >>> from datetime import date
    >>> from decimal import Decimal
    >>> import agate
    >>> from agate.recon import ReconciliationEngine
    >>> invoices = agate.Table([
    ...     ('C1', 'USD', 'INV-1', date(2026, 1, 1), Decimal('100')),
    ... ], ['customer', 'currency', 'document_no', 'document_date', 'amount'],
    ...    [agate.Text(), agate.Text(), agate.Text(), agate.Date(), agate.Number()])
    >>> receipts = agate.Table([
    ...     ('C1', 'USD', 'RCP-1', date(2026, 1, 10), Decimal('60')),
    ... ], ['customer', 'currency', 'document_no', 'document_date', 'amount'],
    ...    [agate.Text(), agate.Text(), agate.Text(), agate.Date(), agate.Number()])
    >>> engine = ReconciliationEngine(invoices, receipts, date(2026, 2, 1))
    >>> engine.snapshot.balances.rows[0]['open_amount']
    Decimal('40')
"""

from agate.recon.documents import (CANCEL, DEFAULT_AGING_BUCKETS, DEFAULT_COLUMNS, INSERT, INVOICE, RECEIPT, UPDATE,
                                   DocumentChange, DocumentRecord)
from agate.recon.engine import ReconciliationEngine
from agate.recon.exceptions import (AgingBucketError, DocumentNotFoundError, DuplicateChangeError,
                                    DuplicateDocumentError, ReconciliationError, ReconciliationValidationError)
from agate.recon.matching import AccountResult, Allocation
from agate.recon.snapshot import ReconciliationSnapshot

__all__ = [
    'ReconciliationEngine',
    'ReconciliationSnapshot',
    'DocumentChange',
    'DocumentRecord',
    'Allocation',
    'AccountResult',
    'INVOICE',
    'RECEIPT',
    'INSERT',
    'UPDATE',
    'CANCEL',
    'DEFAULT_COLUMNS',
    'DEFAULT_AGING_BUCKETS',
    'ReconciliationError',
    'ReconciliationValidationError',
    'DuplicateDocumentError',
    'DuplicateChangeError',
    'DocumentNotFoundError',
    'AgingBucketError',
]
