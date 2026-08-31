from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any


def track_face(
    source: Path,
    *,
    start_ms: int,
    end_ms: int,
    sample_interval_ms: int,
    scene_boundaries_ms: list[int],
    model_path: Path,
) -> dict[str, Any]:
    matplotlib_cache = Path(tempfile.gettempdir()) / "greenlight-matplotlib"
    matplotlib_cache.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR", str(matplotlib_cache))
    import cv2  # type: ignore[import-not-found,import-untyped]
    import mediapipe as mp  # type: ignore[import-not-found,import-untyped]

    capture = cv2.VideoCapture(str(source), cv2.CAP_FFMPEG)
    if not capture.isOpened():
        raise RuntimeError("OpenCV could not open the source video")
    samples: list[dict[str, object]] = []
    smoothed_x: float | None = None
    last_time = start_ms
    next_scene = 0
    try:
        options = mp.tasks.vision.FaceDetectorOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=str(model_path)),
            min_detection_confidence=0.55,
        )
        with mp.tasks.vision.FaceDetector.create_from_options(options) as detector:
            for timestamp_ms in range(start_ms, end_ms + 1, sample_interval_ms):
                while (
                    next_scene < len(scene_boundaries_ms)
                    and timestamp_ms - start_ms >= scene_boundaries_ms[next_scene]
                ):
                    smoothed_x = None
                    next_scene += 1
                capture.set(cv2.CAP_PROP_POS_MSEC, timestamp_ms)
                ok, frame = capture.read()
                if not ok:
                    continue
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                result = detector.detect(image)
                detections = result.detections
                if not detections:
                    samples.append(
                        {
                            "timeMs": timestamp_ms - start_ms,
                            "centerX": smoothed_x if smoothed_x is not None else 0.5,
                            "confidence": 0.0,
                        }
                    )
                    continue
                detection = max(
                    detections,
                    key=lambda item: item.categories[0].score or 0.0,
                )
                box = detection.bounding_box
                observed_x = min(
                    1.0,
                    max(0.0, (box.origin_x + box.width / 2) / frame.shape[1]),
                )
                confidence = float(detection.categories[0].score or 0.0)
                if smoothed_x is None:
                    smoothed_x = observed_x
                else:
                    elapsed_seconds = max(0.001, (timestamp_ms - last_time) / 1000)
                    delta = observed_x - smoothed_x
                    if abs(delta) > 0.03:
                        maximum_delta = 0.10 * elapsed_seconds
                        smoothed_x += max(-maximum_delta, min(maximum_delta, delta * 0.35))
                last_time = timestamp_ms
                samples.append(
                    {
                        "timeMs": timestamp_ms - start_ms,
                        "centerX": round(smoothed_x, 6),
                        "confidence": round(confidence, 6),
                    }
                )
    finally:
        capture.release()
    confident = len([sample for sample in samples if float(str(sample["confidence"])) >= 0.55])
    tracking_available = confident >= max(2, len(samples) // 3)
    return {
        "mode": "single_face_tracking" if tracking_available else "center_crop",
        "requestedMode": "single_face_tracking",
        "fallbackReason": None if tracking_available else "insufficient_face_confidence",
        "sampleIntervalMs": sample_interval_ms,
        "deadZone": 0.03,
        "maximumPanPerSecond": 0.10,
        "samples": samples,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--start-ms", type=int, required=True)
    parser.add_argument("--end-ms", type=int, required=True)
    parser.add_argument("--sample-interval-ms", type=int, required=True)
    parser.add_argument("--scenes-json", required=True)
    parser.add_argument("--model", type=Path, required=True)
    arguments = parser.parse_args()
    scenes = json.loads(arguments.scenes_json)
    if not isinstance(scenes, list) or not all(isinstance(value, int) for value in scenes):
        raise RuntimeError("Scene boundaries are invalid")
    print(
        json.dumps(
            track_face(
                arguments.source,
                start_ms=arguments.start_ms,
                end_ms=arguments.end_ms,
                sample_interval_ms=arguments.sample_interval_ms,
                scene_boundaries_ms=scenes,
                model_path=arguments.model,
            ),
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    main()
