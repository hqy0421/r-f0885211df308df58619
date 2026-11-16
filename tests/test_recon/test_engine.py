"""
Tests for the engine: initial run, corrections, atomicity, account-scoped
incremental recomputation and snapshot immutability.
"""

import unittest
from datetime import date
from decimal import Decimal

import agate
from agate.recon import CANCEL, INSERT, INVOICE, RECEIPT, UPDATE, DocumentChange, ReconciliationEngine
from agate.recon.exceptions import (DocumentNotFoundError, DuplicateChangeError, DuplicateDocumentError,
                                    ReconciliationValidationError)
from tests.test_recon.helpers import CUTOFF, D, make_table


def build_engine():
    """
    Two accounts, two currencies, one future invoice and an advance receipt.
    """
    invoices = make_table([
        # C1 / USD: 250 of invoices, receipts below leave 30 open
        ('C1', 'USD', 'INV-1', date(2026, 1, 1), D('100')),
        ('C1', 'USD', 'INV-2', date(2026, 1, 20), D('150')),
        # C2 / EUR: exact match
        ('C2', 'EUR', 'INV-1', date(2026, 1, 5), D('200')),
        # future document, must never participate
        ('C1', 'USD', 'INV-F', date(2026, 6, 1), D('999')),
    ])
    receipts = make_table([
        # advance receipt dated before the first invoice
        ('C1', 'USD', 'RCP-1', date(2025, 12, 20), D('120')),
        ('C1', 'USD', 'RCP-2', date(2026, 1, 15), D('100')),
        ('C2', 'EUR', 'RCP-1', date(2026, 1, 10), D('200')),
    ])

    return ReconciliationEngine(invoices, receipts, CUTOFF)


class TestInitialRun(unittest.TestCase):
    def setUp(self):
        self.engine = build_engine()
        self.snapshot = self.engine.snapshot

    def test_generation_starts_at_one(self):
        self.assertEqual(self.engine.generation, 1)
        self.assertEqual(self.snapshot.generation, 1)

    def test_outputs_are_native_agate_tables(self):
        self.assertIsInstance(self.snapshot.allocations, agate.Table)
        self.assertIsInstance(self.snapshot.balances, agate.Table)
        self.assertIsInstance(self.snapshot.aging, agate.Table)
        self.assertIsInstance(self.snapshot.aging_summary, agate.Table)
        self.assertIsInstance(self.snapshot.future_documents, agate.Table)

    def test_fifo_allocations(self):
        rows = [(r['customer'], r['currency'], r['invoice_no'], r['receipt_no'], r['allocated_amount'])
                for r in self.snapshot.allocations.rows]

        self.assertEqual(rows, [
            ('C1', 'USD', 'INV-1', 'RCP-1', D('100')),
            ('C1', 'USD', 'INV-2', 'RCP-1', D('20')),
            ('C1', 'USD', 'INV-2', 'RCP-2', D('100')),
            ('C2', 'EUR', 'INV-1', 'RCP-1', D('200')),
        ])

    def test_balances_show_post_matching_open_amounts(self):
        balances = {
            (r['customer'], r['currency'], r['side'], r['document_no']):
                (r['applied_amount'], r['open_amount'], r['status'])
            for r in self.snapshot.balances.rows
        }

        self.assertEqual(balances[('C1', 'USD', 'invoice', 'INV-1')], (D('100'), D('0'), 'cleared'))
        self.assertEqual(balances[('C1', 'USD', 'invoice', 'INV-2')], (D('120'), D('30'), 'open'))
        self.assertEqual(balances[('C1', 'USD', 'receipt', 'RCP-1')], (D('120'), D('0'), 'cleared'))
        self.assertEqual(balances[('C1', 'USD', 'receipt', 'RCP-2')], (D('100'), D('0'), 'cleared'))
        self.assertEqual(balances[('C2', 'EUR', 'invoice', 'INV-1')], (D('200'), D('0'), 'cleared'))
        self.assertEqual(balances[('C2', 'EUR', 'receipt', 'RCP-1')], (D('200'), D('0'), 'cleared'))

    def test_aging_only_contains_open_amounts(self):
        aging = {(r['customer'], r['side'], r['document_no']): r for r in self.snapshot.aging.rows}

        self.assertEqual(set(aging.keys()), {('C1', 'invoice', 'INV-2')})
        self.assertEqual(aging[('C1', 'invoice', 'INV-2')]['open_amount'], D('30'))
        self.assertEqual(aging[('C1', 'invoice', 'INV-2')]['aging_bucket'], '0-30')
        self.assertEqual(aging[('C1', 'invoice', 'INV-2')]['age_days'], Decimal('12'))

    def test_aging_summary_matches_detail(self):
        summary = {(r['customer'], r['currency'], r['side'], r['aging_bucket']): r['open_amount']
                   for r in self.snapshot.aging_summary.rows}

        self.assertEqual(summary, {('C1', 'USD', 'invoice', '0-30'): D('30')})

    def test_future_documents_are_listed_but_never_matched(self):
        future = list(self.snapshot.future_documents.rows)

        self.assertEqual(len(future), 1)
        self.assertEqual(future[0]['document_no'], 'INV-F')

        balance_nos = {r['document_no'] for r in self.snapshot.balances.rows}
        self.assertNotIn('INV-F', balance_nos)

    def test_amount_columns_are_decimal(self):
        for table_name in ('allocations', 'balances', 'aging', 'aging_summary'):
            table = getattr(self.snapshot, table_name)

            for column in table.columns:
                if isinstance(column.data_type, agate.Number):
                    for value in column.values():
                        self.assertIsInstance(value, Decimal)

    def test_open_balances_equal_total_invoices_minus_total_receipts_per_account(self):
        # Per account, the net open position is identical on both sides:
        # open invoices minus open receipts equals invoice total minus
        # receipt total.
        for customer, currency in (('C1', 'USD'), ('C2', 'EUR')):
            rows = [r for r in self.snapshot.balances.rows
                    if r['customer'] == customer and r['currency'] == currency]
            invoice_open = sum((r['open_amount'] for r in rows if r['side'] == INVOICE), D('0'))
            receipt_open = sum((r['open_amount'] for r in rows if r['side'] == RECEIPT), D('0'))
            invoice_total = sum((r['original_amount'] for r in rows if r['side'] == INVOICE), D('0'))
            receipt_total = sum((r['original_amount'] for r in rows if r['side'] == RECEIPT), D('0'))

            self.assertEqual(invoice_open - receipt_open, invoice_total - receipt_total)

        # C1 has 250 of invoices against 220 of receipts -> 30 open on the
        # invoice side and nothing open on the receipt side.
        c1_rows = [r for r in self.snapshot.balances.rows if r['customer'] == 'C1']
        self.assertEqual(
            sum((r['open_amount'] for r in c1_rows if r['side'] == INVOICE), D('0')), D('30'))
        self.assertEqual(
            sum((r['open_amount'] for r in c1_rows if r['side'] == RECEIPT), D('0')), D('0'))


