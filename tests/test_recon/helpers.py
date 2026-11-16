"""
Shared fixtures for the reconciliation tests.
"""

from datetime import date
from decimal import Decimal

import agate

COLUMN_NAMES = ['customer', 'currency', 'document_no', 'document_date', 'amount']
COLUMN_TYPES = [agate.Text(), agate.Text(), agate.Text(), agate.Date(), agate.Number()]

CUTOFF = date(2026, 2, 1)


def make_table(rows):
    """
    Build an input document table with the standard column layout. Amounts are
    passed as Decimal so values flow through agate.Number unchanged.
    """
    return agate.Table(rows, COLUMN_NAMES, COLUMN_TYPES)


def D(value):
    """Shorthand for exact Decimal construction."""
    return Decimal(value)
