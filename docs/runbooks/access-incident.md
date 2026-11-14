# Access incident

**Symptom.** A spike in 401/403 responses, `resource_not_accessible` or `scope_required` denials
for one principal, a report of cross-tenant data, or a leaked credential.

1. Preserve evidence first: copy `data/gateway.db` and the access logs before changing anything.
2. Find what the principal did. Access logs are one JSON line per request with `request_id`,
   `route`, `status`, `tenant_id` and `principal_id`. They hold no headers, bodies or query
   values, so read intent detail from `intents` and `events` by `principal_id`.
3. Revoke the credential ([revocation.md](revocation.md)).
4. Check tenant isolation: every intent and event row for the principal must have its own
   `tenant_id`. `tests/test_boundaries.py` encodes the isolation rules. Run it against the
   deployed revision.
5. Record the timeline, affected tenants and customers, and data exposed.

**Blocked.** Notification duties, the incident commander and log retention depend on the
owner's security, legal and hosting decisions.
