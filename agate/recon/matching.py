"""
FIFO matching (核销) engine.

Matching is performed independently per account — the (customer, currency)
partition — because an invoice and a receipt can only clear each other when
they belong to the same customer and currency. Within an account, documents are
processed in FIFO order: document date first, document number as a deterministic
tie-breaker. Two sorted pointers walk the invoice and receipt queues, applying
the smaller remaining amount at each step. This naturally leaves an advance
receipt (a receipt that arrives before any invoice, or exceeds the invoices
dated so far) as an open, aged receipt balance.

Only documents dated on or before the cutoff date participate. The same routine
is used for the initial run and for recomputing a single affected account after
a correction, which is why a correction never re-matches unrelated accounts and
a snapshot is never rebuilt from the full document set.
"""

from dataclasses import dataclass
from decimal import Decimal

from agate.recon.documents import INVOICE, RECEIPT, validate_buckets

ZERO = Decimal('0')


@dataclass(frozen=True)
class Allocation:
    """
    One FIFO application (分摊) of a receipt amount against an invoice.

    The row is identified by both document numbers; :code:`allocated_amount` is
    always positive and is a slice of both documents' original amounts.
    """
    customer: str
    currency: str
    invoice_no: str
    receipt_no: str
    invoice_date: object
    receipt_date: object
    allocated_amount: Decimal


@dataclass(frozen=True)
class AccountResult:
    """
    The full reconciliation result for one (customer, currency) account.

    :param account:
        The :code:`(customer, currency)` tuple.
    :param documents:
        All participating documents (dated on or before the cutoff), in FIFO
        order per side.
    :param allocations:
        The FIFO allocations, in the order they were produced.
    :param open_by_key:
        Remaining open amount per document key, derived from the allocations.
    :param applied_by_key:
        Total amount applied per document key, derived from the allocations.
    """
    account: tuple
    documents: tuple
    allocations: tuple
    open_by_key: dict
    applied_by_key: dict


def fifo_order(documents):
    """
    Sort documents in FIFO order: date first, document number as the
    deterministic tie-breaker.
    """
    return sorted(documents, key=lambda d: (d.document_date, d.document_no))


def match_account(account, documents, cutoff, buckets):
    """
    Reconcile one account with the FIFO algorithm.

    :param account:
        The :code:`(customer, currency)` tuple.
    :param documents:
        Every :class:`.DocumentRecord` belonging to the account (both sides).
    :param cutoff:
        A :class:`datetime.date`; documents dated after it are excluded.
    :param buckets:
        A validated aging-bucket configuration.
    :returns:
        An :class:`.AccountResult`.
    """
    # A validated bucket configuration is part of the engine contract; keeping
    # the call here makes match_account safe to use standalone as well.
    buckets = validate_buckets(buckets)

    participating = [d for d in documents if d.document_date <= cutoff]

    invoices = fifo_order([d for d in participating if d.side == INVOICE])
    receipts = fifo_order([d for d in participating if d.side == RECEIPT])

    # Remaining open amount per document key. Plain Decimal subtraction keeps
    # every figure exact — no float ever enters the calculation.
    remaining = {d.key: d.amount for d in participating}
    applied = {d.key: ZERO for d in participating}

    allocations = []
    invoice_index = 0
    receipt_index = 0

    # Each iteration skips any fully cleared document first, then applies the
    # smaller open amount. Advancing both pointers in the same iteration must
    # not terminate the loop while a queued document (such as a newly inserted
    # advance receipt) still has an open balance.
    while True:
        while invoice_index < len(invoices) and remaining[invoices[invoice_index].key] == ZERO:
            invoice_index += 1

        while receipt_index < len(receipts) and remaining[receipts[receipt_index].key] == ZERO:
            receipt_index += 1

        if invoice_index >= len(invoices) or receipt_index >= len(receipts):
            break

        invoice = invoices[invoice_index]
        receipt = receipts[receipt_index]

        invoice_open = remaining[invoice.key]
        receipt_open = remaining[receipt.key]

        allocated = min(invoice_open, receipt_open)

        allocations.append(Allocation(
            customer=account[0],
            currency=account[1],
            invoice_no=invoice.document_no,
            receipt_no=receipt.document_no,
            invoice_date=invoice.document_date,
            receipt_date=receipt.document_date,
            allocated_amount=allocated,
        ))

        remaining[invoice.key] = invoice_open - allocated
        remaining[receipt.key] = receipt_open - allocated
        applied[invoice.key] += allocated
        applied[receipt.key] += allocated

    return AccountResult(
        account=account,
        # Include every participating document, including receipts or invoices
        # left fully unapplied once the opposite queue is exhausted (e.g. an
        # advance receipt); their open balances must reach the aging tables.
        documents=tuple(participating),
        allocations=tuple(allocations),
        open_by_key=remaining,
        applied_by_key=applied,
    )


def partition_documents(records):
    """
    Group document records by their (customer, currency) account.
    """
    accounts = {}

    for record in records:
        accounts.setdefault(record.account, []).append(record)

    return accounts


def age_in_days(document_date, cutoff):
    """
    The age of a document at the cutoff, in whole days.
    """
    return (cutoff - document_date).days


def bucket_for_age(age, buckets):
    """
    Return the bucket label for an age. All documents are non-future relative
    to the cutoff, so some bucket always matches.
    """
    for label, min_age, max_age in buckets:
        if age >= min_age and (max_age is None or age <= max_age):
            return label

    raise RuntimeError('Age %d did not match any aging bucket.' % age)
