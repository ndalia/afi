"""Named egress configurations for website inspection.

``public`` is the default: HTTPS on port 443 to public addresses only. A named local
test configuration may additionally allow explicitly listed loopback fixture origins.
There is no switch that disables destination validation, and no request payload can
add an origin.
"""
from dataclasses import dataclass
import ipaddress
from urllib.parse import urlsplit

PUBLIC = "public"
SLICE_A_FIXTURE = "slice_a_fixture"
SLICE_A_DEFAULT_ORIGINS = ("http://127.0.0.1:8091",)
NAMED_CONFIGURATIONS = (PUBLIC, SLICE_A_FIXTURE)


class EgressConfigError(ValueError):
    """The configured egress profile is unknown or unsafe; the gateway refuses to start."""


def _fixture_origin(value: str) -> str:
    parsed = urlsplit(value.strip())
    try:
        port = parsed.port
        loopback = parsed.hostname is not None and ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        loopback, port = False, None
    if (parsed.scheme != "http" or not loopback or port is None or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise EgressConfigError(f"Fixture origin {value!r} must be http://<loopback IP>:<port> with no path")
    host = parsed.hostname
    return f"http://{'[' + host + ']' if ':' in host else host}:{port}"


@dataclass(frozen=True)
class EgressPolicy:
    name: str = PUBLIC
    fixture_origins: frozenset[str] = frozenset()

    @classmethod
    def named(cls, name: str, fixture_origins=(), *, demo: bool = True) -> "EgressPolicy":
        if name not in NAMED_CONFIGURATIONS:
            raise EgressConfigError(f"Unknown website egress configuration {name!r}; use one of {NAMED_CONFIGURATIONS}")
        origins = tuple(o for o in fixture_origins if o and o.strip())
        if name == PUBLIC:
            if origins:
                raise EgressConfigError("Fixture origins are only accepted with the slice_a_fixture configuration")
            return cls()
        if not demo:
            raise EgressConfigError("The slice_a_fixture egress configuration is local demo only")
        return cls(name, frozenset(_fixture_origin(o) for o in (origins or SLICE_A_DEFAULT_ORIGINS)))

    def allows_fixture(self, scheme: str, host: str, port: int | None) -> bool:
        if not self.fixture_origins or scheme != "http" or port is None:
            return False
        return f"http://{'[' + host + ']' if ':' in host else host}:{port}" in self.fixture_origins


PUBLIC_POLICY = EgressPolicy()
