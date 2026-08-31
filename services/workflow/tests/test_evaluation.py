from __future__ import annotations

import pytest

from greenlight_workflow.evaluation import (
    REQUIRED_SCENARIO_IDS,
    _aligned_exact_indices,
    _validate_scenarios,
    selection_metrics,
    validate_ass_timing,
    validate_loudness_report,
    validate_render_probe,
    word_error_rate,
    word_timing_mean_absolute_error_ms,
)


def test_word_error_rate_normalizes_case_and_punctuation() -> None:
    assert word_error_rate("Hello, WORLD!", "hello world") == 0
    assert word_error_rate("one two three", "one four three") == pytest.approx(1 / 3)
    assert word_error_rate(
        [{"text": "hello"}, {"text": "world"}],
        [{"text": "hello"}, {"text": "world"}],
    ) == 0


def test_selection_metrics_match_overlapping_interesting_spans() -> None:
    result = selection_metrics(
        [{"startMs": 1_000, "endMs": 11_000}],
        [
            {"startMs": 2_000, "endMs": 10_000},
            {"startMs": 20_000, "endMs": 25_000},
        ],
        iou_threshold=0.5,
    )

    assert result["recall"] == 1
    assert result["precision"] == 0.5
    assert result["meanBestIou"] == 0.8


def test_word_timing_error_uses_exact_aligned_words() -> None:
    result = word_timing_mean_absolute_error_ms(
        [
            {"text": "one", "startMs": 0, "endMs": 400},
            {"text": "two", "startMs": 500, "endMs": 900},
        ],
        [
            {"text": "one", "startMs": 100, "endMs": 500},
            {"text": "two", "startMs": 600, "endMs": 1_000},
        ],
    )

    assert result == 100


def test_alignment_handles_long_transcripts_without_a_quadratic_matrix() -> None:
    words = [f"word-{index}" for index in range(5_000)]

    matches = _aligned_exact_indices(words, ["inserted", *words])

    assert len(matches) == len(words)
    assert matches[0] == (0, 1)
    assert matches[-1] == (4_999, 5_000)


def test_golden_suite_rejects_missing_required_scenarios() -> None:
    scenario = {
        "id": "centered-speaker",
        "finalProbes": ["probe.json"],
        "captions": [{"path": "captions.ass", "durationMs": 1_000}],
        "loudnessReports": ["loudness.json"],
    }

    with pytest.raises(ValueError, match="missing required scenarios"):
        _validate_scenarios([scenario])


def test_golden_suite_requires_each_automated_output_category() -> None:
    scenarios = [
        {
            "id": scenario_id,
            "finalProbes": ["probe.json"],
            "captions": [{"path": "captions.ass", "durationMs": 1_000}],
            "loudnessReports": ["loudness.json"],
        }
        for scenario_id in REQUIRED_SCENARIO_IDS
    ]
    scenarios[0]["finalProbes"] = []

    with pytest.raises(ValueError, match="finalProbes"):
        _validate_scenarios(scenarios)


def test_render_probe_requires_vertical_h264_and_aac() -> None:
    valid = {
        "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920},
            {"codec_type": "audio", "codec_name": "aac"},
        ]
    }
    invalid = {
        "streams": [
            {"codec_type": "video", "codec_name": "hevc", "width": 1920, "height": 1080}
        ]
    }

    assert validate_render_probe(valid) == []
    assert len(validate_render_probe(invalid)) == 3


def test_caption_timing_rejects_invalid_or_out_of_bounds_events() -> None:
    valid = "Dialogue: 0,0:00:00.00,0:00:01.20,Default,,0,0,0,,Hello"
    invalid = "Dialogue: 0,0:00:02.00,0:00:01.00,Default,,0,0,0,,Bad"

    assert validate_ass_timing(valid, 2_000) == []
    assert validate_ass_timing(invalid, 2_000) == [
        "caption line 1 has a non-positive duration"
    ]


def test_loudness_report_enforces_integrated_and_peak_targets() -> None:
    assert validate_loudness_report({"integratedLufs": -16.1, "truePeakDb": -1.5}) == []
    assert len(validate_loudness_report({"integratedLufs": -22, "truePeakDb": 0})) == 2
