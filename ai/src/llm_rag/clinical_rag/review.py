"""Export an offline review of locally retrieved evidence for one managed card."""

import argparse
from collections import defaultdict
from html import escape
from pathlib import Path

from llm_rag.integration_excel import read_integration_card
from llm_rag.ml2.registry import RegistrySnapshot
from llm_rag.network_policy import NetworkPolicy

from .applicability import _LABELS
from .bridge import prepare_snapshot
from .sync import config, current, paths


_GROUPS = (
    "Распознанные условия подтверждены",
    "Применимость требует уточнения",
    "Распознанное условие не выполнено",
    "Условия не распознаны",
)
_STATUS = {"confirmed": "подтверждено", "unknown": "неизвестно", "contradicted": "не выполнено"}
_HEADER = """<!doctype html>
<html lang="ru"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Сверка клинических рекомендаций</title>
<style>
body { max-width: 76ch; margin: 2rem auto; padding: 0 1rem; font: 1rem/1.5 system-ui,sans-serif; }
section { border-top: 1px solid #888; margin-top: 2rem; }
summary { cursor: pointer; margin: .5rem 0; overflow-wrap: anywhere; }
blockquote { white-space: pre-wrap; overflow-wrap: anywhere; margin: .5rem 0 1rem 1rem; }
</style>
<h1>Сверка клинических рекомендаций</h1>
<p>Пары пронумерованы в порядке связей в карточке. Группы отражают локальные проверки условий.</p>
"""


def _show_result(result, title, packets):
    yield f"<p>{escape(title)} · редакция {escape(result.edition)} · {escape(result.status)}</p>"
    yield f"<p>Подготовлено пакетов: {len(packets)}.</p>" if packets else "<p>Пакетов нет.</p>"
    if result.review_only:
        yield "<p><strong>Только ручная сверка.</strong></p>"
    packet_parts = [{(f.version, f.location, f.text) for f in packet} for packet in packets]
    original_to_canonical = {
        duplicate: canonical for canonical, duplicates in result.aliases for duplicate in duplicates
    }
    deferred = set(result.deferred)
    grouped = defaultdict(list)
    for hit in result.hits:
        statuses = {status for _, _, status in hit.checks}
        group = 2 if "contradicted" in statuses else 1 if statuses - {"confirmed"} else 0 if statuses else 3
        grouped[group].append(hit)
    for group, label in enumerate(_GROUPS):
        if not grouped[group]:
            continue
        yield f"<h3>{label} ({len(grouped[group])})</h3>"
        for hit in grouped[group]:
            ordinal = hit.block.ordinal
            blocks = (hit.block, *hit.related)
            addresses = {(b.edition, b.locator, b.text) for b in blocks}
            included = [str(i) for i, parts in enumerate(packet_parts, 1) if addresses <= parts]
            coverage = "Пакеты " + ", ".join(included) if included else "Вне подборки"
            if ordinal in deferred:
                coverage = "Вне подборки · обязательный комплект"
            warning = " · содержит предупреждение" if hit.caution else ""
            yield (
                f"<details><summary>Блок №{ordinal} · {escape(hit.block.locator)}"
                f" · {coverage}{warning}</summary>"
            )
            for block in sorted(blocks, key=lambda b: b.ordinal):
                canonical = original_to_canonical.get(block.ordinal)
                crossref = f" · повтор блока №{canonical}" if canonical is not None else ""
                yield f"<p>Блок №{block.ordinal} · {escape(block.locator)}{crossref}</p>"
                yield f"<blockquote>{escape(block.text)}</blockquote>"
            if hit.checks:
                yield "<ul>"
                for source, field, status in hit.checks:
                    yield f"<li>Блок №{source} · {escape(_LABELS.get(field, field))} · {escape(_STATUS.get(status, status))}</li>"
                yield "</ul>"
            yield "</details>"


def render_review(request, issues, prepared):
    yield _HEADER
    for number, link in enumerate(request.links, 1):
        pair = link.item_id, link.diagnosis_id
        yield f"<section><h2>Пара {number}</h2>"
        if issue := issues.get(pair):
            yield f"<p>Статус: {escape(issue)}.</p>"
        if pair in prepared:
            yield from _show_result(*prepared[pair])
        else:
            yield "<p>Пакетов нет. Комплекты не подготовлены.</p>"
        yield "</section>"
    yield "</html>"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--card", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error("Файл отчёта уже существует.")
    base, cfg = config()
    root, registry_path = paths(base, cfg)
    snapshot = current(root, cfg)
    request = read_integration_card(args.card)
    registry = RegistrySnapshot.load(registry_path)
    policy = NetworkPolicy.load(cfg["RAG_NETWORK_TERMS"]) if cfg.get("RAG_NETWORK_TERMS") else NetworkPolicy()
    _, issues, _, prepared, _, _ = prepare_snapshot(
        request, registry, float("inf"), request.links, policy.diagnosis_aliases, root, cfg, snapshot
    )
    report = "\n".join(render_review(request, issues, prepared))
    with args.output.open("x", encoding="utf-8") as file:
        file.write(report)


if __name__ == "__main__":
    main()
