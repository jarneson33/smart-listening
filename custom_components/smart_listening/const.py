"""Constants for the Smart Listening integration."""

from __future__ import annotations

DOMAIN = "smart_listening"

# Config entry options
CONF_TARGET_AGENT = "target_agent"
# Tried when the target agent is missing, raises, times out or reports a server failure.
CONF_BACKUP_AGENT = "backup_agent"

# Seconds an agent may take before it counts as failed.
CONF_AGENT_TIMEOUT = "agent_timeout"
CONF_NAMES = "assistant_names"
CONF_CLASSIFIER = "classifier"
CONF_CLASSIFIER_URL = "classifier_url"
CONF_CLASSIFIER_MODEL = "classifier_model"
CONF_CLASSIFIER_API_KEY = "classifier_api_key"
CONF_CLASSIFIER_ACCOUNT = "cloudflare_account_id"
# Registered decision model: an ai_task entity that can evaluate questions, registered by
# an integration such as Local OpenAI LLM. Its server, model and API key are inherited
# from that integration, so Smart Listening never connects anywhere itself.
CONF_CLASSIFIER_ENTITY = "classifier_entity"
# Self-hosted Clef: the request field that carries each question's text. New entries use
# the documented "instructions"; entries without this option (made before 0.2.0) keep
# "question", which their thresholds were tuned on. Clef scores the two differently.
CONF_CLEF_FIELD = "clef_question_field"
CONF_ADDRESS_THRESHOLD = "address_threshold"
CONF_WAKE_WORD_THRESHOLD = "wake_word_threshold"
CONF_FOLLOWUP_THRESHOLD = "followup_threshold"
CONF_FOLLOWUP_SECONDS = "followup_seconds"
CONF_DECISION_LOG = "decision_log"

# --- STT proxy (optional second gate in front of the Assist pipeline) --------------
CONF_STT_GATE = "stt_gate"
# assist_satellite entity ids whose speech this entry's proxy gates.
CONF_STT_DEVICES = "stt_devices"
# The speech-to-text entity that does the actual transcription.
CONF_STT_DELEGATE = "stt_delegate"
# Optional second engine, used when the delegate fails on a request.
CONF_STT_FALLBACK = "stt_fallback"
CONF_STT_MODE = "stt_mode"
# Shadow logs what the gate would have decided and passes everything on; enforce
# withholds the transcript of rejected speech, so nothing is answered or logged to
# the chat history (the pipeline raises stt-no-text-recognized on an empty result).
STT_MODE_SHADOW = "shadow"
STT_MODE_ENFORCE = "enforce"
STT_MODES = (STT_MODE_SHADOW, STT_MODE_ENFORCE)

# Classifier backends
CLASSIFIER_CLEF = "clef"
CLASSIFIER_JEV = "jev"
CLASSIFIER_OPENAI = "openai"
CLASSIFIER_AI_TASK = "ai_task"
CLASSIFIER_NAME_ONLY = "name_only"
# Clef on Cloudflare is not a separate choice: there is one Clef entry, and entering a
# Cloudflare account ID on it is what switches the backend to Workers AI.
CLASSIFIERS = [CLASSIFIER_CLEF, CLASSIFIER_JEV, CLASSIFIER_OPENAI, CLASSIFIER_AI_TASK, CLASSIFIER_NAME_ONLY]
# Shown as the agent's device model.
CLASSIFIER_DISPLAY_NAMES = {
    CLASSIFIER_CLEF: "Clef",
    CLASSIFIER_JEV: "Jev",
    CLASSIFIER_OPENAI: "OpenAI-compatible",
    CLASSIFIER_AI_TASK: "Decision model",
    CLASSIFIER_NAME_ONLY: "Name only",
}

# TypeSafe Jev (hosted System One API). The model is pinned to a version, as TypeSafe
# advises when thresholds are tuned: the jev-latest alias moves with each release.
JEV_URL = "https://api.typesafe.ai/v1/systemone"
JEV_MODEL = "jev-1.14.0"

