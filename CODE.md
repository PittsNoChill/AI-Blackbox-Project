# How the code is laid out

Standard Python only. Back to the [README](README.md).

## The steps

`gate.py` runs one message through these parts:

| Step | File |
| --- | --- |
| File the message: its kind, the facts in it, repeats, conflicts and corrections | `filing.py`, which builds on `analyzer.py` |
| Store it in SQLite. Replaced messages stay, marked as replaced | `blackbox.py` |
| Choose what to send: at most about 3,000 tokens in chat and 2,300 in coding | `selection.py` |
| Add project code, in coding mode | `live_coding.py`, `code_context.py` |
| Ask the model | `ollama_client.py` |

The text at the top of each file says how it works.

## Earlier versions of the gate

There is one version of the gate here, `stage7_v8`. The name is `GATE_VERSION` in `config.py` and goes into the logs.

The [results](RESULTS.md) also name earlier ones: `core`, `stage6_6_ec` and `stage7_v2` to `stage7_v7`. They were removed on 2026-12-19, because the current version used only small parts of them. Those parts are now in `filing.py`, `selection.py`
and `code_context.py`, and the gate sends exactly the same as before. To try an earlier version, get [the last state that had them all](https://github.com/PittsNoChill/AI-Blackbox-Project/tree/24366411c1f30f323543291d8e56d2362ce6cdbc) and change `GATE_PROFILE` in its `config.py`.

## Layout

| Files | Role |
| --- | --- |
| `main.py`, `gate.py`, `config.py`, `ollama_client.py` | Entry point, pipeline, settings, model client |
| `filing.py`, `analyzer.py` | How a message is filed |
| `selection.py` | What goes out with a message |
| `blackbox.py` | Storage |
| `lifecycle.py` | Record lifecycle: logging |
| `live_coding.py`, `code_context.py` | Coding mode and the code it sends to the model |
| `code_languages.py` | The [coding languages](README.md#coding-languages): instructions, checks and tests for each |
| `code_outline.py` | Shortens large files in the languages other than C# |
| `coding_workload/` | The empty C# project that coding mode starts from |
| `results/` | The public test, one line per question |
| `baseline.py`, `baseline/` | [Context files](baseline/README.md): general facts a new project can start with |
| `ui/` | The page in the browser: chat, coding, undo, save files, and what was sent. Also lets your own AI apps use the gate |
| `test_kit/` | Talk to the model, then compare what the gate kept with the whole conversation |
| `public_tests/` | The tests that anyone can repeat |
| `windows/` | The source files of ContextGate.exe, and the script that builds it |

## Tests

None of these calls a model, and all run from a fresh clone. The ones with the .NET SDK need internet the first time:

```bash
python3 test_kit/test_offline.py        # 21 checks, a few minutes on Windows
python3 live_coding_offline_test.py     # 18 checks, needs the .NET SDK
python3 public_tests/coding_session.py --check   # the public coding test itself, needs the .NET SDK
```

To see what the gate keeps of your own conversations, use [test_kit/](test_kit/README.md). To repeat our tests, use [public_tests/](public_tests/README.md).
The main coding tasks in the [results](RESULTS.md) come from a private project and are not in this repo.
