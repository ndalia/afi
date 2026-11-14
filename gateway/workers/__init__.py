"""Outbox-backed dispatch and verification workers.

`ports` defines what a durable store and a connector must provide; `memory` is the
reference store the recovery tests run against; `worker` drives operations through
`gateway.workflows.lifecycle` using only those ports.
"""