# Clef on Cloudflare Workers AI (same System One request body, wrapped in Cloudflare's
# usual {"result": ...} reply). "clef" (27B) or "clef-flash" (9B). Entering a Cloudflare
# account ID on the Clef classifier builds this URL; the prefix marks the entry as the
# cloud-hosted one at runtime.
CLEF_CLOUD_BASE = "https://api.cloudflare.com/client/v4/accounts/"
CLEF_CLOUD_URL = CLEF_CLOUD_BASE + "{account}/ai/run/@cf/cloudflare/{model}"
CLEF_CLOUD_MODEL = "clef"
CLEF_CLOUD_MODELS = ("clef", "clef-flash")

# Defaults that differ by classifier (measured on the 2026-11-04 test set).
CLASSIFIER_DEFAULTS = {
    # Self-hosted Clef with the documented "instructions" field, kind question first:
    # 34/38 requests, 1/28 named side talk at 0.5 (NVFP4 build of Cloudflare/clef).
    # The same measured threshold applies to the same model on Cloudflare Workers AI.
    CLASSIFIER_CLEF: {"address_threshold": 0.5, CONF_CLEF_FIELD: "instructions"},
    CLASSIFIER_JEV: {"address_threshold": 0.7},
    # Sends the same request as self-hosted Clef with the documented "instructions" field
    # (kind question first), so it starts from that measured threshold. A threshold belongs
    # to the wording and the model behind it: re-measure when the decision entity's model
    # changes, and note that scores can shift slightly between transports.
    CLASSIFIER_AI_TASK: {"address_threshold": 0.5},
}

DEFAULTS = {
    CONF_BACKUP_AGENT: "",
    CONF_AGENT_TIMEOUT: 60,
    CONF_CLASSIFIER: CLASSIFIER_NAME_ONLY,
    CONF_CLASSIFIER_URL: "",
    CONF_CLASSIFIER_MODEL: "",
    CONF_CLASSIFIER_API_KEY: "",
    CONF_CLASSIFIER_ACCOUNT: "",
    CONF_CLASSIFIER_ENTITY: "",
    # Classifier probability that the speech is a request for the assistant.
    CONF_ADDRESS_THRESHOLD: 0.8,
    # Lower bar when the device's wake word model also heard the name.
    CONF_WAKE_WORD_THRESHOLD: 0.6,
    # Classifier probability that speech after a reply continues the conversation.
    CONF_FOLLOWUP_THRESHOLD: 0.8,
    # Speech this soon after a reply is checked as a possible follow-up (0 turns it off).
    CONF_FOLLOWUP_SECONDS: 20,
    # Write every decision, with its transcript, to LOG_FILE. Off by default: it records
    # what people in the house say. The STT gate writes the judging decisions; the agent
    # records only the late replies it was asked to speak.
    CONF_DECISION_LOG: False,
    # The STT proxy stays off; an entry that turns it on picks its satellites, the
    # transcription engine and the mode there.
    CONF_STT_GATE: False,
    CONF_STT_DEVICES: [],
    CONF_STT_DELEGATE: "",
    CONF_STT_FALLBACK: "",
    CONF_STT_MODE: STT_MODE_SHADOW,
}

CLASSIFIER_TIMEOUT = 30

# Spoken when neither the target agent nor the backup could answer an accepted request.
UNAVAILABLE_MESSAGE = "Sorry, {name} isn't available right now."
# Consecutive failures before a repair issue appears (a missing agent raises one at once).
AGENT_ISSUE_AFTER = 3
CLASSIFIER_ISSUE_AFTER = 3
# After Home Assistant starts, check that the target agent exists (agents load late).
STARTUP_CHECK_DELAY = 120

