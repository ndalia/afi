"""Commerce connector boundary: typed contract, outcome classes and per-tenant bindings."""
from .contract import (ACCESS_CODES, CAPABILITY_ROLES, CONTRACT_VERSION, AmbiguousOutcome, CommerceContext,
                       CommerceReader, ConnectorError, Guarantees, InvalidEvidence, KnownRejection,
                       Order, OrderEvidence, Product, ProductQuery, ReturnRecord, ReturnRequest,
                       ReturnVerifier, ReturnWriter, Role, SafePreDispatchFailure,
                       VerificationUnavailable, owned, parse, verify_return)
from .http_connector import HttpCommerceConnector, http_factory
from .mapping import MappedHttpConnector, ReadMapping, mapped_http_factory
from .demo import DemoConnector, demo_factories, demo_profile
from .registry import (ConnectorConfigError, ConnectorDescriptor, ConnectorRegistry,
                       ConnectorUnavailable, TenantConnectors)

__all__ = [name for name in dir() if not name.startswith("_")]
