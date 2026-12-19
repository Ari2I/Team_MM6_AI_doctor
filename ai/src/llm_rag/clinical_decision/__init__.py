"""Experimental offline path for reviewed clinical propositions."""

from ..evidence_snapshot import EvidenceSnapshot
from ..integration_contracts import IntegrationRequest, IntegrationResult
from ..ml2.registry import RegistrySnapshot
from .engine import decide
from .intake import LocalFacts, read_reviewed_card, read_reviewed_input
from .models import Catalog

__all__ = ["Catalog", "LocalFacts", "analyze_reviewed", "decide", "read_reviewed_card", "read_reviewed_input"]


def analyze_reviewed(
    request: IntegrationRequest,
    *,
    registry: RegistrySnapshot,
    evidence: EvidenceSnapshot,
    catalog: Catalog,
    local_facts: LocalFacts | None = None,
    approved_corpus=None,
    options=None,
) -> IntegrationResult:
    """Only trusted, externally reviewed inputs. Never accept a catalog from a claimant."""
    from ..integration import IntegrationResources, _run

    resources = IntegrationResources(
        registry=registry,
        evidence=evidence,
        approved_corpus=approved_corpus,
        reviewed_catalog=catalog,
        reviewed_facts=local_facts,
    )
    return _run(request, resources=resources, options=options)
