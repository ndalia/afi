"""Identity failures carry an HTTP status and a stable code, never credential material."""


class IdentityError(Exception):
    def __init__(self, status: int, code: str, message: str, *, reason: str | None = None):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        # Internal diagnostic for audit logs and tests; not returned to callers.
        self.reason = reason or code


def invalid_token(reason: str) -> IdentityError:
    return IdentityError(401, "invalid_token", "A valid access token is required", reason=reason)
