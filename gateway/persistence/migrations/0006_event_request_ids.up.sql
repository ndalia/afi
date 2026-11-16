-- The id of the HTTP request that caused each intent event, matching the X-Request-ID response
-- header and the access log. Null for events the outbox worker writes outside a request.

ALTER TABLE intent_events ADD COLUMN request_id text;