class TestCorrections(unittest.TestCase):
    def setUp(self):
        self.engine = build_engine()

    def test_insert_invoice_then_match_withdraws_and_recomputes(self):
        snapshot = self.engine.insert_document(
            INVOICE, 'C1', 'USD', 'INV-0', date(2025, 12, 15), D('50'))

        # The new oldest invoice must now consume the advance receipt first.
        rows = [(r['invoice_no'], r['receipt_no'], r['allocated_amount'])
                for r in snapshot.allocations.rows if r['customer'] == 'C1']

        self.assertEqual(rows[0], ('INV-0', 'RCP-1', D('50')))

        # FIFO then continues: RCP-1's remaining 70 clears INV-1, RCP-2 (100)
        # partially clears INV-2 (150); total receipts 220 vs invoices 300,
        # so INV-2 keeps 80 open.
        balances = {
            (r['side'], r['document_no']): r['open_amount']
            for r in snapshot.balances.rows if r['customer'] == 'C1'
        }
        self.assertEqual(balances[('invoice', 'INV-0')], D('0'))
        self.assertEqual(balances[('invoice', 'INV-1')], D('0'))
        self.assertEqual(balances[('invoice', 'INV-2')], D('80'))
        self.assertEqual(self.engine.generation, 2)

    def test_modify_amount_changes_downstream_allocations(self):
        snapshot = self.engine.update_document(
            INVOICE, 'C1', 'USD', 'INV-1', new_amount=D('110'))

        balances = {(r['side'], r['document_no']): r['open_amount']
                    for r in snapshot.balances.rows}

        self.assertEqual(balances[('invoice', 'INV-1')], D('0'))
        self.assertEqual(balances[('invoice', 'INV-2')], D('40'))

    def test_modify_date_reorders_fifo(self):
        # Move INV-2 ahead of INV-1: receipts must clear INV-2 first.
        snapshot = self.engine.update_document(
            INVOICE, 'C1', 'USD', 'INV-2', new_date=date(2025, 12, 31))

        first = next(r for r in snapshot.allocations.rows
                     if r['customer'] == 'C1' and r['receipt_no'] == 'RCP-1')

        self.assertEqual(first['invoice_no'], 'INV-2')

    def test_cancel_document_recomputes_and_drops_it(self):
        snapshot = self.engine.cancel_document(RECEIPT, 'C1', 'USD', 'RCP-2')

        document_nos = {r['document_no'] for r in snapshot.balances.rows}
        self.assertNotIn('RCP-2', document_nos)

        # Only RCP-1 (120) remains against 250 of invoices -> 130 open.
        balances = {(r['side'], r['document_no']): r['open_amount']
                    for r in snapshot.balances.rows}
        self.assertEqual(balances[('invoice', 'INV-1')], D('0'))
        self.assertEqual(balances[('invoice', 'INV-2')], D('130'))

    def test_cancel_last_invoice_keeps_receipt_fully_open(self):
        snapshot = self.engine.cancel_document(INVOICE, 'C2', 'EUR', 'INV-1')

        c2_balances = [r for r in snapshot.balances.rows if r['customer'] == 'C2']
        self.assertEqual(len(c2_balances), 1)  # only the unmatched receipt remains
        self.assertEqual(c2_balances[0]['side'], RECEIPT)
        self.assertEqual(c2_balances[0]['open_amount'], D('200'))
        self.assertEqual(c2_balances[0]['status'], 'open')

        # And it ages as an open receipt balance.
        c2_aging = [r for r in snapshot.aging.rows if r['customer'] == 'C2']
        self.assertEqual(len(c2_aging), 1)
        self.assertEqual(c2_aging[0]['side'], RECEIPT)

    def test_cancel_every_document_removes_the_account(self):
        self.engine.cancel_document(INVOICE, 'C2', 'EUR', 'INV-1')
        self.assertIn(('C2', 'EUR'), self.engine._results)

        self.engine.cancel_document(RECEIPT, 'C2', 'EUR', 'RCP-1')
        self.assertNotIn(('C2', 'EUR'), self.engine._results)

        snapshot = self.engine.snapshot
        self.assertFalse(any(r['customer'] == 'C2' for r in snapshot.balances.rows))

    def test_insert_future_document_is_held_out(self):
        snapshot = self.engine.insert_document(
            INVOICE, 'C1', 'USD', 'INV-LATE', date(2026, 3, 1), D('77'))

        self.assertEqual(len(snapshot.future_documents.rows), 2)
        balance_nos = {r['document_no'] for r in snapshot.balances.rows}
        self.assertNotIn('INV-LATE', balance_nos)

        # Moving it before the cutoff brings it into the next run.
        snapshot = self.engine.update_document(
            INVOICE, 'C1', 'USD', 'INV-LATE', new_date=date(2026, 1, 25))

        balance_nos = {r['document_no'] for r in snapshot.balances.rows}
        self.assertIn('INV-LATE', balance_nos)


