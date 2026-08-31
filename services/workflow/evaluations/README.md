# Golden-media evaluation

This suite measures pipeline regressions against operator-owned media fixtures without making
those source files part of the repository. Put fixtures and generated outputs under `fixtures/`,
copy `manifest.example.json` to `manifest.local.json`, and point each scenario at its reference and
actual JSON files.

The automated gate checks transcript word error rate and timestamp error, interesting-span recall,
output dimensions and codecs, normalized loudness, and ASS caption timing. Each loudness report is
a JSON object such as `{ "integratedLufs": -16.1, "truePeakDb": -1.5 }`, produced from FFmpeg's
`ebur128` or `loudnorm` measurement output. It deliberately does not assign a subjective quality score.
Every run still requires a human to inspect crop continuity, subject visibility, caption
readability, coherent boundaries, and whether the selected moments are genuinely interesting.

The required scenario set is:

1. One centered speaker.
2. Multiple speakers entering and leaving frame.
3. Frequent hard cuts.
4. Gameplay or screen recording with a speaker overlay.
5. Variable-frame-rate media.
6. Noisy audio.
7. Long silence followed by rapid speech.

Run the evaluator from the repository root:

```powershell
pnpm eval:golden services/workflow/evaluations/manifest.local.json
```

The command exits nonzero when an automated threshold fails. Add `--output <path>` after the
manifest to retain a machine-readable report.
