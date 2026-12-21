from app.services.pilot_export import build_pair_export_rows, build_pilot_metrics


def test_pair_export_collapses_phases_without_duplicating_evaluations() -> None:
    rows = build_pair_export_rows(
        [
            {
                "attempt_id": "a1",
                "example_code": "e1",
                "example_version": "1",
                "pair_code": "p1",
                "phase": "independent",
                "category": "А",
            },
            {
                "attempt_id": "a1",
                "example_code": "e1",
                "example_version": "1",
                "pair_code": "p1",
                "phase": "shown",
                "shown_category": "А",
            },
            {
                "attempt_id": "a1",
                "example_code": "e1",
                "example_version": "1",
                "pair_code": "p1",
                "phase": "after_view",
                "category": "А",
            },
        ]
    )
    assert len(rows) == 1
    assert rows[0]["independent_category"] == "А"
    assert rows[0]["shown_category"] == "А"
    assert rows[0]["after_view_category"] == "А"
    assert rows[0]["evaluation_count"] == 3


def test_pilot_metrics_cover_comparison_retries_and_completion() -> None:
    attempts = [
        {"id": "a1", "outcome": "analyzed", "retry_of": None},
        {"id": "a2", "outcome": "analyzed", "retry_of": "a1"},
        {"id": "a3", "outcome": "error", "error_code": "AI_TIMEOUT", "retry_of": None},
    ]
    evaluations = [
        {
            "phase": "independent",
            "example_code": "e1",
            "example_version": "1",
            "pair_code": "p1",
            "category": "А",
        },
        {
            "phase": "shown",
            "example_code": "e1",
            "example_version": "1",
            "pair_code": "p1",
            "shown_category": "А",
        },
        {
            "phase": "after_view",
            "example_code": "e1",
            "example_version": "1",
            "pair_code": "p1",
            "a_citation_explicit": "yes",
            "helped": "no",
        },
        {
            "phase": "independent",
            "example_code": "e1",
            "example_version": "1",
            "pair_code": "p2",
            "category": None,
        },
    ]
    metrics = build_pilot_metrics(attempts, evaluations, [{"reason_code": "timeout"}])
    assert metrics["attempts"]["retry_outcome_matches"] == 1
    assert metrics["attempts"]["errors"] == 1
    assert metrics["pairs"]["expected_pair_count"] == 2
    assert metrics["pairs"]["independent_vs_shown"] == {"matches": 1, "comparable_pairs": 1}
    assert metrics["pairs"]["independent_skips"] == 1
    assert metrics["category_a_citation"]["yes"] == 1
    assert metrics["completion"]["without_help"] == 1


def test_pilot_metrics_count_repeat_category_disagreement() -> None:
    metrics = build_pilot_metrics(
        [
            {"id": "a1", "retry_of": None, "outcome": "analyzed"},
            {"id": "a2", "retry_of": "a1", "outcome": "analyzed"},
            {"id": "a3", "retry_of": None, "outcome": "analyzed"},
        ],
        [
            {
                "actor_user_id": "u1",
                "attempt_id": "a1",
                "example_code": "e1",
                "example_version": "1",
                "pair_code": "p1",
                "phase": "shown",
                "shown_category": "А",
                "backend_revision": "b",
                "ai_revision": "i",
                "reference_version": "r",
            },
            {
                "actor_user_id": "u1",
                "attempt_id": "a2",
                "example_code": "e1",
                "example_version": "1",
                "pair_code": "p1",
                "phase": "shown",
                "shown_category": "Б",
                "backend_revision": "b",
                "ai_revision": "i",
                "reference_version": "r",
            },
            {
                "actor_user_id": "u1",
                "attempt_id": "a1",
                "example_code": "e1",
                "example_version": "1",
                "pair_code": "p1",
                "phase": "shown",
                "shown_category": "А",
                "backend_revision": "b",
                "ai_revision": "i",
                "reference_version": "r",
            },
            {
                "actor_user_id": "u1",
                "attempt_id": "a1",
                "example_code": "e1",
                "example_version": "1",
                "pair_code": "p1",
                "phase": "shown",
                "shown_category": "Б",
                "backend_revision": "b",
                "ai_revision": "i",
                "reference_version": "r",
            },
            {
                "actor_user_id": "u1",
                "attempt_id": "a3",
                "example_code": "e1",
                "example_version": "1",
                "pair_code": "p1",
                "phase": "shown",
                "shown_category": "В",
                "backend_revision": "b",
                "ai_revision": "i",
                "reference_version": "r",
            },
        ],
        [],
    )
    assert metrics["pairs"]["repeat_comparisons"] == {
        "groups": 1,
        "consistent": 0,
        "disagreements": 1,
    }
