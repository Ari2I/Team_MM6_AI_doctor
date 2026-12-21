from app.services.pilot_export import build_pilot_metrics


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
