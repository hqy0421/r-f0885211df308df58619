"""
Reconciliation snapshots and the native agate tables they expose.

A :class:`.ReconciliationSnapshot` is an immutable, point-in-time result. Every
table it holds is a genuine :class:`agate.Table` (never a plain join of the
input tables), so all of agate's CSV/JSON/printing/aggregation machinery works
on them directly. Amount columns are :class:`agate.Number` columns backed by
:class:`decimal.Decimal`, keeping every figure exact.

The aging tables only ever contain *open* amounts: fully cleared documents do
not appear in the aging detail, and bucket summaries skip zero totals. The open
amounts used here are the post-FIFO balances produced by
:mod:`agate.recon.matching`, not anything derived from a key-only join.
"""

from dataclasses import dataclass
from decimal import Decimal

from agate import Table
from agate.data_types import Date, Number, Text
from agate.recon.matching import age_in_days, bucket_for_age

ZERO = Decimal('0')

#: Shared column type tuples, reused for every snapshot.
_ALLOCATION_TYPES = (Text(), Text(), Text(), Text(), Date(), Date(), Number())
_ALLOCATION_NAMES = (
    'customer', 'currency', 'invoice_no', 'receipt_no',
    'invoice_date', 'receipt_date', 'allocated_amount',
)

_BALANCE_TYPES = (Text(), Text(), Text(), Text(), Date(), Number(), Number(), Number(), Text())
_BALANCE_NAMES = (
    'customer', 'currency', 'side', 'document_no', 'document_date',
    'original_amount', 'applied_amount', 'open_amount', 'status',
)

_AGING_TYPES = (Text(), Text(), Text(), Text(), Date(), Number(), Number(), Number(), Number(), Text())
_AGING_NAMES = (
    'customer', 'currency', 'side', 'document_no', 'document_date',
    'original_amount', 'open_amount', 'applied_amount', 'age_days', 'aging_bucket',
)

_SUMMARY_TYPES = (Text(), Text(), Text(), Text(), Number())
_SUMMARY_NAMES = ('customer', 'currency', 'side', 'aging_bucket', 'open_amount')

_FUTURE_TYPES = (Text(), Text(), Text(), Text(), Date(), Number())
_FUTURE_NAMES = ('customer', 'currency', 'side', 'document_no', 'document_date', 'amount')


def _new_table(rows, names, types):
    # Rows contain already-typed Python values (Decimal/date/str); the explicit
    # types make the output schema stable even when a table is empty.
    return Table(rows, names, types)


def build_snapshot(cutoff, account_results, future_documents, buckets, generation):
    """
    Build an immutable :class:`.ReconciliationSnapshot` from per-account
    matching results. Only the affected accounts passed in by the engine are
    involved — this function never sees or re-scans the full document set.

    :param cutoff:
        The cutoff :class:`datetime.date`.
    :param account_results:
        A mapping of account tuple to :class:`.AccountResult`.
    :param future_documents:
        Documents dated after the cutoff, listed for audit but never matched.
    :param buckets:
        The validated aging-bucket configuration.
    :param generation:
        Monotonic snapshot number; the initial run is generation 1 and every
        applied correction increments it.
    """
    allocation_rows = []
    balance_rows = []
    aging_rows = []
    summary_totals = {}
    summary_order = []

    for account in sorted(account_results):
        result = account_results[account]
        customer, currency = account

        for allocation in result.allocations:
            allocation_rows.append((
                customer,
                currency,
                allocation.invoice_no,
                allocation.receipt_no,
                allocation.invoice_date,
                allocation.receipt_date,
                allocation.allocated_amount,
            ))

        for document in sorted(result.documents, key=lambda d: (d.side, d.document_date, d.document_no)):
            applied = result.applied_by_key[document.key]
            open_amount = result.open_by_key[document.key]
            status = 'cleared' if open_amount == ZERO else 'open'

            balance_rows.append((
                customer,
                currency,
                document.side,
                document.document_no,
                document.document_date,
                document.amount,
                applied,
                open_amount,
                status,
            ))

            # Aging covers open amounts only, on both sides. An unapplied
            # receipt therefore ages as an advance (预收) on the receipt side.
            if open_amount > ZERO:
                age = age_in_days(document.document_date, cutoff)
                bucket = bucket_for_age(age, buckets)

                aging_rows.append((
                    customer,
                    currency,
                    document.side,
                    document.document_no,
                    document.document_date,
                    document.amount,
                    open_amount,
                    applied,
                    Decimal(age),
                    bucket,
                ))

                summary_key = (customer, currency, document.side, bucket)

                if summary_key not in summary_totals:
                    summary_order.append(summary_key)

                summary_totals[summary_key] = summary_totals.get(summary_key, ZERO) + open_amount

    summary_rows = []

    for key in summary_order:
        total = summary_totals[key]

        if total > ZERO:
            customer, currency, side, bucket = key
            summary_rows.append((customer, currency, side, bucket, total))

    future_rows = [
        (
            document.customer,
            document.currency,
            document.side,
            document.document_no,
            document.document_date,
            document.amount,
        )
        for document in sorted(
            future_documents,
            key=lambda d: (d.customer, d.currency, d.side, d.document_date, d.document_no),
        )
    ]

    return ReconciliationSnapshot(
        cutoff=cutoff,
        generation=generation,
        buckets=tuple(label for label, _, _ in buckets),
        allocations=_new_table(allocation_rows, _ALLOCATION_NAMES, _ALLOCATION_TYPES),
        balances=_new_table(balance_rows, _BALANCE_NAMES, _BALANCE_TYPES),
        aging=_new_table(aging_rows, _AGING_NAMES, _AGING_TYPES),
        aging_summary=_new_table(summary_rows, _SUMMARY_NAMES, _SUMMARY_TYPES),
        future_documents=_new_table(future_rows, _FUTURE_NAMES, _FUTURE_TYPES),
    )


@dataclass(frozen=True)
class ReconciliationSnapshot:
    """
    An immutable point-in-time reconciliation result.

    Every table is a native :class:`agate.Table`; old snapshots are never
    mutated or replaced. :meth:`print_table`-style output and CSV/JSON export
    are available on each table directly.

    :ivar cutoff:
        The cutoff date used for matching and aging.
    :ivar generation:
        1 for the initial run, incremented by one for each applied correction.
    :ivar buckets:
        The labels of the aging buckets in configuration order.
    :ivar allocations:
        FIFO allocation (分摊明细) table.
    :ivar balances:
        Per-document balances for both sides (两边单据余额).
    :ivar aging:
        Per-document aging over open amounts only (账龄明细).
    :ivar aging_summary:
        Open amounts bucketed by account, side and bucket (账龄汇总).
    :ivar future_documents:
        Documents dated after the cutoff that did not participate.
    """
    cutoff: object
    generation: int
    buckets: tuple
    allocations: Table
    balances: Table
    aging: Table
    aging_summary: Table
    future_documents: Table

    def __str__(self):
        lines = [
            'ReconciliationSnapshot(generation=%d, cutoff=%s)' % (self.generation, self.cutoff),
            '  allocations:     %d rows' % len(self.allocations.rows),
            '  balances:        %d rows' % len(self.balances.rows),
            '  aging:           %d rows (open amounts only)' % len(self.aging.rows),
            '  aging_summary:   %d rows' % len(self.aging_summary.rows),
            '  future_documents: %d rows (not participating)' % len(self.future_documents.rows),
        ]

        return '\n'.join(lines)
