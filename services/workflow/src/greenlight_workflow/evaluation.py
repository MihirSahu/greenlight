from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

WORD_PATTERN = re.compile(r"[^\w']+", re.UNICODE)
ASS_DIALOGUE_PATTERN = re.compile(
    r"^Dialogue:\s*[^,]*,(?P<start>\d+:\d{2}:\d{2}\.\d{2}),(?P<end>\d+:\d{2}:\d{2}\.\d{2}),"
)
REQUIRED_SCENARIO_IDS = frozenset(
    {
        "camera-cuts",
        "centered-speaker",
        "gameplay-speaker",
        "multiple-speakers",
        "noisy-audio",
        "silence-rapid-speech",
        "variable-frame-rate",
    }
)


def normalize_words(value: str | Sequence[Mapping[str, Any]]) -> list[str]:
    if isinstance(value, str):
        text = value
    else:
        text = " ".join(str(item.get("text", item.get("word", ""))) for item in value)
    return [token for token in WORD_PATTERN.sub(" ", text.casefold()).split() if token]


def word_error_rate(
    reference: str | Sequence[Mapping[str, Any]],
    actual: str | Sequence[Mapping[str, Any]],
) -> float:
    reference_words = normalize_words(reference)
    actual_words = normalize_words(actual)
    if not reference_words:
        return 0.0 if not actual_words else 1.0
    previous = list(range(len(actual_words) + 1))
    for reference_index, reference_word in enumerate(reference_words, start=1):
        current = [reference_index]
        for actual_index, actual_word in enumerate(actual_words, start=1):
            current.append(
                min(
                    previous[actual_index] + 1,
                    current[actual_index - 1] + 1,
                    previous[actual_index - 1] + (reference_word != actual_word),
                )
            )
        previous = current
    return previous[-1] / len(reference_words)


def word_timing_mean_absolute_error_ms(
    reference: Sequence[Mapping[str, Any]],
    actual: Sequence[Mapping[str, Any]],
) -> float | None:
    """Measure timestamps for exact words retained by edit-distance alignment."""

    reference_words = [normalize_words([word]) for word in reference]
    actual_words = [normalize_words([word]) for word in actual]
    left = [words[0] if words else "" for words in reference_words]
    right = [words[0] if words else "" for words in actual_words]
    errors: list[int] = []
    for reference_index, actual_index in _aligned_exact_indices(left, right):
        expected = reference[reference_index]
        observed = actual[actual_index]
        if not all(key in expected and key in observed for key in ("startMs", "endMs")):
            continue
        errors.extend(
            [
                abs(int(expected["startMs"]) - int(observed["startMs"])),
                abs(int(expected["endMs"]) - int(observed["endMs"])),
            ]
        )
    return sum(errors) / len(errors) if errors else None


