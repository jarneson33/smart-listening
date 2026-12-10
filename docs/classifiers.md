# Classifiers

← Back to the [Smart Listening README](../README.md)

The classifier is only asked about speech that contains the name (or something close to it), and about speech inside the follow-up window. Everything else is ignored without a model call.

[Clef](https://huggingface.co/Cloudflare/clef) is Cloudflare's open-weight decision model (Apache 2.0), API-compatible with TypeSafe's Jev. You can run it yourself or use it on Cloudflare Workers AI. Both use the same model and the same request, so the same default threshold.

## Clef (self-hosted)

Download [`Cloudflare/clef`](https://huggingface.co/Cloudflare/clef) from Hugging Face and serve it with SGLang, as the model card describes; the server answers at `/v1/systemone`. The full model needs a large GPU (around 55 GB of weights in BF16); community quantised builds, such as NVFP4, need less. Enter the full decision endpoint, for example `http://192.168.1.20:30000/v1/systemone`, and the model name your server uses (`Cloudflare/clef` on SGLang). Typically 70 to 100 ms per decision on a local GPU, and nothing leaves your network.

## Clef on Cloudflare Workers AI

The same model, hosted by Cloudflare (`@cf/cloudflare/clef`), for when you do not have a GPU for it. You need your Cloudflare account ID and an API token with Workers AI permission. Choose `clef`, or `clef-flash` for the smaller, cheaper model. Cloudflare lists Clef at $0.24 per million input tokens with zero data retention. Its speed and scores on Workers AI have not been measured for Smart Listening yet; the threshold is the one measured on the self-hosted weights, and `clef-flash` may need its own.

Transcripts that contain the name, and speech inside the follow-up window, are sent to Cloudflare. If Workers AI cannot be reached, Smart Listening falls back to the name-only rule below.

## Decision model connection (Clef and Clef on Cloudflare)

The two Clef classifiers can take their connection from a registered Home Assistant decision model instead of a hand-entered endpoint. A decision model is an `ai_task` entity registered by an integration such as Local OpenAI LLM ("Add decision model"); it carries its own server, model and API key. In setup and in the options, after choosing the classifier type, pick "Use a registered decision model" and choose one from a dropdown that lists every registered entity, the same pattern as the target agent. Smart Listening then asks its questions through Home Assistant's own `ai_task.evaluate` service and connects nowhere itself.

This works because `ai_task.evaluate` speaks the same System One question vocabulary Clef uses (choice questions with instructions and criteria), so the measured Clef request shape — the "instructions" field, kind question first — carries over as is, along with that type's default thresholds (0.5 for requests, 0.8 for follow-ups). Jev and the OpenAI-compatible backend stay manual-only: `ai_task` rejects Jev's noul questions with criteria, and the OpenAI-compatible protocol is not what the evaluate service speaks.

The thresholds are not measured for a specific decision model yet; start from the Clef values and tune with the decision log on. Choosing "Enter the connection details manually" asks for the URL (and model or API key) again.

## Jev (TypeSafe, cloud)

TypeSafe's hosted System One model, for when you do not run a decision server yourself. You need an API key from TypeSafe. The model is pinned to `jev-1.14.0`, because `jev-latest` changes with each release and thresholds are tuned to one version. Around 150 to 180 ms per decision. Pricing is per input token (output is free), which comes to pennies a month for a household.

Transcripts that contain the name, and speech inside the follow-up window, are sent to TypeSafe. If Jev cannot be reached, Smart Listening falls back to the name-only rule below.

## OpenAI-compatible endpoint

Any chat completions API: Ollama, vLLM, LM Studio, or a cloud provider. Enter the base URL (for example `http://192.168.1.20:11434/v1`), the model name and, if needed, an API key. The model is asked for a JSON answer with a confidence score. This is slower than a dedicated decision model and its scores are less well calibrated, so expect to tune the thresholds.

## Name only

No model. Speech is answered when the name is among its first three words. There are no follow-ups. This is the simplest option, and it still ignores everything that does not start with the name.

## How the classifiers compare

Measured on 66 real transcripts from one home: 38 requests to the assistant, and 28 lines of side talk that mention the assistant by name ("did you ask Nova to set the timer?"). Speech without the name never reaches the classifier, so it is not in this set.

| Classifier | Threshold | Requests answered | Side talk answered |
| --- | --- | --- | --- |
| Jev `jev-1.14.0` | 0.7 | 37 of 38 | 1 of 28 |
| Jev `jev-1.14.0` | 0.6 | 38 of 38 | 2 of 28 |
| Clef (self-hosted, NVFP4 build) | 0.5 | 34 of 38 | 1 of 28 |

On follow-ups, Jev accepted all 7 genuine follow-ups and none of the 5 unrelated lines, at any threshold from 0.5 to 0.8.

Threshold defaults and tuning are covered in the [configuration reference](configuration.md#tuning-the-thresholds).
