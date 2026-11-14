from unittest import TestCase

from gateway.identity import AgentContext, OperatorContext, OperatorPermission, ToolSpec, visible_tools

CATALOG = (
    ToolSpec("orders.read", required_scope="orders:read"),
    ToolSpec("returns.create", required_scope="returns:create"),
    ToolSpec("knowledge.search", required_scope="knowledge:read"),
    ToolSpec("approvals.decide", required_permission=OperatorPermission.REVIEWER),
    ToolSpec("connections.configure", required_permission=OperatorPermission.CONNECTOR_ADMIN),
    ToolSpec("policies.publish", required_permission=OperatorPermission.POLICY_PUBLISHER),
    ToolSpec("traces.export", required_permission=OperatorPermission.TRACE_EXPORTER),
)
OPERATOR_TOOLS = {tool.name for tool in CATALOG if tool.required_permission}


class ToolCatalogTests(TestCase):
    def names(self, context):
        return {tool.name for tool in visible_tools(context, CATALOG)}

    def test_agent_tokens_never_list_operator_tools(self):
        agent = AgentContext(tenant_id="t", client_id="c", customer_id="cus", grant_id="g",
                             scopes=frozenset({"orders:read", "knowledge:read"}))
        self.assertEqual(self.names(agent), {"orders.read", "knowledge.search"})
        self.assertFalse(self.names(agent) & OPERATOR_TOOLS)

    def test_agent_with_every_scope_still_gets_no_operator_tools(self):
        agent = AgentContext(tenant_id="t", client_id="c", customer_id="cus", grant_id="g",
                             scopes=frozenset({*(tool.required_scope for tool in CATALOG if tool.required_scope),
                                               *OperatorPermission}))
        self.assertFalse(self.names(agent) & OPERATOR_TOOLS)

    def test_operators_see_only_their_permitted_tools_and_no_customer_tools(self):
        reviewer = OperatorContext(tenant_id="t", operator_id="op",
                                   permissions=frozenset({OperatorPermission.VIEWER, OperatorPermission.REVIEWER}))
        self.assertEqual(self.names(reviewer), {"approvals.decide"})
        admin = OperatorContext(tenant_id="t", operator_id="op", permissions=frozenset(OperatorPermission))
        self.assertEqual(self.names(admin), OPERATOR_TOOLS)

    def test_tools_must_declare_exactly_one_requirement(self):
        for kwargs in ({}, {"required_scope": "orders:read", "required_permission": OperatorPermission.VIEWER}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                ToolSpec("ambiguous", **kwargs)
