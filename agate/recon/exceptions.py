"""
Exceptions raised by the :mod:`agate.recon` reconciliation subpackage.

These exceptions are always raised *before* any engine state changes, so that a
rejected correction never leaves a half-applied result behind.
"""


class ReconciliationError(ValueError):
    """
    Base class for all reconciliation errors.
    """
    pass


class ReconciliationValidationError(ReconciliationError):
    """
    An input table or a :class:`.DocumentChange` fails validation.

    Raised before any matching is (re)computed, so the previous snapshot stays
    intact.
    """
    pass


class DuplicateDocumentError(ReconciliationValidationError):
    """
    Two documents on the same side share an account and document number.
    """
    pass


class DocumentNotFoundError(ReconciliationValidationError):
    """
    A modification or cancellation references a document that does not exist.
    """
    pass


class DuplicateChangeError(ReconciliationValidationError):
    """
    A single correction batch contains two changes for the same document.
    """
    pass


class AgingBucketError(ReconciliationValidationError):
    """
    A custom aging bucket configuration is invalid.
    """
    pass
