# Smart Listening STT Proxy — Design Spec (spike)

Status: largely realised. Shipped in 0.10.0, the STT gate is the only
judge — the conversation agent keeps the plumbing (routing, health, reply service,
late replies, the tracked context the gate peeks at) and forwards everything the gate
accepts. The agent platform did not fully retire, and prefer-local moved to core's
pipeline option. The planned Phase-1 shadow rollout was dropped before release: a gate
that forwards rejections while logging them lets ghost wakes reach the agent with real
side effects, and the decision log calibrates just as well -- the gate ships enforce-only, and its decision-log lines carry no `mode`/`shadow` fields (the phases below are the original plan, kept for history).
Target: `smart_listening` becomes an **STT-proxy integration** (full replacement, not additive).
The conversation-agent platform retires; the gate moves to the STT layer, where it is
authoritative instead of advisory.

## Why

An agent-layer gate cannot govern its siblings. In HA 2026.12, automation sentence
triggers and pipeline-level local intents execute **inside `recognize_intent`, before
the conversation agent is called** (`default_pipeline.py` ~L896–963), regardless of
the prefer-local toggle. Proven leak: the "Voice Set lights to percentage" automation
intercepted "Turn a light on, too." before Smart Listening ever saw the text.

At the STT layer, rejection happens **before any consumer exists**: sentence triggers,
local intents, and agents only ever see approved text. Same decision logic, but now
enforcement is structural rather than discipline.

## Architecture

```
satellite ──audio──▶ stt.smart_listening_proxy (per device)
                        │  tee chunks ──▶ delegate engine (stt.home_assistant_cloud)
                        │  final transcript ──▶ GATE (classifier + rules)
                        │     approve ──▶ return sanitized transcript ──▶ pipeline (sentence triggers, local intents, Halogen)
                        │     reject  ──▶ empty result ──▶ SpeechToTextError("stt-no-text-recognized") ──▶ run dies silently
                        └── fail-open on gate/infra error (approve + log)
```