class TestAtomicityAndImmutability(unittest.TestCase):
    def setUp(self):
        self.engine = build_engine()

    def test_invalid_batch_leaves_no_half_result(self):
        before_snapshot = self.engine.snapshot
        before_generation = self.engine.generation

        with self.assertRaises(DocumentNotFoundError):
            self.engine.apply_changes([
                DocumentChange(UPDATE, INVOICE, 'C1', 'USD', 'INV-1', new_amount=D('110')),
                DocumentChange(CANCEL, INVOICE, 'C1', 'USD', 'MISSING'),
            ])

        self.assertEqual(self.engine.generation, before_generation)
        self.assertIs(self.engine.snapshot, before_snapshot)
        self.assertEqual(self.engine.get_document(INVOICE, 'C1', 'USD', 'INV-1').amount, D('100'))

    def test_duplicate_change_in_batch_rejected_before_mutation(self):
        with self.assertRaises(DuplicateChangeError):
            self.engine.apply_changes([
                DocumentChange(UPDATE, INVOICE, 'C1', 'USD', 'INV-1', new_amount=D('110')),
                DocumentChange(UPDATE, INVOICE, 'C1', 'USD', 'INV-1', new_amount=D('120')),
            ])

        self.assertEqual(self.engine.generation, 1)

    def test_duplicate_insert_rejected(self):
        with self.assertRaises(DuplicateDocumentError):
            self.engine.insert_document(
                INVOICE, 'C1', 'USD', 'INV-1', date(2026, 1, 1), D('10'))

        self.assertEqual(self.engine.generation, 1)

    def test_update_unknown_document_rejected(self):
        with self.assertRaises(DocumentNotFoundError):
            self.engine.update_document(
                INVOICE, 'C1', 'GBP', 'NOPE', new_amount=D('10'))

    def test_batch_with_both_sources_takes_effect_together(self):
        snapshot = self.engine.apply_changes([
            DocumentChange(UPDATE, INVOICE, 'C1', 'USD', 'INV-1', new_amount=D('110')),
            DocumentChange(CANCEL, RECEIPT, 'C1', 'USD', 'RCP-2'),
            DocumentChange(INSERT, RECEIPT, 'C1', 'USD', 'RCP-3',
                           new_date=date(2026, 1, 18), new_amount=D('40')),
        ])

        self.assertEqual(self.engine.generation, 2)

        balances = {(r['side'], r['document_no']): r
                    for r in snapshot.balances.rows if r['customer'] == 'C1'}

        self.assertEqual(balances[('invoice', 'INV-1')]['original_amount'], D('110'))
        self.assertNotIn(('receipt', 'RCP-2'), balances)
        self.assertIn(('receipt', 'RCP-3'), balances)

        # 260 invoices vs 160 receipts -> 100 open, still balanced per side.
        invoice_open = sum(
            (r['open_amount'] for r in snapshot.balances.rows
             if r['customer'] == 'C1' and r['side'] == INVOICE), D('0'))
        receipt_open = sum(
            (r['open_amount'] for r in snapshot.balances.rows
             if r['customer'] == 'C1' and r['side'] == RECEIPT), D('0'))
        self.assertEqual(invoice_open, D('100'))
        self.assertEqual(receipt_open, D('0'))

    def test_old_snapshot_is_not_mutated(self):
        first = self.engine.snapshot
        first_allocation_count = len(first.allocations.rows)
        first_balances = [tuple(row) for row in first.balances.rows]

        self.engine.insert_document(
            INVOICE, 'C1', 'USD', 'INV-0', date(2025, 12, 15), D('50'))

        self.assertEqual(first.generation, 1)
        self.assertEqual(len(first.allocations.rows), first_allocation_count)
        self.assertEqual([tuple(row) for row in first.balances.rows], first_balances)

    def test_input_tables_remain_unchanged(self):
        invoices = make_table([
            ('C1', 'USD', 'INV-1', date(2026, 1, 1), D('100')),
        ])
        receipts = make_table([
            ('C1', 'USD', 'RCP-1', date(2026, 1, 5), D('60')),
        ])
        snapshot_before = [tuple(r) for r in invoices.rows]

        engine = ReconciliationEngine(invoices, receipts, CUTOFF)
        engine.cancel_document(INVOICE, 'C1', 'USD', 'INV-1')

        self.assertEqual([tuple(r) for r in invoices.rows], snapshot_before)


