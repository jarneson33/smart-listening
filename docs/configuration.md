# Configuration

← Back to the [Smart Listening README](../README.md)

Open **Smart Listening → Configure** on the agent to change any setting. Changes apply straight away, without a restart.

| Setting | Default | What it does |
| --- | --- | --- |
| Conversation agent | | The agent that answers accepted requests |
| Backup conversation agent | None | Answers when the main agent is missing, fails, times out or reports a server error |
| Agent timeout | 60 s | How long an agent may take to answer before it counts as failed |
| Handle Voice PE timers | On | Timer commands are handled by Smart Listening on the device that heard them (see [Timers](../README.md#timers)) |
| Timer threshold | 0.6 | How sure the classifier must be that a request is a timer command |
| Assistant names | | Names the assistant answers to, comma separated |
| Classifier | Clef | How speech containing the name is judged. See [Classifiers](classifiers.md) |
| Request threshold | Clef 0.5, Jev 0.7, others 0.8 | How sure the classifier must be that speech containing the name is a request |
| Request threshold when the wake word was heard | 0.6 | Used instead when the device's wake word model also heard the name |
| Follow-up threshold | 0.8 | How sure the classifier must be that speech after a reply continues the conversation |
| Keep listening after every answer | On | The device listens again straight after each answer; what it hears is judged as a follow-up. Off: only when the agent asks a question |
| Name pause | 0 ms (off) | When the name is said on its own, the device ends the utterance after this much silence instead of waiting for Home Assistant's end-of-speech detection. Needs the Smart Listening firmware package with the "Name pause" number; sent to every device that uses this assistant |
| Follow-up window | 20 s | How long after a reply speech without the name is checked as a follow-up. 0 turns follow-ups off |
| Decision log | Off | Writes every decision and its transcript to `config/smart_listening/decisions.jsonl` |

## Tuning the thresholds

- **It answers things it should not**: raise the request threshold, or the wake word threshold if the decision log shows a `wake_hint` on those lines
- **It misses requests**: lower the request threshold a little, and check the transcripts: a request that never contains the name cannot be answered
- **Follow-ups are missed or picked up wrongly**: adjust the follow-up threshold, or shorten the window

Turn on the decision log while tuning. Each line holds the transcript, the name match, the classifier's scores and the decision.
