# Changes vs upstream

This fork is not a plain mirror. Everything below is this repo's own work on top of upstream 0.6.3.

## Voice PE firmware package (`esphome/smart-listening.yaml`)

- LED phase assignments use the stock `${voice_assist_*_phase_id}` substitution literals instead of raw ints — the stock `control_leds` script compares against those literals, so upstream's raw ints silently match no LED branch
- The Smart Listening wake-word branch sets the "waiting" phase so the ring slow-spins as confirmation the device is listening (set unconditionally: VAD starts the run before the wake word is confirmed, so a guarded set is often skipped)
- No `on_intent_start` ducking — upstream's 255 dB duck of the announcement stream silences the assistant reply; stock firmware defines no ducking at all

## Satellite1 support (`esphome/smart-listening-sat1.yaml`)

A Satellite1 variant of the package that swaps `center_button` for `btn_action`, shims the Voice PE stock internals the lambdas reference (`color_changed`, `group_volume_changed`, an always-off `disable_buttons`; `init_in_progress` already exists on Sat1), and drops the `hey_mycroft` cutoff line (Sat1 ships only `okay_nabu`/`hey_jarvis`).

## No custom timer handling

Upstream intercepts timer requests and runs them through the classifier itself (the `Handle Voice PE timers` option). This fork removes that path entirely: timer requests go to the conversation agent, and Home Assistant's built-in timer intents handle them natively when the agent prefers local commands. Upstream's timer interception bypasses the "prefer handling commands locally" machinery rather than using it, so timers behaved differently depending on the agent.

## Vendored integration (`custom_components/smart_listening`)

Vendored from upstream 0.6.3 and **versioned independently** — this fork's releases start at `0.7.0` and follow their own decisions, not upstream's version numbers. Its behavioral changes vs upstream:

- **The name said on its own is ignored, exactly like ignored side talk** — upstream answers "Hi, how can I help?" and opens the microphone. That greeting also misfired after commands handled by the local agent (the "prefer local commands" case), since such runs never reach Smart Listening and upstream read them as "name heard, no speech".
- **A name that opens an accepted request is not passed on**: "hey Jarvis, play X" reaches the target agent as "play X". The classifier still judges the full sentence; only the forwarded request is stripped, and only when the name starts it ("play Jarvis" stays intact), so automations can match on the command itself. The decision log records the stripped text as `name_stripped`.
- **"Prefer handling commands locally" moved inside the gate**: Home Assistant's own pipeline-level version of this option runs the built-in intents *before* the conversation agent, so intent-shaped speech was answered without Smart Listening ever judging it. The pipeline option must stay off for Smart Listening to gate everything. This fork adds a setting of the same name *inside* Smart Listening: when enabled, an accepted request is offered to the built-in agent first, and only when the built-in agent cannot handle it does the request go to the conversation agent — no intent matched (`no_intent_match`), or an intent matched but no exposed area/device/entity did (`no_valid_targets`, e.g. asking about weather with no weather entity). A matched intent that failed to act (`failed_to_handle`) is kept as the built-in agent's answer. Device commands still execute locally in milliseconds; the LLM answers everything else; nothing bypasses the gate. The decision log records `answered_by: "local intents"` and, on a fall-through, `local_first`.
- **Decision model classifier (`ai_task`, 0.9.0)**: a new backend that picks the classifier from Home Assistant's registered AI task entities — the same dropdown pattern as the target agent — instead of a hand-typed endpoint. The picker lists only `ai_task` entities that can evaluate questions (the EVALUATE feature), created for example through the Local OpenAI LLM integration ("Add decision model"); setup then asks for nothing else, because the entity brings its own server, model and API key. Gating requests go through the `ai_task.evaluate` service rather than a direct HTTP call, and the same measured Clef request shape ("instructions" field, kind question first) is sent so that backend's default threshold (0.5) carries over. Switching away from this backend clears the entity choice; switching to it clears any leftover URL, model and API key.
- **One Clef entry (0.9.0, breaking)**: Clef on Cloudflare Workers AI is no longer a separate classifier type. There is a single Clef choice: enter your local server's URL, or leave it empty and enter a Cloudflare account ID (plus a Workers AI token) — the account ID is what selects Cloudflare, and the endpoint URL is built from it. The pre-merge `clef_cloud` type was removed outright: an entry saved under it stops gating and must be re-selected once as Clef with the account ID. This fork targets a single maintainer's install, so no migration shim is kept.
