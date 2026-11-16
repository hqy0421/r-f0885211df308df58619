"""
The reconciliation engine: immutable state, atomic corrections and
account-scoped incremental recomputation.

The engine holds the current document set and the result of the latest run.
Corrections are described with :class:`.DocumentChange` objects. A batch is
validated in full first (unknown targets, duplicate keys, invalid amounts ...);
only when every change is legal are the changes applied and the *affected
accounts only* re-matched. Every other account keeps its previous
:class:`.AccountResult` untouched, and snapshots are rebuilt from those cached
results — the full document set is never re-matched just to apply one
correction. Because validation precedes mutation and snapshot construction
cannot fail on already-computed Decimal data, an invalid correction never
leaves a half-applied state behind.

Both input tables and old snapshots remain immutable for the lifetime of the
engine.
"""

from copy import deepcopy
from datetime import date

from agate.recon.documents import (CANCEL, DEFAULT_AGING_BUCKETS, INSERT, INVOICE, RECEIPT, UPDATE, DocumentChange,
                                   DocumentRecord, ensure_exists, read_documents, validate_batch, validate_buckets)
from agate.recon.exceptions import DuplicateDocumentError, ReconciliationValidationError
from agate.recon.matching import match_account, partition_documents
from agate.recon.snapshot import build_snapshot


