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
SIMILARITY_REDUNDANCY_THRESHOLD = 0.65
CONFLICT_TOPIC_OVERLAP_THRESHOLD = 0.45
SUPERSESSION_TOPIC_OVERLAP_THRESHOLD = 0.40

# The version of the gate. It is written into the memory and the logs, so results can be told apart. The earlier versions are in the history
# of this repository, see CODE.md.
GATE_VERSION = "stage7_v9"

# The limit on the RAM the gate takes as a whole (hold.py), in megabytes. Not the model's window, and not what is sent per message.
GATE_HOLD_MB = 100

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