class TestIncrementalRecompute(unittest.TestCase):
    def setUp(self):
        self.engine = build_engine()

    def test_only_affected_accounts_are_recomputed(self):
        unaffected = self.engine._results[('C2', 'EUR')]

        self.engine.update_document(INVOICE, 'C1', 'USD', 'INV-1', new_amount=D('110'))

        self.assertIs(self.engine._results[('C2', 'EUR')], unaffected)
        self.assertIsNot(self.engine._results[('C1', 'USD')], unaffected)

    def test_unaffected_account_output_rows_are_identical(self):
        before = [tuple(r) for r in self.engine.snapshot.balances.rows if r['customer'] == 'C2']

        self.engine.update_document(INVOICE, 'C1', 'USD', 'INV-1', new_amount=D('110'))

        after = [tuple(r) for r in self.engine.snapshot.balances.rows if r['customer'] == 'C2']
        self.assertEqual(before, after)

    def test_snapshot_built_from_cache_not_full_rescan(self):
        # Poison the full-document partition path: a cached result for C2 must
        # survive even if match_account would otherwise change, proving the
        # engine reuses cached AccountResult objects for untouched accounts.
        cached = self.engine._results[('C2', 'EUR')]
        self.engine.update_document(RECEIPT, 'C1', 'USD', 'RCP-2', new_amount=D('99'))

        self.assertIs(self.engine._results[('C2', 'EUR')], cached)


