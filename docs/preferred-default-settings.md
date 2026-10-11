# Preferred default settings

Recorded from the user's Samples-page screenshot on October 11, 2026. These are
the preferred settings for future clips. This document records the preference;
it does not change the application's built-in defaults or saved Settings revision.

## Transcription

| Setting                | Preferred value           | Configuration field                |
| ---------------------- | ------------------------- | ---------------------------------- |
| Transcription provider | OpenAI · Whisper API      | `transcription.provider: "openai"` |
| Transcription model    | `whisper-1`               | `transcription.model: "whisper-1"` |
| Source language        | Auto-detect (leave blank) | `transcription.language: null`     |

Keep the selected source audio and use English subtitles, translating captions
when needed rather than dubbing the audio.

## Analysis and volume guard

| Setting            | Preferred value          | Configuration field                             |
| ------------------ | ------------------------ | ----------------------------------------------- |
| Selection provider | OpenAI                   | `selection.provider: "openai"`                  |
| Analyzer model     | `gpt-5.6-luna`           | `selection.model: "gpt-5.6-luna"`               |
| Prompt revision    | `clip-selection-v1`      | `selection.promptRevision: "clip-selection-v1"` |
| Warning threshold  | 50 clips                 | `selection.warningThreshold: 50`                |
| Hard ceiling       | 200 clips                | `selection.hardCeiling: 200`                    |
| Minimum duration   | 15 seconds (15,000 ms)   | `selection.minDurationMs: 15000`                |
| Maximum duration   | 180 seconds (180,000 ms) | `selection.maxDurationMs: 180000`               |

## Preview and captions

| Setting                   | Preferred value                    | Configuration field                               |
| ------------------------- | ---------------------------------- | ------------------------------------------------- |
| Canvas                    | 1080 × 1920 (9:16)                 | Final output dimensions                           |
| Caption preset            | `clean-lower-third-v1`             | `rendering.captionPreset: "clean-lower-third-v1"` |
| Video framing             | Center crop                        | `rendering.framingMode: "center_crop"`            |
| Zoom                      | 55%                                | `rendering.centerCropScale: 0.55`                 |
| Show title banner         | Enabled                            | `rendering.titleBannerEnabled: true`              |
| Show Cherbi watermark     | Enabled                            | `rendering.cherbiWatermarkEnabled: true`          |
| Scene flip probability    | 50% per scene                      | `rendering.sceneFlipProbability: 50`              |
| Audio pitch               | +1 semitone                        | `rendering.audioPitchSemitones: 1`                |
| Transparent color overlay | Green, `#5EA163` (RGB 94, 161, 99) | `rendering.overlayColor: "#5EA163"`               |
| Overlay opacity           | 20%                                | `rendering.overlayOpacity: 20`                    |
| Color filter              | Warm                               | `rendering.colorFilter: "warm"`                   |
| Filter strength           | 100%                               | `rendering.colorFilterStrength: 100`              |
| Trailing footage          | 1.5 seconds (1,500 ms)             | `rendering.trailingFootageMs: 1500`               |
| Scene threshold           | 0.3                                | `rendering.sceneThreshold: 0.3`                   |
| Face sample interval      | 500 ms                             | `rendering.faceSampleIntervalMs: 500`             |

The overlay color was sampled from the solid color swatch in the original
screenshot. Use the updated Cherbi text and cherry icon placement near the
bottom-right edge of the video.

## Applying the preference

Enter these values on **Settings** and save before starting a new source run.
On **Samples**, the same values apply only to that sample and do not save a
Settings revision. Existing runs retain their recorded settings.

Advanced analysis settings were collapsed in the screenshot, and the source,
selection mode, and sample output-quality controls were outside the captured
area. Their values are not specified by this record; retain the current saved
values unless a separate preference is recorded.
