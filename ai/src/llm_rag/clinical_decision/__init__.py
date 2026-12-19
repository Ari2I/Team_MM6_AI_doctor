"""Experimental offline path for reviewed clinical propositions."""

from ..evidence_snapshot import EvidenceSnapshot
from ..integration_contracts import IntegrationRequest, IntegrationResult
from ..ml2.registry import RegistrySnapshot
from .engine import decide
from .models import Catalog

__all__ = ["Catalog", "analyze_reviewed", "decide"]


def analyze_reviewed(
    request: IntegrationRequest,
    *,
    registry: RegistrySnapshot,
    evidence: EvidenceSnapshot,
    catalog: Catalog,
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
    )
    return _run(request, resources=resources, options=options)
