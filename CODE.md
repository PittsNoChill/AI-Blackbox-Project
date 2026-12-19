# How the code is laid out

Standard Python only. Back to the [README](README.md).

## The steps

`gate.py` runs one message through these parts:

| Step | File |
| --- | --- |
| File the message, look for repeats, conflicts and corrections | `analyzer.py` and the analyzer of the chosen version |
| Store it in SQLite. Replaced messages stay, marked as replaced | `blackbox.py` |
| Choose what to send: at most about 3,000 tokens in chat and 2,300 in coding | `context_gate.py` and the selection of the chosen version |
| Add project code, in coding mode | `live_coding.py`, `stage6_6_code_context_v4.py` |
| Ask the model | `ollama_client.py` |

## Versions of the gate

`GATE_PROFILE` in `config.py` picks the analyzer, selection and lifecycle logging. Changing that line is the rollback.

| Profile | What it uses |
| --- | --- |
| `stage7_v8` (current) | `stage7_v8_one.py` over v7, for chat and coding: v7's way of choosing for both. House rules always go along, a question is searched with its own words, and code is left to the code part of the message |
| `stage7_v7` | `stage7_v7_light.py` over v6, for chat only: the last exchange, plus earlier messages that are strong enough, each sentence once, and a correction with whatever it corrects |
| `stage7_v6` | `stage7_v6_window.py` over v5, for chat only: keeps what it doesn't recognize, brings the messages around a hit along, and keeps earlier turns in front of the model |
| `stage7_v5` | `stage7_v5_followup.py` over v4: a short follow-up keeps the rules and the request it follows, and rejected code is shown on the next turn. Coding uses this in v6 and v7 too |
| `stage7_v4` | `stage7_v4_coding_memory.py` over v2, with `stage7_v3_selection.py` for ordinary chat |
| `stage7_v2` | `stage7_experimental_*.py` over the Stage 6.6 files |
| `stage6_6_ec` | `stage6_6_experimental_analyzer.py` and `stage6_6_experimental_selection.py` over `core` |
| `core` | `analyzer.py` and `context_gate.py` |

Each profile wraps the one below it, so the program needs the files named "experimental" too. Do not move or delete files by name alone.

## Layout

| Files | Role |
| --- | --- |
| `main.py`, `gate.py`, `config.py`, `ollama_client.py` | Entry point, pipeline, settings, model client |
| `analyzer.py`, `context_gate.py`, `blackbox.py` | Core analysis, selection and storage |
| `lifecycle.py` | Record lifecycle: logging |
| `live_coding.py`, `stage6_6_code_context_v4.py` | Coding mode and the code it sends to the model |
| `code_languages.py` | The [coding languages](README.md#coding-languages): instructions, checks and tests for each |
| `code_outline.py` | Shortens large files in the languages other than C# |
| `stage6_6_*`, `stage7_*` | Gate versions. Each wraps the one before it, so all of them are needed |
| `coding_workload/` | The empty C# project that coding mode starts from |
| `results/` | The public test, one line per question |
| `baseline.py`, `baseline/` | [Context files](baseline/README.md): general facts a new project can start with |
| `ui/` | The page in the browser: chat, coding, undo, save files, and what was sent. Also lets your own AI apps use the gate |
| `test_kit/` | Talk to the model, then compare what each memory kept |
| `public_tests/` | The tests that anyone can repeat |
| `windows/` | The source files of ContextGate.exe, and the script that builds it |
| `stage7_open_memory.py`, `stage7_v5_conflict_scope.py` | Experimental, used only by the test kit |

## Tests

None of these calls a model, and all run from a fresh clone. The ones with the .NET SDK need internet the first time:

```bash
python3 test_kit/test_offline.py        # 30 checks, a few minutes on Windows
python3 live_coding_offline_test.py     # 18 checks, needs the .NET SDK
python3 public_tests/coding_session.py --check   # the public coding test itself, needs the .NET SDK
```

The first one checks the version that is switched on by default. With `GATE_PROFILE` set to `stage7_v5`, four of its checks fail, because that version leaves more out.

To see what the gate keeps of your own conversations, use [test_kit/](test_kit/README.md). To repeat our tests, use [public_tests/](public_tests/README.md).
The main coding tasks in the [results](RESULTS.md) come from a private project and are not in this repo.