def span_iou(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    left_start, left_end = int(left["startMs"]), int(left["endMs"])
    right_start, right_end = int(right["startMs"]), int(right["endMs"])
    intersection = max(0, min(left_end, right_end) - max(left_start, right_start))
    union = max(left_end, right_end) - min(left_start, right_start)
    return intersection / union if union > 0 else 0.0


def selection_metrics(
    reference: Sequence[Mapping[str, Any]],
    actual: Sequence[Mapping[str, Any]],
    *,
    iou_threshold: float,
) -> dict[str, float | int]:
    reference_matches = [
        max((span_iou(expected, candidate) for candidate in actual), default=0.0)
        for expected in reference
    ]
    actual_matches = [
        max((span_iou(candidate, expected) for expected in reference), default=0.0)
        for candidate in actual
    ]
    matched_reference = sum(value >= iou_threshold for value in reference_matches)
    matched_actual = sum(value >= iou_threshold for value in actual_matches)
    return {
        "referenceCount": len(reference),
        "actualCount": len(actual),
        "recall": matched_reference / len(reference) if reference else 1.0,
        "precision": matched_actual / len(actual) if actual else (1.0 if not reference else 0.0),
        "meanBestIou": sum(reference_matches) / len(reference_matches)
        if reference_matches
        else 1.0,
    }


def validate_render_probe(probe: Mapping[str, Any]) -> list[str]:
    streams = probe.get("streams")
    if not isinstance(streams, Sequence):
        return ["ffprobe payload has no streams"]
    video = next(
        (
            stream
            for stream in streams
            if isinstance(stream, Mapping) and stream.get("codec_type") == "video"
        ),
        None,
    )
    audio = next(
        (
            stream
            for stream in streams
            if isinstance(stream, Mapping) and stream.get("codec_type") == "audio"
        ),
        None,
    )
    failures: list[str] = []
    if video is None:
        failures.append("final render has no video stream")
    else:
        if (video.get("width"), video.get("height")) != (1080, 1920):
            failures.append("final render is not 1080x1920")
        if video.get("codec_name") != "h264":
            failures.append("final video codec is not H.264")
    if audio is None:
        failures.append("final render has no audio stream")
    elif audio.get("codec_name") != "aac":
        failures.append("final audio codec is not AAC")
    return failures


def validate_ass_timing(text: str, duration_ms: int) -> list[str]:
    failures: list[str] = []
    previous_start = -1
    dialogue_count = 0
    for line_number, line in enumerate(text.splitlines(), start=1):
        match = ASS_DIALOGUE_PATTERN.match(line)
        if not match:
            continue
        dialogue_count += 1
        start = _ass_timestamp_ms(match.group("start"))
        end = _ass_timestamp_ms(match.group("end"))
        if start < previous_start:
            failures.append(f"caption line {line_number} is out of order")
        if end <= start:
            failures.append(f"caption line {line_number} has a non-positive duration")
        if start < 0 or end > duration_ms:
            failures.append(f"caption line {line_number} is outside the clip timeline")
        previous_start = start
    if dialogue_count == 0:
        failures.append("caption file contains no dialogue events")
    return failures


def validate_loudness_report(
    report: Mapping[str, Any],
    *,
    target_lufs: float = -16.0,
    tolerance_lu: float = 2.0,
    maximum_true_peak_db: float = -1.0,
) -> list[str]:
    try:
        integrated = float(report["integratedLufs"])
        true_peak = float(report["truePeakDb"])
    except (KeyError, TypeError, ValueError):
        return ["loudness report is missing numeric integratedLufs or truePeakDb"]
    failures: list[str] = []
    if abs(integrated - target_lufs) > tolerance_lu:
        failures.append(
            f"integrated loudness {integrated:.2f} LUFS is outside the target window"
        )
    if true_peak > maximum_true_peak_db:
        failures.append(f"true peak {true_peak:.2f} dB exceeds the maximum")
    return failures


def evaluate_manifest(path: Path) -> dict[str, Any]:
    manifest = _read_json(path)
    if manifest.get("schemaVersion") != 1:
        raise ValueError("Unsupported golden-media manifest schema")
    thresholds = manifest.get("thresholds", {})
    if not isinstance(thresholds, Mapping):
        raise ValueError("Manifest thresholds must be an object")
    scenarios = _validate_scenarios(manifest.get("scenarios"))
    results: list[dict[str, Any]] = []
    for scenario in scenarios:
        result = _evaluate_scenario(path.parent, scenario, thresholds)
        results.append(result)
    return {
        "schemaVersion": 1,
        "passed": all(result["passed"] for result in results),
        "scenarios": results,
    }


def _validate_scenarios(value: object) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        raise ValueError("Manifest scenarios must be an array")
    scenarios: list[Mapping[str, Any]] = []
    scenario_ids: list[str] = []
    for scenario in value:
        if not isinstance(scenario, Mapping):
            raise ValueError("Each golden-media scenario must be an object")
        scenario_id = scenario.get("id")
        if not isinstance(scenario_id, str) or not scenario_id:
            raise ValueError("Each golden-media scenario must have a non-empty id")
        scenario_ids.append(scenario_id)
        for output_name in ("finalProbes", "captions", "loudnessReports"):
            outputs = scenario.get(output_name)
            if not isinstance(outputs, list) or not outputs:
                raise ValueError(
                    f"Scenario {scenario_id!r} must include at least one {output_name} entry"
                )
        scenarios.append(scenario)
    if len(set(scenario_ids)) != len(scenario_ids):
        raise ValueError("Golden-media scenario ids must be unique")
    missing = REQUIRED_SCENARIO_IDS.difference(scenario_ids)
    if missing:
        raise ValueError(
            "Golden-media manifest is missing required scenarios: "
            + ", ".join(sorted(missing))
        )
    return scenarios


def _evaluate_scenario(
    root: Path,
    scenario: Mapping[str, Any],
    thresholds: Mapping[str, Any],
) -> dict[str, Any]:
    failures: list[str] = []
    reference_transcript = _read_json(root / str(scenario["referenceTranscript"]))
    actual_transcript = _read_json(root / str(scenario["actualTranscript"]))
    wer = word_error_rate(reference_transcript["words"], actual_transcript["words"])
    if wer > float(thresholds.get("maxWordErrorRate", 0.2)):
        failures.append(f"word error rate {wer:.4f} exceeds threshold")
    timing_error = word_timing_mean_absolute_error_ms(
        reference_transcript["words"],
        actual_transcript["words"],
    )
    if timing_error is None:
        failures.append("transcript timestamp accuracy could not be measured")
    elif timing_error > float(thresholds.get("maxWordTimingErrorMs", 500)):
        failures.append(f"mean word timing error {timing_error:.2f} ms exceeds threshold")

    reference_candidates = _read_json(root / str(scenario["referenceCandidates"]))
    actual_candidates = _read_json(root / str(scenario["actualCandidates"]))
    selection = selection_metrics(
        reference_candidates["candidates"],
        actual_candidates["candidates"],
        iou_threshold=float(thresholds.get("spanIouThreshold", 0.5)),
    )
    if selection["recall"] < float(thresholds.get("minSelectionRecall", 0.7)):
        failures.append(f"selection recall {selection['recall']:.4f} is below threshold")

    for probe_path in scenario.get("finalProbes", []):
        failures.extend(validate_render_probe(_read_json(root / str(probe_path))))
    for captions in scenario.get("captions", []):
        if not isinstance(captions, Mapping):
            raise ValueError("Caption entries must be objects")
        failures.extend(
            validate_ass_timing(
                (root / str(captions["path"])).read_text(encoding="utf-8"),
                int(captions["durationMs"]),
            )
        )
    for report_path in scenario.get("loudnessReports", []):
        failures.extend(validate_loudness_report(_read_json(root / str(report_path))))
    return {
        "id": scenario["id"],
        "passed": not failures,
        "wordErrorRate": wer,
        "wordTimingMeanAbsoluteErrorMs": timing_error,
        "selection": selection,
        "failures": failures,
        "humanReviewRequired": True,
    }


def _read_json(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def _ass_timestamp_ms(value: str) -> int:
    hours, minutes, seconds = value.split(":")
    whole_seconds, centiseconds = seconds.split(".")
    return (
        int(hours) * 3_600_000
        + int(minutes) * 60_000
        + int(whole_seconds) * 1_000
        + int(centiseconds) * 10
    )


def _aligned_exact_indices(left: Sequence[str], right: Sequence[str]) -> list[tuple[int, int]]:
    matches: list[tuple[int, int]] = []
    matcher = SequenceMatcher(a=left, b=right, autojunk=False)
    for block in matcher.get_matching_blocks():
        matches.extend(
            (block.a + offset, block.b + offset) for offset in range(block.size)
        )
    return matches


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate Greenlight golden-media outputs")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    result = evaluate_manifest(arguments.manifest.resolve())
    rendered = json.dumps(result, indent=2, sort_keys=True)
    if arguments.output:
        arguments.output.write_text(f"{rendered}\n", encoding="utf-8")
    else:
        print(rendered)
    if not result["passed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
