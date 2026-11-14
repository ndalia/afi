"""Prototype: propose a company profile and http connector mapping from a company's OpenAPI spec.

Spec-derived mappings are proposals for an operator to confirm. They never bind
``returns.create`` or claim write guarantees; see docs/onboarding-prototype.md.
"""
from .spec import Proposal, SpecError, propose

__all__ = ["Proposal", "SpecError", "propose"]
