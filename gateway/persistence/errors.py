class LedgerError(Exception):
    """Base class for ledger contract violations."""


class NotFound(LedgerError):
    pass


class PermissionDenied(LedgerError):
    pass


class IdempotencyConflict(LedgerError):
    """The idempotency key was already used for a different request."""


class StaleWrite(LedgerError):
    """An optimistic write lost to a concurrent change."""


class PolicyVersionConflict(LedgerError):
    """A policy publication was based on a version that is no longer current."""


class ApprovalMismatch(LedgerError):
    """An approval decision referenced a different plan hash."""


class OperationKeyConflict(LedgerError):
    """An intent already has an operation with a different operation key."""


class PreconditionFailed(LedgerError):
    """A transition's in-transaction precondition (grant re-check or caller guard) failed; nothing was written."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons
