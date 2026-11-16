"""
Tests for the FIFO matching routine itself.
"""

import unittest
from datetime import date
from decimal import Decimal

from agate.recon.documents import DEFAULT_AGING_BUCKETS, INVOICE, RECEIPT, DocumentRecord
from agate.recon.matching import age_in_days, bucket_for_age, fifo_order, match_account


def doc(side, no, doc_date, amount, customer='C1', currency='USD'):
    return DocumentRecord(side, customer, currency, no, doc_date, Decimal(amount))


class TestFifoOrder(unittest.TestCase):
    def test_date_then_document_number(self):
        records = [
            doc(INVOICE, 'B', date(2026, 1, 2), '10'),
            doc(INVOICE, 'A', date(2026, 1, 1), '10'),
            doc(INVOICE, 'C', date(2026, 1, 1), '10'),
        ]

        ordered = [r.document_no for r in fifo_order(records)]

        self.assertEqual(ordered, ['A', 'C', 'B'])


class TestMatchAccount(unittest.TestCase):
    def test_exact_match_clears_both_sides(self):
        documents = [
            doc(INVOICE, 'I1', date(2026, 1, 1), '100'),
            doc(RECEIPT, 'R1', date(2026, 1, 5), '100'),
        ]

        result = match_account(('C1', 'USD'), documents, date(2026, 2, 1), DEFAULT_AGING_BUCKETS)

        self.assertEqual(len(result.allocations), 1)
        self.assertEqual(result.allocations[0].allocated_amount, Decimal('100'))
        self.assertEqual(result.open_by_key[documents[0].key], Decimal('0'))
        self.assertEqual(result.open_by_key[documents[1].key], Decimal('0'))

    def test_fifo_consumes_receipts_in_date_order(self):
        documents = [
            doc(INVOICE, 'I1', date(2026, 1, 20), '150'),
            doc(RECEIPT, 'R1', date(2026, 1, 1), '100'),
            doc(RECEIPT, 'R2', date(2026, 1, 10), '100'),
        ]

        result = match_account(('C1', 'USD'), documents, date(2026, 2, 1), DEFAULT_AGING_BUCKETS)

        self.assertEqual(
            [(a.receipt_no, a.allocated_amount) for a in result.allocations],
            [('R1', Decimal('100')), ('R2', Decimal('50'))],
        )
        # R2 keeps an open advance-style balance.
        self.assertEqual(result.open_by_key[documents[2].key], Decimal('50'))

    def test_partial_invoice_clears_receipt_and_leaves_invoice_open(self):
        documents = [
            doc(INVOICE, 'I1', date(2026, 1, 1), '100'),
            doc(INVOICE, 'I2', date(2026, 1, 20), '150'),
            doc(RECEIPT, 'R1', date(2025, 12, 20), '120'),
        ]

        result = match_account(('C1', 'USD'), documents, date(2026, 2, 1), DEFAULT_AGING_BUCKETS)

        self.assertEqual(
            [(a.invoice_no, a.receipt_no, a.allocated_amount) for a in result.allocations],
            [('I1', 'R1', Decimal('100')), ('I2', 'R1', Decimal('20'))],
        )
        self.assertEqual(result.open_by_key[documents[1].key], Decimal('130'))
        self.assertEqual(result.applied_by_key[documents[2].key], Decimal('120'))

    def test_loop_continues_after_both_documents_clear_in_one_step(self):
        # Regression: when both documents clear in a single step the loop must
        # keep processing remaining queued documents instead of terminating.
        # Receipts exceed the single invoice, so the last receipt keeps an
        # open advance balance.
        documents = [
            doc(INVOICE, 'I1', date(2026, 1, 1), '100'),
            doc(RECEIPT, 'R1', date(2025, 12, 1), '100'),
            doc(RECEIPT, 'R2', date(2025, 12, 15), '40'),
        ]

        result = match_account(('C1', 'USD'), documents, date(2026, 2, 1), DEFAULT_AGING_BUCKETS)

        self.assertEqual(result.open_by_key[documents[1].key], Decimal('0'))
        self.assertEqual(result.open_by_key[documents[2].key], Decimal('40'))
        self.assertIn(documents[2], result.documents)

    def test_cutoff_excludes_future_documents(self):
        documents = [
            doc(INVOICE, 'I1', date(2026, 1, 1), '100'),
            doc(INVOICE, 'I9', date(2026, 6, 1), '999'),
            doc(RECEIPT, 'R1', date(2026, 1, 5), '100'),
            doc(RECEIPT, 'R9', date(2026, 3, 1), '500'),
        ]

        result = match_account(('C1', 'USD'), documents, date(2026, 2, 1), DEFAULT_AGING_BUCKETS)

        participating = {d.document_no for d in result.documents}
        self.assertEqual(participating, {'I1', 'R1'})
        self.assertNotIn(documents[1].key, result.open_by_key)

    def test_decimal_arithmetric_stays_exact(self):
        documents = [
            doc(INVOICE, 'I1', date(2026, 1, 1), '0.1'),
            doc(RECEIPT, 'R1', date(2026, 1, 2), '0.2'),
        ]

        result = match_account(('C1', 'USD'), documents, date(2026, 2, 1), DEFAULT_AGING_BUCKETS)

        self.assertEqual(result.allocations[0].allocated_amount, Decimal('0.1'))
        self.assertEqual(result.open_by_key[documents[1].key], Decimal('0.1'))
        self.assertNotEqual(Decimal('0.1'), 0.10000000000000000555)
        for value in result.open_by_key.values():
            self.assertIsInstance(value, Decimal)

    def test_applied_plus_open_equals_original(self):
        documents = [
            doc(INVOICE, 'I1', date(2026, 1, 1), '100.005'),
            doc(INVOICE, 'I2', date(2026, 1, 20), '150.005'),
            doc(RECEIPT, 'R1', date(2025, 12, 20), '120.005'),
            doc(RECEIPT, 'R2', date(2026, 1, 15), '100'),
        ]

        result = match_account(('C1', 'USD'), documents, date(2026, 2, 1), DEFAULT_AGING_BUCKETS)

        for document in documents:
            self.assertEqual(
                result.applied_by_key[document.key] + result.open_by_key[document.key],
                document.amount,
            )


class TestAgingHelpers(unittest.TestCase):
    def test_age_in_days(self):
        self.assertEqual(age_in_days(date(2026, 1, 1), date(2026, 2, 1)), 31)
        self.assertEqual(age_in_days(date(2026, 2, 1), date(2026, 2, 1)), 0)

    def test_bucket_boundaries_are_inclusive(self):
        buckets = DEFAULT_AGING_BUCKETS

        self.assertEqual(bucket_for_age(0, buckets), '0-30')
        self.assertEqual(bucket_for_age(30, buckets), '0-30')
        self.assertEqual(bucket_for_age(31, buckets), '31-60')
        self.assertEqual(bucket_for_age(60, buckets), '31-60')
        self.assertEqual(bucket_for_age(90, buckets), '61-90')
        self.assertEqual(bucket_for_age(180, buckets), '91-180')
        self.assertEqual(bucket_for_age(181, buckets), '180+')
        self.assertEqual(bucket_for_age(9999, buckets), '180+')


if __name__ == '__main__':
    unittest.main()
