"""Local CLI for an independently reviewed snapshot. Does not start any provider."""

import json
from argparse import ArgumentParser
from pathlib import Path

from ..corpus import Corpus
from ..evidence_snapshot import EvidenceSnapshot
from ..integration_excel import write_integration_report
from ..ml2.registry import RegistrySnapshot
from . import Catalog, analyze_reviewed, read_reviewed_input


def main():
    parser = ArgumentParser(description="Проверка синтетической заявки по размеченному снимку КР.")
    parser.add_argument("request", type=Path)
    for name in ("registry", "evidence", "catalog", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--corpus", type=Path)
    args = parser.parse_args()
    request, facts = read_reviewed_input(args.request)
    result = analyze_reviewed(
        request,
        local_facts=facts,
        registry=RegistrySnapshot.load(args.registry),
        evidence=EvidenceSnapshot.model_validate_json(args.evidence.read_bytes()),
        catalog=Catalog.model_validate_json(args.catalog.read_bytes()),
        approved_corpus=Corpus.model_validate_json(args.corpus.read_bytes()) if args.corpus else None,
    )
    write_integration_report(result, args.output)
    local_input = {"request": request.model_dump(mode="json"), "local_facts": facts.as_dict()}
    (args.output / "local-input.json").write_text(
        json.dumps(local_input, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    count = sum(bool(p.decision.proposed_category or p.decision.upstream_rule_category) for p in result.pairs)
    print(f"Связей с категорией {count} из {len(result.request.links)}. Вызовов модели {result.usage.calls}.")
    return int(
        result.completeness != "COMPLETE"
        or any(p.evidence_status == "PROCESSING_ERROR" for p in result.pairs)
    )


if __name__ == "__main__":
    raise SystemExit(main())
