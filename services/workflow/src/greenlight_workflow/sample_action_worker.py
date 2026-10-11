"""Measure local motion on an explicitly mapped, low-resolution 2 fps proxy."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def scan(path: Path) -> list[float]:
    import cv2
    import numpy as np

    capture = cv2.VideoCapture(str(path))
    scores: list[float] = []
    previous = None
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            if previous is None:
                scores.append(0.0)
            else:
                flow = cv2.calcOpticalFlowFarneback(
                    previous,
                    gray,
                    np.empty((*gray.shape, 2), dtype=np.float32),
                    0.5,
                    2,
                    15,
                    2,
                    5,
                    1.2,
                    0,
                )
                # Subtract global translation: a simple pan should not win by itself.
                residual = flow - np.median(flow.reshape(-1, 2), axis=0)
                magnitude = np.linalg.norm(residual, axis=2)
                difference = float(np.mean(cv2.absdiff(previous, gray))) / 255
                # Hard cuts are useful boundaries, not evidence of physical action.
                scores.append(0.0 if difference > 0.45 else float(np.percentile(magnitude, 85)))
            previous = gray
    finally:
        capture.release()
    if not scores:
        raise RuntimeError("The visual scan could not decode the video proxy")
    return scores


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--proxy", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps({"fps": 2, "scores": scan(args.proxy)}))


if __name__ == "__main__":
    main()
