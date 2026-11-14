"use strict";

/* Local demo only: public fixture credentials from gateway/auth.py, never production keys.
   Pilot and production builds must not ship this file; the console then offers manual sign-in only. */
globalThis.AFI_LOCAL_DEMO = Object.freeze({
  operator: { token: "demo-operator-key", label: "Maison operator" },
  agents: {
    alice: { token: "demo-agent-key", label: "Alice · Maison Demo customer" },
    other: { token: "demo-other-agent-key", label: "Bob · Other tenant isolation test", hint: "This agent belongs to another tenant. The Maison operator cannot inspect or approve its requests. Use the order examples to test isolation." },
  },
});