# Entities from the Voice PE firmware package, matched on the end of their unique id
# ("<mac>/0/<platform>/<entity name>"), so renamed entity ids keep working.
DEVICE_SWITCH = "/switch/Smart Listening"
DEVICE_RUN = "/binary_sensor/Smart Listening run"
DEVICE_WAKE_WORD = "/text_sensor/Smart Listening wake word"
DEVICE_THINKING = "/button/Smart Listening thinking"
# With the device switch off, a run flag older than this is treated as stale.
RUN_MAX_AGE = 30

# Fuzzy match score that counts as the assistant's name being said.
NAME_THRESHOLD = 0.75
# An invited run answers a restated request only when it is at least this many words,
# so one-word side talk ("Yeah.", "Both.") is still dropped like before.
ASK_BACK_MIN_WORDS = 2
# The classifier is only asked when the name score reaches this (or in the follow-up window).
NAME_ASK_THRESHOLD = 0.5
# Without a classifier (or when it fails), answer only when the name is in the first words.
NAME_ONLY_POSITION = 3
# Speech this similar to the last reply is the speaker being overheard.
ECHO_SIMILARITY = 0.6
# A run of at least this many words copied from the last reply (or the greeting) is the
# speaker heard back, wherever it is in the transcript, and is taken out before judging.
ECHO_MIN_WORDS = 4
# With the name at the start (or heard by the wake word model), only this long a copy counts.
ECHO_ADDRESSED_WORDS = 8
# What is left after the echo is taken out counts as nothing if it is only these.
ECHO_FILLERS = ("you", "today", "and", "so", "um", "uh", "mm", "hmm", "oh", "okay", "ok", "the", "a", "are")
# A wake word hint counts as the name opening the speech only if the wake word model
# heard the name this soon after the run started. A name heard later in a
# conversation is someone talking, or a false wake.
NAME_START_WINDOW = 1.5
# A wake word hint this long before the run started belongs to an earlier run.
HINT_BEFORE_RUN = 0.5

# smart_listening.reply: a late reply from an agent ("On it." now, the result later),
# played where the room's replies play and not through announcements.
SERVICE_REPLY = "reply"
# With no area or satellite, the Voice PE this agent last handled a request from, if this recent (s).
REPLY_RECENT = 1800
# Wait this long (s) for a reply still playing on the Voice PE to finish.
REPLY_WAIT = 30
# Only speech this soon after the reply can be its echo (replies on a speaker can be long).
ECHO_WINDOW = 60
# Open-mic follow-ups: when the agent asks to keep listening, Home Assistant reopens the
# microphone as soon as the reply ends. That run is judged as a follow-up if it starts
# within OPEN_MIC_GAP seconds of the reply ending, and within OPEN_MIC_WINDOW of the request.
OPEN_MIC_GAP = 4
OPEN_MIC_WINDOW = 180

# Short commands after the name that a classifier scores low but should always be answered.
SHORT_COMMANDS = (
    "stop", "cancel", "pause", "resume", "goodnight", "good night", "never mind",
    "nevermind", "quiet", "be quiet", "shut up", "louder", "quieter", "volume up",
    "volume down", "turn it up", "turn it down", "thanks", "thank you",
)

# Said in a follow-up (after a reply or the greeting), these end the conversation: no
# reply, and the microphone closes. They must end a sentence ("Stop." but not "Stop the music").
STOP_PHRASES = (
    "stop", "stop it", "stop talking", "stop listening", "shut up", "be quiet", "quiet please",
    "cancel", "never mind", "nevermind", "that's enough", "go away",
)

LOG_FILE = "smart_listening/decisions.jsonl"
LOG_MAX_BYTES = 20_000_000

# STT proxy timing. One transcription may take this long before the fallback engine
# (or an error) takes over.
STT_SPEECH_TIMEOUT = 30
# Audio kept in memory per request, for replaying to the fallback engine (~60 s of
# 16 kHz 16-bit mono). Beyond this the buffer stops growing and a failed primary
# cannot be replayed.
STT_BUFFER_MAX_BYTES = 2_000_000
# The delegate engine may load late (like agents); retry resolving it this often.
STT_RESOLVE_TRIES = 12
STT_RESOLVE_DELAY = 5
