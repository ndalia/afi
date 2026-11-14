# Infrastructure and launch blockers

Decisions only the owner can make. Nothing below has been chosen; the runbooks and code stay
local-only until each is answered. Recorded by the platform work (brief 07).

| Decision | Why it blocks | Unblocks |
|---|---|---|
| Hosting provider, region and network boundary | No staging target, TLS or ingress can be written | Staging config, health checks, deploy |
| Managed PostgreSQL and backup policy (retention, RPO/RTO) | SQLite is single-node; no point-in-time restore | Migrations, restore drill |
| Secret store | Provider and identity credentials have nowhere safe to live | Live connectors, key rotation |
| Identity provider for agents and operators | Demo identities are fixed in code | Real revocation, access review |
| Pilot commerce provider and its quota terms | Provider budgets and outage handling need real limits | Provider call budgets, outage runbook detail |
| Shared limit store (e.g. Redis or the database) | In-memory limits reset on restart and are per process | Multi-instance limits |
| Monitoring, logging and paging stack | Alerts in [README.md](README.md) have nowhere to fire | Alert wiring, log retention |
| Alert owners, on-call hours and escalation | Every alert is unassigned | Pilot operations |
| Cost data sources | Provider, hosting and model costs are unknown and stay unknown | Cost metrics |
| Launch authorization | No public deployment without separate concrete approval | Any deploy |
