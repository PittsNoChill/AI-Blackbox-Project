# Tests you can repeat yourself

Back to the [README](../README.md). You need Python 3.10 or later. Nothing has to be installed with pip. Run the commands in this folder; on Linux, type `python3` instead of `python`.

## Memory: 470 questions

Does the gate send what a question needs? No AI model is used, so you don't need a graphics card.

1. Download `longmemeval_s_cleaned.json` (277 MB) from [LongMemEval](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned). It's a public test made by others.
   Our copy has the SHA-256 `d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`.
2. Start with a tenth of it, or run everything:

```bash
python memory_470.py longmemeval_s_cleaned.json --every 10      # 47 questions, a few minutes
python memory_470.py longmemeval_s_cleaned.json                 # all 470, about an hour
```

At the end it compares each question with [our published result](../results/longmemeval_470.csv). We ran this script ourselves on 2026-12-19: 407 of 470, and the same
result on every question. It shows 2,267 tokens on average, for the question itself. Our results page says 2,242, the average over the last 21 messages of each chat. `--profile stage7_v5` tests another version of the gate, and `--part 1/4` splits the work over
several windows. Stop it whenever you like: it goes on where it was.

**What counts as sent:** a message that holds the answer is in the text for the model, either word for word or shortened with every word of the answer still in it. It doesn't show whether a model would
answer correctly. `stage7_v6` and later were designed with the help of these questions, so their results may be flattering.

## Coding: one session, both ways

The same 30 messages go to the same model twice: once with the whole conversation every time, and once through the gate. The project is made up, an inventory and crafting system in C#. On the way the user
sets a rule for the whole project, renames a class, corrects a number and reports bugs. Then 81 hidden tests run the code.

You need [Ollama](https://ollama.com) with a model, and the [.NET SDK](https://dotnet.microsoft.com/download).

```bash
python coding_session.py --check                  # no model, half a minute: does the test itself work?
python coding_session.py --model qwen4:latest     # both ways
python coding_session.py --show                   # the results side by side
```

- **The same for both:** the model, its settings, the instructions, the window (`--window`, 16,384 tokens unless you change it), and what happens to the code. Code that builds is kept, code that doesn't is
  refused, and the model hears which it was. It never sees the hidden tests or their results.
- **The window matters.** When the whole conversation no longer fits, Ollama leaves out the oldest part. That is the situation the gate is made for. With a window that holds everything, for example
  `--window 61440`, the difference will be smaller.
- **One run says little.** Use `--runs 3` or more.
- **No sandbox:** the code that the model writes is built and run as your own user.

This is the project behind [our long coding session](../RESULTS.md#long-coding-session-in-a-small-window). Those figures came from an older version of the gate and an older test program, which also kept code that
didn't build and told the model how many hidden tests passed. So expect other numbers. **No model has been run with this new program yet.**

| In this folder | What it is |
| --- | --- |
| `memory_470.py` | The memory test |
| `coding_session.py` | The coding test |
| `inventory_project/messages.json` | The 30 messages |
| `inventory_project/hidden/` | The hidden tests at five points: after messages 6, 11, 18, 23 and 30 |
| `inventory_project/reference/` | A correct solution, used only by `--check` |
| `inventory_project/rules.json` | What may no longer be in the code after the rule, the rename and the correction |

**Please [share your results](https://github.com/PittsNoChill/AI-Blackbox-Project/issues/new?template=test-results.yml),** good or bad, above all with other models and hardware. Paste what the test prints at the end.

Our main coding results come from a private project and can't be repeated by others. That is why this one is here.
