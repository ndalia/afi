"""Legacy names for the commerce contract's outcome classes.

The connector boundary itself is `gateway/commerce/`: typed roles, per-tenant
bindings and the local `DemoConnector` fixture. Nothing here holds behavior.
"""
from .commerce.contract import AmbiguousOutcome, KnownRejection

AmbiguousWrite = AmbiguousOutcome
BusinessConflict = KnownRejection
