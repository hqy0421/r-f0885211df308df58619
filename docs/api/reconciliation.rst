=====================
Reconciliation (核销)
=====================

The :mod:`agate.recon` subpackage reconciles sales invoices against receipts
*per customer and per currency*. At a configurable cutoff date the two sides
are matched in FIFO order (document date, then document number as a
deterministic tie-breaker) and the results are exposed as native
:class:`.Table` objects, so every agate feature (printing, CSV/JSON export,
aggregation, pivoting) works on them directly.

All amounts are kept as exact :class:`decimal.Decimal` values through agate's
:class:`.Number` type — no floating-point arithmetic is ever performed.

Basic usage
===========

.. code-block:: python

    from datetime import date
    from decimal import Decimal
    import agate
    from agate.recon import ReconciliationEngine

    names = ['customer', 'currency', 'document_no', 'document_date', 'amount']
    types = [agate.Text(), agate.Text(), agate.Text(), agate.Date(), agate.Number()]

    invoices = agate.Table([
        ('Acme', 'USD', 'INV-1', date(2026, 1, 1), Decimal('1000')),
        ('Acme', 'USD', 'INV-2', date(2026, 1, 20), Decimal('1500')),
    ], names, types)

    receipts = agate.Table([
        ('Acme', 'USD', 'RCP-1', date(2025, 12, 28), Decimal('1200')),
        ('Acme', 'USD', 'RCP-2', date(2026, 1, 15), Decimal('1000')),
    ], names, types)

    engine = ReconciliationEngine(invoices, receipts, date(2026, 2, 1))
    snapshot = engine.snapshot

Output tables
=============

Each :class:`.ReconciliationSnapshot` holds five tables:

* :attr:`~.ReconciliationSnapshot.allocations` — the FIFO allocation detail
  (分摊明细): one row per invoice/receipt pair with the amount applied.
* :attr:`~.ReconciliationSnapshot.balances` — the post-matching balance of
  every document on both sides (两边单据余额) with ``original_amount``,
  ``applied_amount``, ``open_amount`` and a ``cleared``/``open`` status.
* :attr:`~.ReconciliationSnapshot.aging` — per-document aging. Only documents
  with a non-zero **open amount** appear, so fully cleared documents never
  inflate the aging figures. Open receipts represent advances (预收).
* :attr:`~.ReconciliationSnapshot.aging_summary` — open amounts bucketed by
  customer, currency, side and aging bucket. Zero buckets are omitted.
* :attr:`~.ReconciliationSnapshot.future_documents` — documents dated after
  the cutoff. They are listed for audit but never matched or aged.

The default buckets are ``0-30``, ``31-60``, ``61-90``, ``91-180`` and
``180+`` days (boundaries inclusive). Pass a custom
``(label, min_age, max_age)`` configuration with the ``aging_buckets``
argument; the final bucket must be open-ended (``max_age=None``).

FIFO and advances
=================

Invoices and receipts are each sorted by date then document number and walked
with two pointers, applying the smaller open amount at each step. A receipt
dated before the invoices it settles is treated as an advance: once all
invoices are covered, its unapplied remainder stays open on the receipt side
and is aged from the receipt date. Reconciliation never crosses customers or
currencies.

A key-only :meth:`.Table.join` is not sufficient for this work: a join pairs
rows without consuming amounts, so it cannot produce the post-matching open
balances that the aging calculation requires.

Corrections and incremental recomputation
=========================================

Old documents can be corrected with :class:`.DocumentChange` objects using
:meth:`.ReconciliationEngine.apply_changes` (or the ``insert_document``,
``update_document`` and ``cancel_document`` convenience wrappers):

* ``insert`` — backfill a missing document (补录),
* ``update`` — change the date and/or amount of an existing one (修改),
* ``cancel`` — remove a document (取消).

Identity fields (customer, currency, document number) cannot be edited in
place; move a document by cancelling it and inserting a replacement in the
same batch.

A batch is validated in full before anything changes. Unknown targets,
duplicate keys and invalid amounts raise an exception and leave the previous
snapshot intact — an illegal correction never produces a half-applied result.
Changes to both source tables in one batch take effect together in their final
state.

Only the (customer, currency) accounts touched by a batch are re-matched: the
downstream allocations of those accounts are withdrawn and recalculated, while
every other account keeps its cached :class:`.AccountResult`. Snapshots are
assembled from those cached results, so applying a correction never re-runs
matching over the full document set.

Immutability
============

The input tables, every generated snapshot and all internal document records
are immutable. Each successful batch creates a new snapshot with an
incremented ``generation``; old snapshots remain readable. The input tables
passed to the engine are never modified either.

API
===

.. autosummary::
    :nosignatures:

    agate.recon.ReconciliationEngine
    agate.recon.ReconciliationSnapshot
    agate.recon.DocumentChange
    agate.recon.DocumentRecord
    agate.recon.Allocation
    agate.recon.AccountResult

.. autoclass:: agate.recon.ReconciliationEngine
    :members:
    :undoc-members:

.. autoclass:: agate.recon.ReconciliationSnapshot
    :members:
    :undoc-members:

.. autoclass:: agate.recon.DocumentChange
    :members:
    :undoc-members:

.. autoclass:: agate.recon.DocumentRecord
    :members:
    :undoc-members:

.. autoclass:: agate.recon.Allocation
    :members:
    :undoc-members:

.. autoclass:: agate.recon.AccountResult
    :members:
    :undoc-members:

Exceptions
==========

.. autosummary::
    :nosignatures:

    agate.recon.ReconciliationError
    agate.recon.ReconciliationValidationError
    agate.recon.DuplicateDocumentError
    agate.recon.DuplicateChangeError
    agate.recon.DocumentNotFoundError
    agate.recon.AgingBucketError

.. autoexception:: agate.recon.ReconciliationError
.. autoexception:: agate.recon.ReconciliationValidationError
.. autoexception:: agate.recon.DuplicateDocumentError
.. autoexception:: agate.recon.DuplicateChangeError
.. autoexception:: agate.recon.DocumentNotFoundError
.. autoexception:: agate.recon.AgingBucketError
