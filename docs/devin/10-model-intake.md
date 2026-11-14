# Bot 10 — Optional model-assisted intake and gated evaluation

This is a later conditional assignment, not a dependency of the deterministic pilot. Follow `docs/devin/README.md`. Begin only when measured request variability justifies model assistance and the human owner approves provider, data use, and spending limits.

## Ownership

Own new `gateway/intake/`, `evals/intake/`, and `docs/intake-evaluation.md`. Coordinate accepted typed inputs with 00 and independent safety evaluation with 08. Do not alter policy, authority, execution, or routing controls independently.

## Work

- Establish a deterministic baseline and a versioned dataset of consented/redacted or clearly synthetic cases, with held-out evaluation data.
- Add an optional intake step that proposes only existing typed capabilities/inputs, preserves hard constraints, asks for missing information, and abstains on unsupported requests.
- Treat notes, product content, retrieved documents, and model output as untrusted. No arbitrary URLs, code execution, invented consent, approval, or provider operations.
- Measure extraction/selection accuracy, abstention, prompt-injection resistance, identity confusion, constraint preservation, latency, and cost including unsuccessful requests.
- Keep the default local demo model-free. Make behavior changes reviewable and reversible; optimization can propose changes, never publish policy/permission changes automatically.

## Acceptance

Held-out results show agreed benefit over the baseline with no regressions in the declared safety cases. Adversarial cases cannot expand authority or fee/resource limits. Missing model configuration cannot silently change core behavior or permit execution. Document actual spend and remaining uncertainty.

Deliver evaluation data provenance, results, configuration instructions without secrets, and a human-reviewed rollout/rollback proposal. Without measured need or approved access, leave this assignment deferred.
