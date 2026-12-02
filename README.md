# Smart Listening for Home Assistant

> **This project is based on [mike-nott/smart-listening](https://github.com/mike-nott/smart-listening) and is maintained independently.** It bundles the ESPHome firmware packages and the Home Assistant integration so the firmware and the agent can evolve together, extends support to the [FutureProof Satellite1](https://github.com/FutureProofHomes/Satellite1-ESPHome) alongside the Home Assistant Voice PE, and makes deliberate changes to both parts — all listed under [Changes vs upstream](#changes-vs-upstream). All credit for Smart Listening goes to upstream — please star/support [mike-nott/smart-listening](https://github.com/mike-nott/smart-listening).

A Home Assistant custom integration and firmware package for the **Home Assistant Voice PE** and the **[FutureProof Satellite1](https://github.com/FutureProofHomes/Satellite1-ESPHome)** that removes the wake word. You talk to your assistant the way you would talk to a person in the room ("Nova, what time is it?"), with no chime and no pause. The device sends the speech it hears to speech-to-text, and Smart Listening decides which of it was meant for the assistant. Only that speech reaches your conversation agent; the rest is dropped silently.

Sibling projects: [MCP Assist](https://github.com/mike-nott/mcp-assist) and [Smart Announcements](https://github.com/mike-nott/smart-announcements).

## Key Features

- ✅ **No Wake Word, No Chime**: Say the assistant's name anywhere in a sentence, at normal speed
- ✅ **Ghost Wake Protection**: TV, radio and conversations that mention the name are judged before anything answers
- ✅ **Fuzzy Name Matching**: Transcription slips such as "Novva" still count as the name
- ✅ **Wake Word Hint**: When speech detection clips the start of a sentence, the device's wake word model tells Smart Listening the name was said. It counts only in the first 1.5 s of the speech, so a name the model hears in the middle of TV or a conversation doesn't start a request
- ✅ **Natural Follow-ups**: The device listens again straight after each answer, so you can carry on without the name; each follow-up is judged too
- ✅ **Name-Only Calls Stay Silent**: Say just "Nova" and it ignores you exactly like ignored side talk — no greeting, no open microphone (this fork's change; upstream greets "Hi, how can I help?")
- ✅ **Echo Check**: The assistant's own reply, heard back through the microphone, is ignored, even when someone talks over it: only what they said is judged
- ✅ **Stop Means Stop**: "Stop.", "Shut up." or "Never mind." in a follow-up ends the conversation with no reply
- ✅ **Short Commands Always Work**: "Nova, stop", "Nova, louder" and similar are answered without a model call
- ✅ **Honest LEDs**: The thinking ring lights only once a request has been accepted, so the device stays dark while it ignores the TV
- ✅ **Choice of Classifier**: Clef (self-hosted or on Cloudflare), Jev (TypeSafe cloud), any OpenAI-compatible endpoint, or no model at all
- ✅ **Several Assistants**: One config entry per assistant, each with its own names and conversation agent
- ✅ **Per-Device Off Switch**: Turn Smart Listening off on any device to get the stock wake word behaviour
- ✅ **Satellite Timers**: "Nova, set a timer for 10 seconds" starts the device's own timer (LED countdown, ring) in about a tenth of a second, without the conversation agent, and loose wording works too
- ✅ **Backup Agent**: If the main conversation agent is down, requests go to a backup; failing that, the assistant says it isn't available instead of staying silent
- ✅ **Visible Failures**: An agent or classifier that stops answering shows under Settings → Repairs until it recovers
- ✅ **Decision Log**: Optional log of every decision, with scores, for tuning

## The Problem Smart Listening Solves

Wake words are a compromise:
- They trigger on things that only sound like the name (ghost wakes), often from the TV
- You have to say them first, wait for the chime, then speak
- A sensitive model wakes too often; a strict one misses you
- They cannot tell "Nova, turn the lights off" from "I asked Nova to turn the lights off"

Smart Listening hears the whole sentence before deciding, so it can tell the difference.

## How Smart Listening Works

1. **The device hears speech.** With the Smart Listening switch on, the device's voice activity detector starts a request whenever someone speaks. No wake word, no chime, no LEDs.
2. **Home Assistant transcribes it** with your speech-to-text engine, as for any Assist request.
3. **Smart Listening judges the transcript**, in this order:
   - Did the device's wake word model trigger in the first 1.5 s of this speech? Then the name was said, even if the transcript lost it.
   - Is this the assistant's last reply, heard back? Ignore it. If someone spoke over it, take the reply's words out and judge only theirs.
   - In a follow-up, does a sentence end with "stop", "shut up", "be quiet", "cancel" or "never mind"? Say nothing and stop listening ("Stop the music" is still a request).
   - Is it the name followed by a short command ("stop", "cancel", "thank you")? Answer it.
   - Does the transcript contain the name (fuzzy match)? If not, and it is outside the follow-up window, ignore it. No model is called.
   - Ask the classifier "Is this a request for Nova?", and within the follow-up window "Does this continue what Nova just said?"
   - Answer only if the classifier's score passes the threshold.
4. **Accepted speech** turns on the thinking LEDs and goes to your conversation agent. The reply plays as normal.
5. **Ignored speech** gets an empty reply: no sound, no LEDs, and no chat history.

Requests that do not come from speech detection (the centre button, or a wake word on a device with Smart Listening switched off) pass straight through to your conversation agent without being judged.

## Requirements

- Home Assistant 2025.8 or newer
- A Home Assistant Voice PE or [FutureProof Satellite1](https://github.com/FutureProofHomes/Satellite1-ESPHome) with its firmware built from YAML in the ESPHome Device Builder add-on (an adopted device)
- A speech-to-text engine (local Whisper or Speech-to-Phrase, Home Assistant Cloud, etc.). Every unmuted device sends all the speech it hears, so a local engine needs headroom
- A conversation agent to answer requests (MCP Assist, OpenAI, Ollama, the built-in Assist agent, etc.)
- Optional: a classifier (see [Classifiers](docs/classifiers.md))

## Installation

### Option A: HACS

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=jarneson33&repository=smart-listening&category=integration)

1. The first time only: add this repository as a HACS custom repository (the link above pre-fills it; type **Integration**)
2. Search for **Smart Listening** in HACS, open it and select **Download**
3. Restart Home Assistant

Later versions arrive as normal HACS updates — each GitHub release (tagged from the integration version) ships a ready-made `smart_listening.zip`.

### Option B: Manual
1. Download `smart_listening.zip` from the latest [GitHub release](https://github.com/jarneson33/smart-listening/releases) and unzip into your Home Assistant `config/` folder (or copy `custom_components/smart_listening` from this repository)
2. Restart Home Assistant

## Setup

### 1. Add a Smart Listening agent

Go to **Settings → Devices & services → Add integration → Smart Listening** and choose:
- **Conversation agent**: the agent that answers accepted requests
- **Assistant names**: the names the assistant answers to, separated by commas, for example `Nova, Hey Nova`. The first is the main name
- **Classifier**: how speech containing the name is judged

This creates a conversation agent called **Smart Listening - Nova**.

### 2. Create an Assist pipeline

Go to **Settings → Voice assistants → Add assistant**. Pick your speech-to-text and text-to-speech engines as usual, and set the **Conversation agent** to **Smart Listening - Nova**.

If you rename this pipeline later, re-select it on every device straight away: devices fall back to the preferred pipeline when the name they stored no longer exists.

### 3. Add the firmware package

Build requirement: ESPHome ≥ 2026.11.0 — Smart Listening needs the wake-word-audio forwarding added in 2026.11.

**Voice PE**

1. Copy [`esphome/smart-listening.yaml`](esphome/smart-listening.yaml) to `/config/esphome/packages/smart-listening.yaml`
2. In the Device Builder, edit each Voice PE and add the package **after** the stock package:

   ```yaml
   packages:
     voice_pe: github://esphome/home-assistant-voice-pe/home-assistant-voice.yaml@26.9.0
     smart_listening: !include packages/smart-listening.yaml
   ```

3. Install the firmware

The package is written against stock firmware 26.9.0. It replaces some of the stock package's handlers, so check it again before moving to a newer stock version.

**Satellite1**

The Satellite1 firmware itself does not compile against 2026.11 until [FutureProofHomes/Satellite1-ESPHome#618](https://github.com/FutureProofHomes/Satellite1-ESPHome/pull/618) lands — until then, take both the base config and the custom components from `romiroprg/Satellite1-ESPHome` branch `fix/esphome-2026.11-audio-dacs` (the example below is set up that way). That branch defaults `xmos_fw_version` to `v1.1.0-beta.1`, which has an audio-pipeline memory crash that kills the mic after a while — override the substitution to `v1.1.0-beta.2`.

1. Copy [`esphome/smart-listening-sat1.yaml`](esphome/smart-listening-sat1.yaml) to `/config/esphome/packages/smart-listening-sat1.yaml`
2. In the Device Builder, edit the Satellite1 and add the package **after** the Satellite1 base package:

   ```yaml
   packages:
     satellite1: github://romiroprg/Satellite1-ESPHome/config/satellite1.yaml@fix/esphome-2026.11-audio-dacs
     smart_listening: github://jarneson33/smart-listening/esphome/smart-listening-sat1.yaml@main
   ```

3. Install the firmware

[`examples/satellite1.yaml`](examples/satellite1.yaml) is a complete ready-made device config, including the `ext_comp_repo_url`/`ext_comp_repo_ref` and `xmos_fw_version` substitutions and a pinned commit for reproducible builds ([`examples/satellite1-dashboard.yaml`](examples/satellite1-dashboard.yaml) is the dashboard-style variant). Pin the `smart_listening` ref to a release tag or commit SHA rather than `main` so branch moves never silently change your firmware.

### 4. Turn it on

On each device's page:
- Set **Assistant** to the pipeline from step 2
- If you have a wake word model for the assistant's name, choose it as the **Wake word**: it is used as a hint
- Turn on the **Smart Listening** switch. It starts off after every firmware install

## The Firmware Package

The package adds four entities to each device:

| Entity | Purpose |
| --- | --- |
| `switch` Smart Listening | On: requests start on speech. Off: stock wake word behaviour |
| `binary_sensor` Smart Listening run | On while a request started by speech detection is running |
| `text_sensor` Smart Listening wake word | The wake word heard during the current speech, if any |
| `button` Smart Listening thinking | Pressed by the integration to show the thinking LEDs once it accepts a request |

With the switch on:
- Speech starts a request silently, without the chime or the listening LEDs
- A wake word no longer starts a request of its own. It still stops a ringing timer or an announcement, and otherwise tells Smart Listening the name was said
- The wake word models' cutoffs drop to 0.80, since a false trigger now costs nothing: the integration still decides. The package does this for the stock models (Okay Nabu, Hey Jarvis, Hey Mycroft — Satellite1 ships Okay Nabu and Hey Jarvis only); if you use your own models, edit the `smart_listening_cutoffs` script
- A single press of the centre button during a speech run starts a normal request instead
- Mute, timers and announcements work as stock

## Configuration

Open **Smart Listening → Configure** on the agent to change any setting. Changes apply straight away, without a restart. The full reference lives in the docs:

- **[Configuration reference](docs/configuration.md)** — every setting and its default, plus how to tune the thresholds
- **[Classifiers](docs/classifiers.md)** — the classifier options (self-hosted Clef, Clef on Cloudflare, Jev, any OpenAI-compatible endpoint, name only) and measured comparisons

## Timers

Home Assistant's satellite timers (the LED ring countdown and the ring when it ends) only start when Home Assistant's own timer command runs for that device. LLM agents usually can't do that, so Smart Listening handles timers itself:

1. An accepted request that mentions a time ("timer", "minutes", "how long", "half an hour"...) is put to the classifier as one question: start, cancel, add time, take off time, pause, resume, how long's left, a reminder, or something else. Requests without a time word go straight to the conversation agent, with no extra delay.
2. If it's a timer command with a score of at least the timer threshold, Smart Listening reads the duration ("10 seconds", "an hour and a half", "ninety seconds") and the timer's name ("the pasta timer"), runs the timer command on the device that heard it, and replies ("Timer set for 10 seconds.").
3. Anything else goes to the conversation agent as usual: reminders with a message ("remind me in 15 minutes to take the washing out"), questions that only mention a time, low scores, or a duration it can't read.

Loose wording works: "time the eggs, 6 minutes", "count down three minutes", "give the timer another two minutes", "how long until the pasta's done?". Named timers, "cancel all the timers", and pressing the device's button and asking all work too. To stop a ringing timer, say the assistant's name or press the button, as usual.

Measured on 60 labelled requests (40 timer commands, 5 reminders, 15 that only mention a time):

| Classifier | Time per check | Right | Wrong timer action at 0.6 | Timer commands left to the agent |
| --- | --- | --- | --- | --- |
| Clef (self-hosted) | 68 ms (median) | 53/60 | 0 | 1 |
| Jev `jev-1.14.0` | 186 ms (median) | 58/60 | 0 | 2 |

Timers need a classifier (not "name only") and work in English only. Requests in other languages go to the agent.

## When the conversation agent is down

If the agent that answers requests can't be reached, Smart Listening does not leave you in silence:

1. **The backup agent answers**, if one is set. Use one that does not depend on the same server, for example a local model if your main agent is in the cloud.
2. **Otherwise the assistant says** "Sorry, Nova isn't available right now."

An agent counts as failed when it is missing (for example, its integration has not loaded), raises an error, takes longer than the agent timeout, or replies with an `unknown` error, which is how LLM agents such as MCP Assist report a server failure. Other errors, such as "there is no device called that", are real answers: they are spoken as they are, and the request is not sent again.

While the main agent keeps failing, **Settings → Repairs** shows "Nova: \<agent\> isn't answering", and Home Assistant's log has one warning. Both clear themselves the next time the agent answers. The same happens when the classifier stops answering: speech is judged by the name position until it recovers.

The decision log records which agent answered (`answered_by`) and why the others failed (`agent_error`, `backup_error`).

## Late replies (for agents)

Some agents answer at once ("On it.") and send the result later. Send that later answer through the `smart_listening.reply` action instead of an announcement, so it plays where the room's replies play: from the device, or from the room speaker set in **Room speaker script**. Afterwards the device listens, and what it hears is judged as a follow-up.

```yaml
action: smart_listening.reply
data:
  area: Kitchen          # the room the request came from
  message: "Your Spirit Energy quote arrived this morning."
```

- **`area`** picks the satellite in that room that uses Smart Listening. **`satellite`** picks one directly. With neither, the reply goes to the device that most recently sent a request (within 30 minutes).
- **`listen: false`** plays the reply without listening afterwards.
- If no device matches, the action fails, so the agent can fall back to an announcement.
- If a reply is still playing on the device, the late reply waits for it to finish (up to 30 seconds).

Keep announcements (Smart Announcements, doorbells, automations) for anything that isn't a reply to someone who just spoke.

## Privacy

Smart Listening changes what your devices send off the device:
- **Every unmuted device transcribes all the speech it hears**, not just requests. Transcripts come from your speech-to-text engine: use a local one if that matters to you, and mute devices in rooms where you do not want this
- **Transcripts that contain the name**, and speech shortly after a reply, go to the classifier. With self-hosted Clef or a local model they stay on your network; with Clef on Cloudflare, Jev or a cloud endpoint they do not
- **Ignored speech is not stored** in Home Assistant: no reply and no chat history
- **The decision log stores transcripts** of everything judged. It is off by default; delete `config/smart_listening/decisions.jsonl` when you have finished tuning

## Troubleshooting

### Nothing answers
- Is the **Smart Listening** switch on? It turns off after every firmware install
- Is the device's **Assistant** set to the pipeline that uses the Smart Listening agent? If the pipeline was renamed, re-select it
- Turn on the decision log and speak. No new line means the request never reached Smart Listening (check the pipeline); a line with `"answer": false` shows how it was judged

### A timer request went to the agent instead
Read the decision log line: the `timer` field shows the classifier's choice (`action`), its score (`p`) and any `error` (for example "no duration"). Lower the timer threshold a little if real timer commands score just below it, or say the duration in plain numbers.

### The assistant says it isn't available
The main agent and the backup (if any) both failed. Check **Settings → Repairs**, and the `agent_error` and `backup_error` fields in the decision log. A missing agent usually means its integration failed to load: for MCP Assist, check that the server it connects to is running.

### The name is missing from transcripts
Speech detection can clip the first word, so "Nova, what time is it?" arrives as "what time is it?". Use a wake word model for the name: it then supplies the name as a hint. If your speech-to-text engine misspells the name in the same way each time, add the misspelling as an extra name.

### It answers the TV
Read the decision log for those lines. If the classifier scored them above the request threshold, raise it. If they have a `wake_hint`, raise the wake word threshold.

### Button requests are being judged
They should not be: button requests pass straight through. If they are judged, the device's run flag is stuck. Reboot the device, and please open an issue with the decision log lines.

### Turning it off
Switch **Smart Listening** off on a device for the stock wake word behaviour. To remove it entirely, remove the package from the device YAML, reinstall the firmware, and set the device's assistant back to your usual pipeline.

## Changes vs upstream

This fork is not a plain mirror. Everything below is this repo's own work on top of upstream 0.6.3.

**Voice PE firmware package (`esphome/smart-listening.yaml`):**

- LED phase assignments use the stock `${voice_assist_*_phase_id}` substitution literals instead of raw ints — the stock `control_leds` script compares against those literals, so upstream's raw ints silently match no LED branch
- The Smart Listening wake-word branch sets the "waiting" phase so the ring slow-spins as confirmation the device is listening (set unconditionally: VAD starts the run before the wake word is confirmed, so a guarded set is often skipped)
- No `on_intent_start` ducking — upstream's 255 dB duck of the announcement stream silences the assistant reply; stock firmware defines no ducking at all

**Satellite1 support (`esphome/smart-listening-sat1.yaml`):** a Satellite1 variant of the package that swaps `center_button` for `btn_action`, shims the Voice PE stock internals the lambdas reference (`color_changed`, `group_volume_changed`, an always-off `disable_buttons`; `init_in_progress` already exists on Sat1), and drops the `hey_mycroft` cutoff line (Sat1 ships only `okay_nabu`/`hey_jarvis`).

**Vendored integration (`custom_components/smart_listening`):** vendored from upstream 0.6.3 and **versioned independently** — this fork's releases start at `0.7.0` and follow their own decisions, not upstream's version numbers. Its one behavioral change vs upstream: **the name said on its own is ignored, exactly like ignored side talk** — upstream answers "Hi, how can I help?" and opens the microphone. That greeting also misfired after commands handled by the local agent (the "prefer local commands" case), since such runs never reach Smart Listening and upstream read them as "name heard, no speech".

## Development

The repo holds the ESPHome firmware packages, the vendored integration, and the docs pages (`docs/`).

When upstream's `esphome/smart-listening.yaml` changes, diff it against the previous upstream version and carry the changes into both `esphome/smart-listening.yaml` and `esphome/smart-listening-sat1.yaml` (the sat1 file's header lists its own device-specific deltas). Do the same for `custom_components/smart_listening` when pulling upstream integration changes, keeping the fork change listed under [Changes vs upstream](#changes-vs-upstream).

Tests use Home Assistant's own helpers:

```bash
python -m venv .venv && . .venv/bin/activate
pip install homeassistant hassil gazetteer-matcher pytest pytest-asyncio
pytest tests
```

## License

This project is licensed under the MIT License - see the LICENSE file for details.

## Support

- **Issues (firmware packages, Satellite1 support, the vendored integration)**: [GitHub Issues](https://github.com/jarneson33/smart-listening/issues)
- **Upstream project**: [mike-nott/smart-listening](https://github.com/mike-nott/smart-listening) — its issue tracker is for the original project, not this fork's changes
- **Home Assistant Community**: [Community Forum](https://community.home-assistant.io/)