class ReconciliationEngine:
    """
    Reconcile invoices against receipts per customer and currency.

    :param invoices:
        An agate :class:`agate.Table` of invoices, with the configured
        customer/currency/document_no/document_date/amount columns.
    :param receipts:
        An agate :class:`agate.Table` of receipts with the same column layout.
    :param cutoff:
        A :class:`datetime.date`. Matching and aging only consider documents
        dated on or before this date.
    :param invoice_columns:
        Optional column-name mapping override for the invoice table.
    :param receipt_columns:
        Optional column-name mapping override for the receipt table.
    :param aging_buckets:
        Optional custom :code:`(label, min_age, max_age)` bucket configuration;
        defaults to :data:`.DEFAULT_AGING_BUCKETS`.
    """

    def __init__(self, invoices, receipts, cutoff, invoice_columns=None,
                 receipt_columns=None, aging_buckets=None):
        if not isinstance(cutoff, date):
            raise ReconciliationValidationError('cutoff must be a datetime.date.')

        self._cutoff = cutoff
        self._buckets = validate_buckets(aging_buckets or DEFAULT_AGING_BUCKETS)

        invoice_records = read_documents(invoices, INVOICE, invoice_columns)
        receipt_records = read_documents(receipts, RECEIPT, receipt_columns)

        # The single source of truth: document key -> DocumentRecord.
        self._documents = {}

        for record in invoice_records + receipt_records:
            if record.key in self._documents:  # pragma: no cover - sides differ, keys stay unique
                raise DuplicateDocumentError('Duplicate document key %s.' % (record.key,))

            self._documents[record.key] = record

        self._generation = 0
        self._results = {}
        self._snapshot = None

        # Initial run over every account.
        self._recompute(self._all_accounts())
        self._generation = 1
        self._snapshot = self._build_snapshot()

    # ------------------------------------------------------------------ #
    # Read-only views
    # ------------------------------------------------------------------ #
    @property
    def cutoff(self):
        """The cutoff date used by this engine."""
        return self._cutoff

    @property
    def aging_buckets(self):
        """The validated aging-bucket configuration."""
        return self._buckets

    @property
    def generation(self):
        """The current snapshot generation (starts at 1)."""
        return self._generation

    @property
    def snapshot(self):
        """
        The current :class:`.ReconciliationSnapshot`. The object identity only
        changes when a correction batch is actually applied.
        """
        return self._snapshot

    def get_document(self, side, customer, currency, document_no):
        """
        Return the current :class:`.DocumentRecord` for a key, or :code:`None`.
        """
        return self._documents.get((side, customer, currency, document_no))

    # ------------------------------------------------------------------ #
    # Corrections
    # ------------------------------------------------------------------ #
    def apply_changes(self, changes):
        """
        Apply a batch of corrections atomically.

        Inserts, modifications and cancellations may be mixed, and changes to
        both source tables take effect together in their final state. The batch
        is fully validated before any mutation; on success a new snapshot
        generation is produced while the previous snapshot stays intact. Only
        the accounts touched by the batch are re-matched.

        :param changes:
            A sequence of :class:`.DocumentChange` objects.
        :returns:
            The new :class:`.ReconciliationSnapshot`.
        """
        normalized = validate_batch(changes)

        # Stage everything against copies first. If any check fails, neither
        # the engine state nor the current snapshot is touched.
        staged_documents = deepcopy(self._documents)
        affected = set()

        for change in normalized:
            affected.add(change.account)
            self._stage_change(staged_documents, change)

        # All checks passed: commit the staged document set.
        self._documents = staged_documents
        self._recompute(affected)
        self._generation += 1
        self._snapshot = self._build_snapshot()

        return self._snapshot

    def insert_document(self, side, customer, currency, document_no, document_date, amount):
        """
        Convenience wrapper for a single :data:`INSERT` correction.
        """
        change = DocumentChange(
            INSERT, side, customer, currency, document_no,
            new_date=document_date, new_amount=amount,
        )

        return self.apply_changes([change])

    def update_document(self, side, customer, currency, document_no, new_date=None, new_amount=None):
        """
        Convenience wrapper for a single :data:`UPDATE` correction.
        """
        change = DocumentChange(
            UPDATE, side, customer, currency, document_no,
            new_date=new_date, new_amount=new_amount,
        )

        return self.apply_changes([change])

    def cancel_document(self, side, customer, currency, document_no):
        """
        Convenience wrapper for a single :data:`CANCEL` correction.
        """
        change = DocumentChange(CANCEL, side, customer, currency, document_no)

        return self.apply_changes([change])

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #
    def _stage_change(self, staged, change):
        """
        Apply one change to the staged document mapping, raising on any
        conflict. Identity fields can never be edited in place.
        """
        if change.operation == INSERT:
            if change.key in staged:
                raise DuplicateDocumentError(
                    'Cannot insert %s: a document with that key already exists.' % (change.key,))

            staged[change.key] = DocumentRecord(
                side=change.side,
                customer=change.customer,
                currency=change.currency,
                document_no=change.document_no,
                document_date=change.new_date,
                amount=change.new_amount,
            )
            return

        ensure_exists(staged, change)

        if change.operation == CANCEL:
            del staged[change.key]
            return

        # UPDATE: only date and/or amount may change.
        existing = staged[change.key]
        staged[change.key] = DocumentRecord(
            side=existing.side,
            customer=existing.customer,
            currency=existing.currency,
            document_no=existing.document_no,
            document_date=change.new_date if change.new_date is not None else existing.document_date,
            amount=change.new_amount if change.new_amount is not None else existing.amount,
        )

    def _all_accounts(self):
        return set(account for account, _ in partition_documents(self._documents.values()).items())

    def _recompute(self, accounts):
        """
        Re-run FIFO for the given accounts only, replacing their cached
        results. Results for every other account are preserved.
        """
        partitioned = partition_documents(self._documents.values())

        for account in accounts:
            records = partitioned.get(account)

            if records is None:
                # The account's very last document was cancelled: drop stale data.
                self._results.pop(account, None)
            else:
                # Recompute the whole account. A one-sided account yields an
                # empty allocation list with its documents fully open, so a
                # surviving receipt still appears in balances and aging.
                self._results[account] = match_account(
                    account, records, self._cutoff, self._buckets)

    def _build_snapshot(self):
        future_documents = [
            document for document in self._documents.values()
            if document.document_date > self._cutoff
        ]

        return build_snapshot(
            cutoff=self._cutoff,
            account_results=self._results,
            future_documents=future_documents,
            buckets=self._buckets,
            generation=self._generation,
        )