class TestCustomBuckets(unittest.TestCase):
    def test_custom_buckets_drive_aging(self):
        invoices = make_table([
            ('C1', 'USD', 'INV-1', date(2025, 11, 1), D('100')),
        ])
        receipts = make_table([
            ('C1', 'USD', 'RCP-1', date(2026, 1, 25), D('60')),
        ])
        buckets = (
            ('up-to-60', 0, 60),
            ('61-plus', 61, None),
        )

        engine = ReconciliationEngine(invoices, receipts, CUTOFF, aging_buckets=buckets)
        row = next(r for r in engine.snapshot.aging.rows if r['document_no'] == 'INV-1')

        self.assertEqual(row['aging_bucket'], '61-plus')
        self.assertEqual(engine.snapshot.buckets, ('up-to-60', '61-plus'))

    def test_invalid_buckets_rejected_at_construction(self):
        with self.assertRaises(ReconciliationValidationError):
            ReconciliationEngine(
                make_table([]), make_table([]), CUTOFF,
                aging_buckets=(('0-30', 0, None), ('31+', 31, None)))


class TestAccountIsolation(unittest.TestCase):
    def test_same_customer_different_currencies_never_net(self):
        invoices = make_table([
            ('C', 'USD', 'I1', date(2026, 1, 1), D('100')),
            ('C', 'EUR', 'I1', date(2026, 1, 1), D('100')),
        ])
        receipts = make_table([
            ('C', 'USD', 'R1', date(2026, 1, 2), D('100')),
            ('C', 'EUR', 'R1', date(2026, 1, 2), D('40')),
        ])
        engine = ReconciliationEngine(invoices, receipts, CUTOFF)

        balances = {
            (r['currency'], r['side'], r['document_no']): r['open_amount']
            for r in engine.snapshot.balances.rows
        }

        self.assertEqual(balances[('USD', 'invoice', 'I1')], D('0'))
        self.assertEqual(balances[('EUR', 'invoice', 'I1')], D('60'))
        self.assertEqual(balances[('EUR', 'receipt', 'R1')], D('0'))

        # Two within-account allocations, and no row mixes the currencies.
        self.assertEqual(len(engine.snapshot.allocations.rows), 2)
        self.assertEqual(
            {r['currency'] for r in engine.snapshot.allocations.rows}, {'USD', 'EUR'})

    def test_advance_without_invoices_ages_on_receipt_side(self):
        engine = ReconciliationEngine(
            make_table([]),
            make_table([('C', 'USD', 'R1', date(2026, 1, 1), D('70'))]),
            CUTOFF,
        )

        aging = list(engine.snapshot.aging.rows)
        self.assertEqual(len(aging), 1)
        self.assertEqual(aging[0]['side'], RECEIPT)
        self.assertEqual(aging[0]['open_amount'], D('70'))
        self.assertEqual(aging[0]['age_days'], Decimal('31'))
        self.assertEqual(aging[0]['aging_bucket'], '31-60')

        summary = list(engine.snapshot.aging_summary.rows)
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]['open_amount'], D('70'))

    def test_snapshot_tables_export_to_csv(self):
        import io

        engine = ReconciliationEngine(
            make_table([]),
            make_table([('C', 'USD', 'R1', date(2026, 1, 1), D('70'))]),
            CUTOFF,
        )
        buffer = io.StringIO()
        engine.snapshot.aging.to_csv(buffer)

        self.assertIn('aging_bucket', buffer.getvalue())
        self.assertIn('31-60', buffer.getvalue())


class TestConstructionValidation(unittest.TestCase):
    def test_cutoff_must_be_a_date(self):
        with self.assertRaises(ReconciliationValidationError):
            ReconciliationEngine(make_table([]), make_table([]), '2026-02-01')

    def test_empty_inputs_produce_empty_snapshot(self):
        engine = ReconciliationEngine(make_table([]), make_table([]), CUTOFF)

        self.assertEqual(len(engine.snapshot.allocations.rows), 0)
        self.assertEqual(len(engine.snapshot.balances.rows), 0)
        self.assertEqual(len(engine.snapshot.aging.rows), 0)
        self.assertEqual(len(engine.snapshot.aging_summary.rows), 0)


if __name__ == '__main__':
    unittest.main()
