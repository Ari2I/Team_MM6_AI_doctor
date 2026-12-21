"""Расчёт обезличенной сводки по выгрузке пилота."""

from __future__ import annotations

from collections import Counter
from typing import Any


def _non_empty(value: object) -> bool:
    return isinstance(value, str) and bool(value)


PAIR_EXPORT_FIELDS = (
    "attempt_id",
    "example_code",
    "example_version",
    "pair_code",
    "item_id",
    "diagnosis_id",
    "item_check_id",
    "result_fingerprint",
    "independent_category",
    "shown_category",
    "after_view_category",
    "ai_rule_category",
    "ai_proposed_category",
    "classification_basis",
    "conflict",
    "evidence_status",
    "review_required",
    "empty_category_reason",
    "generation_mode",
    "backend_revision",
    "ai_revision",
    "reference_version",
    "evaluation_count",
)


def build_pair_export_rows(evaluations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Свернуть фазы одной пары в одну строку для связанного экспорта."""

    grouped: dict[tuple[object, ...], dict[str, dict[str, Any]]] = {}
    for row in evaluations:
        key = (
            row.get("attempt_id"),
            row.get("example_code"),
            row.get("example_version"),
            row.get("pair_code"),
        )
        phases = grouped.setdefault(key, {})
        phases.setdefault(str(row.get("phase")), row)

    result: list[dict[str, Any]] = []
    for key, phases in grouped.items():
        source = phases.get("shown") or phases.get("after_view") or phases.get("independent")
        if source is None:
            source = next(iter(phases.values()))
        row = {field: source.get(field) for field in PAIR_EXPORT_FIELDS}
        row.update(
            {
                "attempt_id": key[0],
                "example_code": key[1],
                "example_version": key[2],
                "pair_code": key[3],
                "independent_category": phases.get("independent", {}).get("category"),
                "shown_category": phases.get("shown", {}).get("shown_category"),
                "after_view_category": phases.get("after_view", {}).get("category"),
                "evaluation_count": sum(len(phase_rows) for phase_rows in [phases]),
            }
        )
        result.append(row)
    return result


def build_pilot_metrics(
    attempts: list[dict[str, Any]],
    evaluations: list[dict[str, Any]],
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    independent = [row for row in evaluations if row.get("phase") == "independent"]
    shown = [row for row in evaluations if row.get("phase") == "shown"]
    after_view = [row for row in evaluations if row.get("phase") == "after_view"]

    def identity(row: dict[str, Any]) -> tuple[object, ...]:
        return (
            row.get("actor_user_id"),
            row.get("attempt_id"),
            row.get("example_code"),
            row.get("example_version"),
            row.get("pair_code"),
            row.get("result_fingerprint"),
        )

    pair_keys = {identity(row) for row in evaluations}
    comparable = [
        row
        for row in independent
        if _non_empty(row.get("category"))
        and any(
            identity(shown_row) == identity(row) and _non_empty(shown_row.get("shown_category"))
            for shown_row in shown
        )
    ]
    matches = 0
    for row in comparable:
        displayed = next(
            shown_row
            for shown_row in shown
            if identity(shown_row) == identity(row) and _non_empty(shown_row.get("shown_category"))
        )
        if row.get("category") == displayed.get("shown_category"):
            matches += 1

    attempt_by_id = {row.get("id"): row for row in attempts}
    shown_by_attempt: dict[tuple[object, ...], object] = {}
    for row in shown:
        key = (
            row.get("attempt_id"),
            row.get("actor_user_id"),
            row.get("example_code"),
            row.get("example_version"),
            row.get("pair_code"),
            row.get("backend_revision"),
            row.get("ai_revision"),
            row.get("reference_version"),
        )
        shown_by_attempt.setdefault(key, row.get("shown_category"))

    repeat_groups = 0
    repeat_consistent = 0
    repeat_disagreements = 0
    for key, current_category in shown_by_attempt.items():
        (
            attempt_id,
            actor_id,
            example_code,
            example_version,
            pair_code,
            backend_revision,
            ai_revision,
            reference_version,
        ) = key
        current_attempt = attempt_by_id.get(attempt_id)
        if not current_attempt or current_attempt.get("retry_of") is None:
            continue
        previous_key = (
            current_attempt["retry_of"],
            actor_id,
            example_code,
            example_version,
            pair_code,
            backend_revision,
            ai_revision,
            reference_version,
        )
        if previous_key not in shown_by_attempt:
            continue
        repeat_groups += 1
        if current_category == shown_by_attempt[previous_key]:
            repeat_consistent += 1
        else:
            repeat_disagreements += 1

    retry_outcomes = {row.get("id"): row.get("outcome") for row in attempts}
    repeat_total = 0
    repeat_matches = 0
    for row in attempts:
        previous = row.get("retry_of")
        if previous is None:
            continue
        repeat_total += 1
        if row.get("outcome") == retry_outcomes.get(previous):
            repeat_matches += 1

    event_reasons = Counter(
        str(row.get("reason_code")) for row in events if _non_empty(row.get("reason_code"))
    )
    citation_answers = Counter(row.get("a_citation_explicit") or "missing" for row in after_view)
    completion_without_help = sum(row.get("helped") == "no" for row in evaluations)
    attempt_errors = sum(
        row.get("outcome") in {"error", "failed"} or _non_empty(row.get("error_code"))
        for row in attempts
    )

    return {
        "attempts": {
            "total": len(attempts),
            "completed": sum(row.get("outcome") in {"analyzed", "completed"} for row in attempts),
            "errors": attempt_errors,
            "retries": repeat_total,
            "retry_outcome_matches": repeat_matches,
        },
        "pairs": {
            "expected_pair_count": len(pair_keys),
            "independent_submissions": len(independent),
            "shown_submissions": len(shown),
            "after_view_submissions": len(after_view),
            "shown_category_coverage": sum(_non_empty(row.get("shown_category")) for row in shown),
            "independent_skips": sum(not _non_empty(row.get("category")) for row in independent),
            "manual_or_undetermined": sum(
                row.get("shown_category") == "undetermined" for row in shown
            ),
            "independent_vs_shown": {
                "matches": matches,
                "comparable_pairs": len(comparable),
            },
            "repeat_comparisons": {
                "groups": repeat_groups,
                "consistent": repeat_consistent,
                "disagreements": repeat_disagreements,
            },
        },
        "category_a_citation": {
            "yes": citation_answers.get("yes", 0),
            "no": citation_answers.get("no", 0),
            "unknown": citation_answers.get("unknown", 0),
            "missing": citation_answers.get("missing", 0),
        },
        "completion": {
            "without_help": completion_without_help,
            "evaluation_rows": len(evaluations),
            "event_reason_codes": dict(event_reasons),
        },
        "assumptions": [
            "expected_pair_count считается по уникальным кодам пар, присутствующим в оценках",
            "совпадение сравнивает независимую категорию с категорией в серверной фазе shown",
            "повторяемость сравнивает исходы попыток через retry_of",
            "завершение без помощи считается только при helped=no",
        ],
    }
