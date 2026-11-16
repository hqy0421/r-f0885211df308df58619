"""
Tests for input-table reading, change validation and bucket configuration.
"""

import unittest
from datetime import date
from decimal import Decimal

import agate
from agate.recon.documents import (CANCEL, INSERT, INVOICE, RECEIPT, UPDATE, DocumentChange, read_documents,
                                   validate_batch, validate_buckets)
from agate.recon.exceptions import (AgingBucketError, DuplicateChangeError, DuplicateDocumentError,
                                    ReconciliationValidationError)

NAMES = ['customer', 'currency', 'document_no', 'document_date', 'amount']
TYPES = [agate.Text(), agate.Text(), agate.Text(), agate.Date(), agate.Number()]


class TestReadDocuments(unittest.TestCase):
    def setUp(self):
        self.table = agate.Table([
            ('C1', 'USD', 'I1', date(2026, 1, 1), Decimal('100')),
            ('C1', 'USD', 'I2', date(2026, 1, 2), Decimal('200')),
        ], NAMES, TYPES)

    def test_reads_decimal_and_dates_unchanged(self):
        records = read_documents(self.table, INVOICE)

        self.assertEqual(len(records), 2)
        self.assertIsInstance(records[0].amount, Decimal)
        self.assertEqual(records[0].amount, Decimal('100'))
        self.assertEqual(records[0].key, (INVOICE, 'C1', 'USD', 'I1'))

    def test_duplicate_document_number_rejected(self):
        table = agate.Table([
            ('C1', 'USD', 'I1', date(2026, 1, 1), Decimal('100')),
            ('C1', 'USD', 'I1', date(2026, 1, 2), Decimal('200')),
        ], NAMES, TYPES)

        with self.assertRaises(DuplicateDocumentError):
            read_documents(table, INVOICE)

    def test_same_number_allowed_for_other_account_or_side(self):
        records = read_documents(self.table, INVOICE)
        other_customer = agate.Table([
            ('C2', 'USD', 'I1', date(2026, 1, 1), Decimal('100')),
        ], NAMES, TYPES)
        other_side = read_documents(other_customer, RECEIPT)

        self.assertEqual(len(records), 2)
        self.assertEqual(other_side[0].side, RECEIPT)

    def test_missing_column_rejected(self):
        table = self.table.select(['customer', 'currency', 'document_no', 'amount'])

        with self.assertRaises(ReconciliationValidationError):
            read_documents(table, INVOICE)

    def test_custom_column_mapping(self):
        renamed = agate.Table([
            ('C1', 'USD', 'X1', date(2026, 1, 1), Decimal('100')),
        ], ['client', 'ccy', 'doc', 'doc_date', 'amt'],
            [agate.Text(), agate.Text(), agate.Text(), agate.Date(), agate.Number()])

        records = read_documents(renamed, INVOICE, columns={
            'customer': 'client',
            'currency': 'ccy',
            'document_no': 'doc',
            'document_date': 'doc_date',
            'amount': 'amt',
        })

        self.assertEqual(records[0].customer, 'C1')
        self.assertEqual(records[0].amount, Decimal('100'))

    def test_zero_or_negative_amount_rejected(self):
        for bad in (Decimal('0'), Decimal('-5')):
            table = agate.Table([
                ('C1', 'USD', 'I1', date(2026, 1, 1), bad),
            ], NAMES, TYPES)

            with self.assertRaises(ReconciliationValidationError):
                read_documents(table, INVOICE)


class TestDocumentChange(unittest.TestCase):
    def test_insert_requires_date_and_amount(self):
        change = DocumentChange(INSERT, INVOICE, 'C1', 'USD', 'I9')

        with self.assertRaises(ReconciliationValidationError):
            change.validate()

    def test_insert_valid(self):
        change = DocumentChange(
            INSERT, INVOICE, 'C1', 'USD', 'I9',
            new_date=date(2026, 1, 1), new_amount=Decimal('10'))

        change.validate()  # must not raise

    def test_update_requires_something_to_change(self):
        change = DocumentChange(UPDATE, INVOICE, 'C1', 'USD', 'I1')

        with self.assertRaises(ReconciliationValidationError):
            change.validate()

    def test_cancel_needs_only_identity(self):
        DocumentChange(CANCEL, INVOICE, 'C1', 'USD', 'I1').validate()

    def test_unknown_side_or_operation_rejected(self):
        with self.assertRaises(ReconciliationValidationError):
            DocumentChange(INSERT, 'ledger', 'C1', 'USD', 'I1',
                           new_date=date(2026, 1, 1), new_amount=Decimal('1')).validate()

        with self.assertRaises(ReconciliationValidationError):
            DocumentChange('freeze', INVOICE, 'C1', 'USD', 'I1').validate()

    def test_non_decimal_amount_rejected(self):
        with self.assertRaises(ReconciliationValidationError):
            DocumentChange(INSERT, INVOICE, 'C1', 'USD', 'I9',
                           new_date=date(2026, 1, 1), new_amount=10).validate()


class TestValidateBatch(unittest.TestCase):
    def test_duplicate_target_in_batch_rejected(self):
        changes = [
            DocumentChange(UPDATE, INVOICE, 'C1', 'USD', 'I1', new_amount=Decimal('1')),
            DocumentChange(CANCEL, INVOICE, 'C1', 'USD', 'I1'),
        ]

        with self.assertRaises(DuplicateChangeError):
            validate_batch(changes)

    def test_empty_batch_rejected(self):
        with self.assertRaises(ReconciliationValidationError):
            validate_batch([])


class TestValidateBuckets(unittest.TestCase):
    def test_defaults_pass(self):
        validate_buckets((
            ('0-30', 0, 30),
            ('31+', 31, None),
        ))

    def test_gap_rejected(self):
        with self.assertRaises(AgingBucketError):
            validate_buckets((
                ('0-30', 0, 30),
                ('40+', 40, None),
            ))

    def test_must_start_at_zero(self):
        with self.assertRaises(AgingBucketError):
            validate_buckets((('1+', 1, None),))

    def test_open_ended_must_be_last(self):
        with self.assertRaises(AgingBucketError):
            validate_buckets((
                ('0-30', 0, None),
                ('31+', 31, None),
            ))

    def test_must_end_open_ended(self):
        with self.assertRaises(AgingBucketError):
            validate_buckets((('0-30', 0, 30),))


if __name__ == '__main__':
    unittest.main()
