"""Builds the company-agent service from the gateway's existing engine and connector registry."""
from gateway.agent.knowledge import AppKnowledge, FixtureKnowledge
from gateway.agent.router import agent_router
from gateway.agent.service import CompanyAgent
from gateway.agent.store import AgentStore
from gateway.commerce.registry import ConnectorUnavailable


def company_agent_router(app, store, engine, registry, enabled_capabilities, agent_dependency, *,
                         planner=None, knowledge=None, agent_store=None):
    def bindings(tenant_id: str, capability: str, role: str):
        try:
            tenant = registry.tenant(tenant_id)
            connector = tenant.binding(capability, role)
            return connector, tenant.descriptors[connector].fingerprint
        except (ConnectorUnavailable, KeyError):
            return None

    fixture = FixtureKnowledge(policy_version=lambda actor: engine.policy(actor)["version"])
    service = CompanyAgent(agent_store or AgentStore(store), engine, enabled_capabilities, bindings,
                           planner=planner, knowledge=knowledge or AppKnowledge(app, fixture))
    app.state.company_agent = service
    return agent_router(service, agent_dependency)
