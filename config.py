from pathlib import Path

# Base directory of the project
PROJECT_ROOT = Path(__file__).resolve().parent

# Local Ollama server settings
OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_MODEL = "qwen4:latest"

# Generous timeout (in seconds) because a large model spanning graphics memory and RAM
# may need extra time on cold load and long generations.
REQUEST_TIMEOUT_SECONDS = 600

# Immutable append-only exchange log (JSON Lines format)
LOGS_DIR = PROJECT_ROOT / "logs"
EXCHANGE_LOG_FILE = LOGS_DIR / "exchanges.jsonl"

# Component C: Adaptive Blackbox persistent storage and RAM cache settings
DATA_DIR = PROJECT_ROOT / "data"
BLACKBOX_DB_FILE = DATA_DIR / "blackbox.db"
RAM_CACHE_MAX_RECORDS = 128

# Component B: Retrieval and Stage 3 redundancy/conflict thresholds
DEFAULT_TASK_ID = "default"
DEFAULT_RETRIEVAL_LIMIT = 5
SIMILARITY_REDUNDANCY_THRESHOLD = 0.65
CONFLICT_TOPIC_OVERLAP_THRESHOLD = 0.45
SUPERSESSION_TOPIC_OVERLAP_THRESHOLD = 0.40

# Component B: Stage 4 Adaptive Context Gate settings
REASONING_CONTEXT_TOKEN_BUDGET = 350
VERBATIM_CHAR_LIMIT = 220
SUMMARY_MAX_CHARS = 240
MIN_RELEVANCE_SCORE = 3.5

# Which version of the gate the program uses. Changing this line is the way back to an earlier one.
# "stage6_6_ec" = analyzer v1 and selection v1 over "core".
# "core"        = the first gate, without any of the later versions.
# "stage7_v2"   = the above plus the v2 analyzer, selection and change-only lifecycle logging.
# "stage7_v4"   = v2 plus coding memory: code dumps filed as references, decision items on coding turns.
# "stage7_v5"   = v4 plus follow-up turns: a short follow-up keeps the rules of the request it follows, and a
#                rejected attempt is shown once. Coding turns use this in v6 and v7 too.
# "stage7_v6"   = for chat: nothing is left out for not being recognized, and earlier turns stay in front of the model
#                until the window is full. Coding turns stay on v5. Sends the most text.
# "stage7_v7"   = v6 with about a quarter of its text, for chat: the last exchange plus what is strong enough. Coding turns stay
#                on v5.
# "stage7_v8"   = one version for chat and coding: v7's way of choosing for both. The current version.
GATE_PROFILE = "stage7_v8"

# Model call settings. Sent explicitly, so Ollama's own, often small, window doesn't apply unless you choose that.
MODEL_NUM_CTX = 8192
# The window the model keeps open for every message. One size, so the model server does not reload the model
# between messages. It does not make the gate send more. About 27 KB of graphics memory per token. With
# less memory, set it lower, for example to 8192.
MODEL_WINDOW = 61440              # 60k
# False sends no window at all: the model gets the size that is set in Ollama ("Default" on the page). The gate then
# still needs to know that size to fit its own text. The page asks Ollama for it; without the page, put it in MODEL_WINDOW.
MODEL_SEND_WINDOW = True
MODEL_NUM_PREDICT = 6144
MODEL_THINK = False
