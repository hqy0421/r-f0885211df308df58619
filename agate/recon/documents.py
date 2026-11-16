"""
Document records and correction changes for invoice/receipt reconciliation.

The engine works on plain immutable value objects (:class:`.DocumentRecord`)
that are extracted from native agate :class:`.Table` inputs. A correction is
described with :class:`.DocumentChange` objects. Identity fields (account and
document number) can not be edited through a change: to move a document between
accounts, cancel the old one and add a new one in the same batch.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from agate.recon.exceptions import (AgingBucketError, DocumentNotFoundError, DuplicateChangeError,
                                    DuplicateDocumentError, ReconciliationValidationError)

#: Side identifier for sales invoices (the receivable/open debit side).
INVOICE = 'invoice'

#: Side identifier for receipts/payments (the credit side, including advances).
RECEIPT = 'receipt'

SIDES = (INVOICE, RECEIPT)

#: Operations supported by :class:`.DocumentChange`.
INSERT = 'insert'
UPDATE = 'update'
CANCEL = 'cancel'

OPERATIONS = (INSERT, UPDATE, CANCEL)

#: The default column mapping used when reading an input :class:`.Table`.
DEFAULT_COLUMNS = {
    'customer': 'customer',
    'currency': 'currency',
    'document_no': 'document_no',
    'document_date': 'document_date',
    'amount': 'amount',
}


@dataclass(frozen=True)
class DocumentRecord:
    """
    One invoice or receipt participating in reconciliation.

    :param side:
        :data:`INVOICE` or :data:`RECEIPT`.
    :param customer:
        Account identifier (the reconciliation is partitioned per customer).
    :param currency:
        Currency code (the reconciliation is partitioned per currency as well).
    :param document_no:
        Unique document number within the same side and account.
    :param document_date:
        Issue/receipt date. Documents dated after the cutoff date do not
        participate in matching or aging.
    :param amount:
        Positive :class:`decimal.Decimal` document amount.
    """
    side: str
    customer: str
    currency: str
    document_no: str
    document_date: date
    amount: Decimal

    @property
    def account(self):
        """
        The :code:`(customer, currency)` partition key.
        """
        return self.customer, self.currency

    @property
    def key(self):
        """
        The globally unique document key :code:`(side, customer, currency, document_no)`.
        """
        return self.side, self.customer, self.currency, self.document_no


@dataclass(frozen=True)
class DocumentChange:
    """
    A correction to a previously loaded document.

    For :data:`INSERT`, every field must be supplied. For :data:`UPDATE`,
    :code:`side`, :code:`customer`, :code:`currency` and :code:`document_no`
    identify the target document and only :code:`new_date`/`new_amount` are
    changed (identity fields can not be edited). For :data:`CANCEL` only the
    identity fields are needed.

    :param operation:
        One of :data:`INSERT`, :data:`UPDATE`, :data:`CANCEL`.
    :param side:
        :data:`INVOICE` or :data:`RECEIPT`.
    :param customer:
        The document's customer.
    :param currency:
        The document's currency.
    :param document_no:
        The document number.
    :param new_date:
        Date required for inserts; optional new date for updates.
    :param new_amount:
        Amount required for inserts; optional new amount for updates.
    """
    operation: str
    side: str
    customer: str
    currency: str
    document_no: str
    new_date: date = None
    new_amount: Decimal = None

    @property
    def key(self):
        return self.side, self.customer, self.currency, self.document_no

    @property
    def account(self):
        return self.customer, self.currency

    def validate(self):
        """
        Validate this change in isolation. Cross-document checks happen in the
        engine so that a whole batch is validated before anything is applied.
        """
        if self.operation not in OPERATIONS:
            raise ReconciliationValidationError(
                'Unknown operation "%s"; expected one of %s.' % (self.operation, ', '.join(OPERATIONS)))

        if self.side not in SIDES:
            raise ReconciliationValidationError(
                'Unknown side "%s"; expected "%s" or "%s".' % (self.side, INVOICE, RECEIPT))

        if not isinstance(self.customer, str) or not self.customer:
            raise ReconciliationValidationError('customer must be a non-empty string.')

        if not isinstance(self.currency, str) or not self.currency:
            raise ReconciliationValidationError('currency must be a non-empty string.')

        if not isinstance(self.document_no, str) or not self.document_no:
            raise ReconciliationValidationError('document_no must be a non-empty string.')

        if self.operation == INSERT:
            if not isinstance(self.new_date, date):
                raise ReconciliationValidationError('An insert requires a document date.')

            _validate_amount(self.new_amount)
        elif self.operation == UPDATE:
            if self.new_date is None and self.new_amount is None:
                raise ReconciliationValidationError(
                    'An update for %s must provide a new date and/or amount.' % (self.key,))

            if self.new_date is not None and not isinstance(self.new_date, date):
                raise ReconciliationValidationError('new_date must be a datetime.date.')

            if self.new_amount is not None:
                _validate_amount(self.new_amount)


def _validate_amount(amount):
    if not isinstance(amount, Decimal):
        raise ReconciliationValidationError('amount must be a decimal.Decimal, got %r.' % type(amount))

    if not amount.is_nan() and amount <= 0:
        raise ReconciliationValidationError('amount must be positive, got %s.' % amount)


def read_documents(table, side, columns=None):
    """
    Extract :class:`.DocumentRecord` objects from a native agate
    :class:`.Table`.

    Amounts are read as whatever the table holds; a :class:`.Number` column
    stores :class:`decimal.Decimal` values, which is what the engine requires.

    :param table:
        An agate :class:`.Table`.
    :param side:
        :data:`INVOICE` or :data:`RECEIPT`.
    :param columns:
        Optional mapping overriding :data:`DEFAULT_COLUMNS`.
    :returns:
        A tuple of validated :class:`.DocumentRecord` records.
    """
    if side not in SIDES:
        raise ReconciliationValidationError('Unknown side "%s".' % side)

    mapping = dict(DEFAULT_COLUMNS)

    if columns:
        for key, value in columns.items():
            if key not in DEFAULT_COLUMNS:
                raise ReconciliationValidationError(
                    'Unknown column mapping key "%s"; valid keys are %s.'
                    % (key, ', '.join(sorted(DEFAULT_COLUMNS))))

            mapping[key] = value

    missing = [name for name in mapping.values() if name not in table.column_names]

    if missing:
        raise ReconciliationValidationError(
            'The %s table is missing required column(s): %s.' % (side, ', '.join(missing)))

    records = []
    seen = set()

    for row in table.rows:
        customer = row[mapping['customer']]
        currency = row[mapping['currency']]
        document_no = row[mapping['document_no']]
        document_date = row[mapping['document_date']]
        amount = row[mapping['amount']]

        if customer is None or currency is None or document_no is None:
            raise ReconciliationValidationError(
                'customer, currency and document_no must all be non-null (side=%s).' % side)

        if not isinstance(document_date, date):
            raise ReconciliationValidationError(
                'Document %s/%s/%s has a non-date document_date: %r.'
                % (customer, currency, document_no, document_date))

        _validate_amount(amount)

        record = DocumentRecord(
            side=side,
            customer=str(customer),
            currency=str(currency),
            document_no=str(document_no),
            document_date=document_date,
            amount=amount,
        )

        if record.key in seen:
            raise DuplicateDocumentError(
                'Duplicate %s document number "%s" for account (%s, %s).'
                % (side, document_no, customer, currency))

        seen.add(record.key)
        records.append(record)

    return tuple(records)


def validate_batch(changes):
    """
    Validate a batch of :class:`.DocumentChange` objects and return them as a
    tuple. Every change is validated individually and the batch is checked for
    duplicate targets, so the caller can reject the whole batch atomically.
    """
    if not changes:
        raise ReconciliationValidationError('At least one change is required.')

    normalized = tuple(changes)
    seen = set()

    for change in normalized:
        if not isinstance(change, DocumentChange):
            raise ReconciliationValidationError(
                'Each change must be a DocumentChange instance, got %r.' % type(change))

        change.validate()

        if change.key in seen:
            raise DuplicateChangeError(
                'The batch contains two changes for the same document %s.' % (change.key,))

        seen.add(change.key)

    return normalized


#: Default aging buckets as :code:`(label, minimum_age, maximum_age)` tuples.
#: The maximum age is inclusive; :code:`None` means open-ended.
DEFAULT_AGING_BUCKETS = (
    ('0-30', 0, 30),
    ('31-60', 31, 60),
    ('61-90', 61, 90),
    ('91-180', 91, 180),
    ('180+', 181, None),
)


def validate_buckets(buckets):
    """
    Validate an aging-bucket configuration: contiguous, non-overlapping,
    starting at zero and ending with an open-ended bucket.
    """
    if not buckets:
        raise AgingBucketError('At least one aging bucket is required.')

    normalized = []
    expected_min = 0

    for index, bucket in enumerate(buckets):
        if len(bucket) != 3:
            raise AgingBucketError(
                'Each bucket must be a (label, min_age, max_age) triple; got %r.' % (bucket,))

        label, min_age, max_age = bucket

        if not isinstance(label, str) or not label:
            raise AgingBucketError('Bucket labels must be non-empty strings.')

        if not isinstance(min_age, int) or min_age < 0:
            raise AgingBucketError('Bucket minimum ages must be non-negative integers.')

        if min_age != expected_min:
            raise AgingBucketError(
                'Buckets must be contiguous and start at zero; bucket %d starts at %d, expected %d.'
                % (index, min_age, expected_min))

        if max_age is not None:
            if not isinstance(max_age, int) or max_age < min_age:
                raise AgingBucketError('Bucket %r has an invalid maximum age.' % (bucket,))

            expected_min = max_age + 1
        else:
            if index != len(buckets) - 1:
                raise AgingBucketError('Only the final bucket may be open-ended.')

        normalized.append((label, min_age, max_age))

    if normalized[-1][2] is not None:
        raise AgingBucketError('The final aging bucket must be open-ended (max_age=None).')

    return tuple(normalized)


def ensure_exists(documents, change):
    """
    Assert that an update/cancel target exists in the given document mapping.
    """
    if change.key not in documents:
        raise DocumentNotFoundError(
            'No %s document "%s" exists for account (%s, %s).'
            % (change.side, change.document_no, change.customer, change.currency))
