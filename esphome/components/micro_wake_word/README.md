# Vendored `micro_wake_word` component (external_components override)

This directory is a **verbatim copy** of the `micro_wake_word` component from
**ESPHome 2026.11.2** (PyPI sdist `esphome-2026.11.2.tar.gz`), with exactly one
addition in `micro_wake_word.h`:

- `MicroWakeWord::set_vad_probability_cutoff(uint8_t)` — changes the VAD cutoff
  at runtime (0–255, i.e. the `vad: probability_cutoff` percentage × 2.55).
- `MicroWakeWord::get_vad_probability_cutoff()` — reads it back.

Both delegate to `StreamingModel::set_probability_cutoff()`, which already
exists upstream and is re-read by the inference task on every detection pass —
the only thing missing upstream is a path to the private `vad_model_` member.

## Why

Tuning the VAD cutoff is the main way to stop Smart Listening runs from starting
on non-speech noise. Upstream only lets it be set at compile time, so every
test value means a reflash. The override exposes it as a runtime setter so the
satellite can carry a `number` entity (see
`esphome/smart-listening-vad-knob.yaml`) and tune the value live from
Home Assistant.

## Re-vendor procedure

This override **replaces** the built-in component, so when the ESPHome
Device Builder add-on updates, re-vendor or the satellite keeps building with
the old component:

```bash
pip download esphome==<NEW_VERSION> --no-deps --no-binary :all: -d /tmp/esd
cd /tmp/esd && tar xzf esphome-<NEW_VERSION>.tar.gz \
  esphome-<NEW_VERSION>/esphome/components/micro_wake_word
# copy the extracted files over this directory, then re-apply the two methods
# above to micro_wake_word.h and commit
```

If ESPHome ever lands an equivalent upstream API, delete this directory and the
`external_components` block in `smart-listening-vad-knob.yaml`.