- The proxy is a plain `SpeechToTextEntity` on the `stt` platform — in-process, no
  wire protocol. No Wyoming compatibility needed; the delegate may itself be
  Wyoming-backed (HA's wyoming integration registers it as a normal stt entity).
- **Per-device binding**: each config entry binds a `device_id` (satellite). This
  restores the context the raw STT layer lacks — wake hints, invite windows,
  threshold selection. Pipelines are already per-satellite, so this is natural.
- Delegation: `async_get_speech_to_text_engine(hass, delegate_entity_id)` returns the
  cloud STT entity (`CloudProviderEntity`); forward the chunk stream to it and gate the
  final transcript. ⚠ Must smoke-test that cloud STT's stream API delegates cleanly
  from a third-party entity (Phase 0 gate).

## Per-device proxy entity

### What moves into the proxy (gate logic)

| Piece | Source in `conversation.py` | Notes |
|---|---|---|
| Classifier calls (q2 address, f follow-up) + both thresholds | `classifier.py` (reused as-is) | Two-threshold selection (wake-word-heard vs not) works via the bound device's wake sensor |
| Rejection rules | echo-reject (`_remove_echo` decision half), `_only_fillers`, short-command, name-only | Pure text rules + names list from config |
| Invite-window tracking | `_invited` / `_open_mic` / `OPEN_MIC_WINDOW` | Proxy subscribes to the same reply-end/TTS events, scoped to its device |
| Sanitization on approved path | `strip_addressed_name`, echo cleanup as mutation | Proxy returns cleaned text; downstream never sees raw |
| Stop fast-path | `_is_stop` | Deterministic rule, pre-classifier. Open decision: proxy executes the stop action (tts cancel / media stop) then drops, vs. approve-pass and let prefer-local core intents handle it. Recommend approve-pass for the spike (less new action surface); revisit if latency matters. |
| decisions.jsonl logging | `_append` writer | Moved; see schema below |
| Fail-open | `classifier_failures` / `_classifier_issue` pattern | Classifier error/timeout → approve + log + issue report |

### What stays (integration shell — platform-independent registrations)

- `switch.smart_listening` — firmware reads it (wake-word-mode duck branch, name-model cutoffs)
- `smart_listening.reply` / `_speak` — automations use it, incl. `listen: true` mic-reopen
- Run/wake sensors, diagnostics, thinking button (harmless; firmware-native LEDs cover approved runs)

### What retires

- Conversation-agent platform (gate code in `conversation.py`)
- `_show_thinking` approval signal — approved runs reach intent progress natively;
  rejected runs die before STT_END is even emitted
- **Ask-back (0.9.4)** — removed by decision: it needs a living conversation run, which
  a dead (rejected) run cannot produce. The hacky alternative (proxy-reject then fire
  `smart_listening.reply` as side-channel TTS) is fragile timing on a dead run; not worth it.

### What is firmware-native (no agent involvement, unchanged)

- **Ducking**: `mixer_speaker.apply_ducking` from voice_assistant callbacks, keyed on
  reply/TTS streaming. Rejected runs never stream TTS → never duck (property preserved
  verbatim from `smart-listening.yaml` L278).
- **Thinking/reply LEDs**: `on_intent_progress` / `on_tts_start` callbacks.

## Routing (pipeline side, at cutover)

- `stt_engine` → the device's proxy entity
- `intent_agent` → target agent directly (Halogen); SL agent indirection removed
- `prefer_local_intents` → **ON**. Safe only because of the proxy: with a per-device
  chokepoint upstream, nothing reaches local intents or sentence triggers that the proxy
  didn't approve. The Dec 6 leak class (toggle creating ungated paths) is dead.
- Sentence-trigger automations only see approved text now; tightening the
  over-matching wildcard patterns is still worthwhile as defense-in-depth, but no
  longer leak-critical.

## STT fallback engine (infra failure only)

Mirror of `_forward`'s backup-agent chain:

```python
result = await asyncio.timeout(SPEECH_TIMEOUT)(self._transcribe(primary, chunks))
if failed:
    result = await self._transcribe(fallback, replay_buffer)
```

- **Tee-buffer**: audio can't be rewound. Wrap the incoming stream; forward each chunk
  to the primary while appending to a per-run ring buffer; replay to the fallback on
  failure. ~32 KB/s per run at 16 kHz PCM. Precedent: the pipeline's own
  `stt_audio_buffer` ring for VAD tails.
- Failure modes: connection-refused fails on first chunk (cheap retry); mid-stream
  failure replays the whole buffer.
- **Boundaries**:
  - Fallback covers *infrastructure* failure only, **never gate rejection** — a
    rejected transcript stays rejected regardless of which engine produced it.
    Otherwise fallback becomes a bypass around the gate.
  - `check_metadata()` the fallback before relying on it (sample rate/codec parity).
  - If the fallback also fails, let `SpeechToTextError` propagate — the run dies
    loudly ("never fail silently" at the deepest layer).
  - Log provenance: `stt_engine: "primary" | "fallback"` in decisions.jsonl
    (mirror of `answered_by`), so primary degradation is visible (`_agent_health` analogue).
- Config: one optional field (`fallback engine`, default none). Value grows when STT
  moves to the halogen NPU ASR — two independently-failing engines, neither outage
  takes voice down.

## Resilience summary

| Failure | Behavior |
|---|---|
| Classifier error/timeout | Fail-open: approve + log + issue report |
| Primary STT down (start or mid-stream) | Replay tee-buffer to fallback engine |
| Fallback missing/incompatible/down | Propagate `SpeechToTextError` → run dies as ERROR event |
| Gate rejection | Empty transcript → `stt-no-text-recognized` → silent death, no duck, no captions |

## Rejection mechanics (the one UX difference vs today)

- Rejection surfaces as a pipeline **ERROR** event (`stt-no-text-recognized`), not
  today's silent `action_done`. Must verify sat1/VPE reaction in Phase 0:
  mic state, trace noise, any transient LED flash (expected: none — the error fires
  before STT_END is emitted).
- **Partial transcripts are buffered** (no progress streaming): rejected utterances
  must never flash on satellite captions. Cost: approved runs lose live captions
  during the STT phase. Accepted trade-off for clean rejection semantics.

## decisions.jsonl schema (additions)

```json
{"ts": "...", "layer": "stt", "agent": "stt.smart_listening_proxy",
 "device_id": "...", "transcript": "...", "stt_engine": "primary|fallback",
 "name_score": 0.0, "p_address": 0.0, "p_followup": 0.0,
 "answer": true, "reason": "...", "shadow": false}
```

- `layer` distinguishes proxy entries from agent-layer entries during shadow mode.
- `shadow: true` in Phase 1 marks would-decide entries (always approved).

## Rollout

| Phase | Action | Rollback |
|---|---|---|
| 0 — Smoke tests | (a) Cloud STT delegation from a third-party entity, end-to-end on a spare pipeline. (b) Forced-rejection test on sat1: ERROR-event handling, mic state, LED behavior. | n/a |
| 1 — Shadow mode | Proxy implemented, `shadow: true` config; delegate → transcribe → full gate → log would-decide → always approve. Existing agent gate still live. Both write decisions.jsonl with `layer` tags. | Delete proxy entry; nothing depended on it |
| 2 — Parity week | Compare proxy would-decide vs agent decisions on real traffic (≥1 week). Validates classification parity + per-device context reconstruction (wake-hint threshold selection). | n/a |
| 3 — Enforce | Flip `enforce` per pipeline (config change). Rejections now kill runs. | Flip config back; instant |
| 4 — Cutover | Pipelines: `stt_engine` → proxy, `intent_agent` → Halogen, `prefer_local_intents` → ON. Delete SL gate code from `conversation.py`; keep the shell (switch, reply service, sensors). | Repoint pipelines; agent code recoverable from git |

Packaging: same repo, second platform (`Platform.STT`) added to `PLATFORMS` in
`__init__.py`; one HACS distribution; shared `classifier.py` and `const.py`.

## Test plan

- Unit: port the existing gate-chain assertions (echo/fillers/short-command/name-only/
  stop rules) to the proxy module; classifier fail-open; tee-buffer replay on
  mid-stream failure; fallback metadata incompatibility; invite-window TTL;
  sanitization on approved path; shadow-mode always-approve invariant.
- Config flow: new STT platform flow (device binding, delegate/fallback pickers,
  thresholds reused); strings/en.json sync.
- Manual (sat1): Phase 0 smoke tests; parity spot-checks during Phase 2.
- CI: `.venv-test` (Python 3.14 / HA 2026.12 / hassil 3.13); version_guard requires
  manifest bump for `custom_components/` changes.

## Versioning

Feature addition → minor bump: **0.10.0** at cutover release (manifest is the single
source of truth; release automation watches main). Phase 1 shadow-mode code can merge
behind the `shadow` default without a user-visible behavior change; the enforce/cutover
release carries the bump.

## Open questions

1. Does cloud STT (`CloudProviderEntity`) delegate cleanly in-process from a
   third-party entity? (Phase 0 gate — everything else is moot if not.)
2. Stop fast-path: approve-pass (recommended for spike) vs proxy-executed stop.
3. Does the firmware flash anything transient on an ERROR run? (Expected: no.)
4. Caption loss during STT phase on approved runs — acceptable? (Assumed yes.)
5. Sentence-trigger automation pattern tightening — fold into this work or separate PR?
   (Separate; not leak-critical after cutover.)
