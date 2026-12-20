# Results in full

The short version is in the [README](README.md#results). This page has every test, with the weak spots.

The tests look at four things: **accuracy** (hidden tests or answer checks that the model never sees), **input** (how much it has to
read), **output** (how much it writes) and **speed**. Unless noted, the baseline is the same model given the full history, meaning the
whole conversation. Bold marks the better result.

The tests ran from 2026-12-16 to 2026-12-18. "Local model" means **Qwen4 35B-A3B** (Q4_K_M, `qwen4:latest` in Ollama). It ran on one
16 GB graphics card (RTX 5060 Ti), with part of it in regular memory, and with its
thinking mode off unless noted. The gate was improved between tests, so each result names the version it measured.

> **Which version is which.** On 2026-12-18 ten bugs were fixed in the memory, coding mode and the page, and long chat messages that set a rule now
> also keep their other facts. Each section says whether it was measured before or after that. Coding prompts were the same after those
> fixes in `stage7_v5`, `stage7_v6` and `stage7_v7`, so the first section holds for those three. `stage7_v8` and the current version, `stage7_v9`, changed them, and have been
> run [with the local model only](#the-current-version-stage7_v9).
> Only the current version is in this repository now. [Where to find the earlier ones](CODE.md#earlier-versions-of-the-gate)

## The test computer

Everything measured with the local model ran on one home computer:

| Part | |
| --- | --- |
| Processor | AMD Ryzen 7 8700F, 8 cores, 16 threads |
| Memory | 64 GB |
| Graphics card | NVIDIA GeForce RTX 5060 Ti, 16 GB |
| Storage | 1 TB NVMe SSD |
| System | Ubuntu 26.04 LTS |
| Software | Ollama 0.40, Python 3.14, .NET 10 |

With a window of 60,000 tokens the model takes about 27 GB. About 13 GB of that is on the graphics card and the rest in regular memory, so a card with more memory will be faster.

## The Qwen4 settings

| Setting | Used in the tests | Recommended by Qwen with thinking off |
| --- | --- | --- |
| Model | Qwen4 35B-A3B, Q4_K_M, `qwen4:latest` in Ollama | |
| Thinking | off, unless noted | |
| Temperature | 1 | 0.7 |
| Top-p | 0.95 | 0.80 |
| Presence penalty | 0 | 1.5 |
| Top-k | 20 | |
| Min-p | 0 | |
| Repeat penalty | 1, which means none | |
| Longest reply | 6,144 tokens | |

- **The sampling settings are Ollama's defaults for this model.** The gate doesn't change them. Qwen's [model card](https://huggingface.co/Qwen/Qwen4-35B-A3B) recommends these values with thinking on, and the
  ones in the last column with thinking off. Those haven't been tested here, so they might change the results of the local model either way.
- **The context window** depends on the test. Full history always got a window large enough for everything, except in the small-window test, where not fitting is the point:

  | Test | Window with the gate | Window with full history |
  | --- | --- | --- |
  | Coding after 60,000 tokens | 61,440 | 94,208 to 106,496 |
  | Coding after 100,000 tokens | 102,400 | 147,456 to 159,744 |
  | Coding after 200,000 tokens | 204,800 | 278,528 to 290,816 |
  | 30-message coding session | 8,192 and 16,384 | 8,192 and 16,384 |

- **The program itself** uses a window of 61,440 tokens unless you choose another one on the page. [The choices](README.md#context-size)
- **Default and a size of your own were tried with Qwen4 35B** on 2026-12-19, in eleven short messages on the page, through the app connection and in coding mode. This shows that the setting works, not how good the answers are:

  | Choice on the page | Size the model really got | Answers |
  | --- | --- | --- |
  | Default, nothing set in Ollama | 4,096, picked by Ollama | 7 of 7 right, one of them code that built |
  | Default, Ollama set to 32,768 | 32,768 | 2 of 2 right |
  | Own size, 24k | 24,576 | 1 of 1 right |
  | 60k | 61,440 | 1 of 1 right |

## What the gate costs to run

The gate works on the processor and uses no graphics memory. Measured on 2026-12-20 with the current version (`stage7_v9`) and no model, on a Windows 11 computer with Python 3.13.
**Context setting:** the default window of 61,440 tokens, with up to 6,144 of them for the reply. Three chats from the
[470-question test](#ordinary-chat-the-470-question-public-test) went through it, one message at a time:

| Measure | Chat 1 | Chat 2 | Chat 3 |
| --- | --- | --- | --- |
| Messages, with the replies | 546 | 526 | 496 |
| Time per prompt, first 20 | 115 ms | 119 ms | 118 ms |
| Time per prompt, last 20 | 168 ms | 165 ms | 152 ms |
| Slowest prompt | 335 ms | 385 ms | 327 ms |
| Memory of the program, at the end | 52 MB | 57 MB | 60 MB |
| Database on disk | 3.4 MB | 3.4 MB | 3.2 MB |

- **It slows down only a little in a long chat:** 34 to 53 ms more per prompt after about 500 messages.
- **The gate stays under its own limit of 100 MB** in these chats, so it let nothing go. Larger memories can reach it; raise it under Settings then. `stage7_v8` had no limit and took 47 to 60 MB here.
- **The context setting doesn't change these costs.** The same chats with windows of 102,400 and 204,800 tokens sent the same amount of text, about 2,600 to 3,200 tokens per prompt by the end and 4,184 at most. Time (113 to
  178 ms), memory and disk stayed the same too.
- **The context setting does matter for the model,** because a larger window takes room on the graphics card. Qwen4 35B on the [test computer](#the-test-computer), in the coding tests through the gate:

  | Window | Share of the model on the graphics card | Writing speed |
  | --- | --- | --- |
  | 61,440 tokens | 47% | 52.7 tokens a second |
  | 102,400 tokens | 44% | 49.7 tokens a second |
  | 204,800 tokens | 37% | 44.9 tokens a second |

- **Next to the model it is small.** An answer from the local model took 35 to 70 seconds on average in the coding tests with long conversations.
- **The chats ran one after another in the same program,** so the memory of chats 2 and 3 includes what was left from the ones before.
- **Not included:** the page in the browser, the log of what was sent, and building C# in coding mode. There is no baseline, because sending the whole conversation needs no such step.

## The current version: `stage7_v9`

`stage7_v9` replaced `stage7_v8` on 2026-12-20. What is different:

- **When everything that matches is short,** up to about 1,500 tokens together, nothing is left out. Before, weak matches were always dropped.
- **Related words count, in chat only.** "Older" finds "old", "hike" finds "trail", and "10 days ago" finds what was said on that day.
- **Only the best of the AI's own replies is sent, and whole.** Before, several went out, cut to 400 characters.
- **In coding, the files your message is about get the room first.** Others follow as an outline or by name.
- **Rules go out only when you ask for it,** see [your rules](README.md#your-rules). `stage7_v8` looked for rules in the messages and always sent those.

**What is sent, 470 public questions, no model:**

| Memory | Measure | `stage7_v8` (baseline) | `stage7_v9` (current) |
| --- | --- | --- | --- |
| Full, about 490 messages | Everything needed was sent | 407 of 470 | **429 of 470** |
| | Tokens per question | **2,267** | 2,385 |
| Small, about 20 messages | Everything needed was sent | 412 of 470 | **446 of 470** |
| | Tokens per question | **1,294** | 1,738 |

**Coding with the local model,** the five tasks after 100,000 tokens, three runs each:

| Measure | `stage7_v8` (baseline), two series | `stage7_v9` (current) |
| --- | --- | --- |
| **Accuracy:** hidden tests passed | 65 and 48 of 105 | 67 of 105 (64%) |
| **Input:** tokens per task | 7,459 | **7,038** |
| **Output:** tokens per task | 1,319 and **1,098** | 1,263 |
| **Speed:** average time per task | 40 s and **35 s** | 38 s |

- **This doesn't show better coding.** Sets through the gate have passed 45 to 68 of 105 by chance alone, and 67 is inside that.

**Chat with the local model.** 60 of the 470 questions, drawn by chance, one answer each:

| Measure | `stage7_v9` |
| --- | --- |
| Everything needed was sent | 57 of 60 |
| **Accuracy:** answered right | 50 of 60 |

- **There is no baseline.** `stage7_v8` never answered these questions, and the whole conversation, about 127,000 tokens, doesn't fit the window of 61,440.
- **Claude scored the answers,** by reading each one next to the test's own answer.
- **Most mistakes are the model's:** it got 7 of the 57 wrong although everything was there, for example by counting wrong. It also isn't told today's date, so "10 days ago" can fail even when the right message arrives.
- **Opus and Gemini haven't been run with this version.**

<details>
<summary><b>Every coding run</b></summary>

Hidden tests passed. A 0 means there was no working code or no readable file.

| Setup | S1, of 8 | M1, of 8 | M2, of 6 | L1, of 7 | L2, of 6 | Total, of 35 |
| --- | --- | --- | --- | --- | --- | --- |
| Local, `stage7_v9`, run 1 | 8 | 8 | 0 | 3 | 5 | 24 |
| Local, `stage7_v9`, run 2 | 6 | 8 | 0 | 0 | 4 | 18 |
| Local, `stage7_v9`, run 3 | 6 | 8 | 4 | 3 | 4 | 25 |

</details>

## Three models through the gate

Five tasks from a C# game project, each asked after a conversation of about 100,000 tokens, with 35 hidden tests per set of five. Every model got the same
text, picked by the gate after the latest fixes.

| Measure | Claude Opus 5.5 | Gemini Helium | Qwen4 35B, local |
| --- | --- | --- | --- |
| **Accuracy:** hidden tests passed, with the gate | **35 of 35** (100%) | **34 of 35** (97%)* | 113 of 210 (54%) |
| The same, full history (baseline) | 35 of 35 | not run | 13 of 35 (37%) |
| Sets of five tasks run with the gate | 1 | 1 | 6 |
| Questions about earlier rules answered right, in chat | 4 of 4 | 4 of 4 | 3 of 4 |
| Earlier rules broken, of those that could be judged | 0 of 16 | 1 of 16 | about half |
| **Input:** tokens per task | 49,274, input and output together <b>\*\*</b> | 8,353 | 8,074 |
| **Output:** tokens per task | in the figure above <b>\*\*</b> | 7,870, with thinking | 1,305, no thinking |
| **Speed:** average time per task | 34 s <b>\*\*</b> | 44 s | 42 s |

\* With the gate's two instruction messages joined into one. **As the [page in the browser](ui/README.md) sends them, Gemini scored 0 of 35:** it loses the first of the
two, which says how to mark a file, so none of its code could be used. This isn't fixed in the page yet. It affects coding only, since chat
sends one such message.

<b>\*\*</b> **Opus ran as an agent in Claude's app,** which gives one total per task: what it read, its thinking and what it wrote. About 35,000 of those tokens are the agent's own overhead, such as its instructions and opening the
prompt file, and its time includes that work too. So the figures are real, but can't be set against the other two columns. They can be compared with Opus itself: with the full conversation of 100,000 tokens it
used 240,115 per task, [counted the same way](#long-conversations-on-real-project-code). That is 4.9 times as many.

How to read it:

- **What the gate sends is enough.** Two strong models from different companies got nearly everything right from about 8,000 tokens, in place of a conversation of
  100,000.
- **Gemini's one miss** was half of a rule that was in its prompt. It missed the same half in both of its runs.
- **The local model varies a lot.** The same prompts gave 45 of 105 in one series of three runs and 68 of 105 in the next.
- **The latest fixes made no clear difference to it.** Without them it passed 67 and 68 of 105, together 135 of 210. Most of the gap to 113 is on two tasks whose
  prompts are the same either way, so that part is chance.
- **What's left is mostly the local model.** Over 90 saved answers it lost 250 of 630 tests: 91 to replies without working code, and 60 to the same
  four tests, which it failed in every answer that did build. In those four, one part of a rule that was in the prompt didn't get built.

Gemini Helium was used through Google's API on the free tier, with thinking on High. Opus ran in Claude's own app on a
Windows PC: the gate made the prompts, and a fresh Opus agent answered each one. The
four chat questions went out as `stage7_v6` picks them. The local model also got 3 of 4 on `stage7_v7`, and 0 of 4 on `stage7_v5`.

<details>
<summary><b>Every run</b></summary>

Hidden tests passed. `*` means there was no working code.

| Setup | S1, of 8 | M1, of 8 | M2, of 6 | L1, of 7 | L2, of 6 | Total, of 35 |
| --- | --- | --- | --- | --- | --- | --- |
| Opus, gate | 8 | 8 | 6 | 7 | 6 | 35 |
| Gemini Helium, gate, messages joined | 8 | 8 | 6 | 7 | 5 | 34 |
| Gemini Helium, gate, as the page sends it | 0* | 0* | 0* | 0* | 0* | 0 |
| The same replies, with the missing file line added by hand | 8 | 8 | 6 | 7 | 5 | 34 |
| Local, gate, run 1 | 7 | 0* | 3 | 4 | 2 | 16 |
| Local, gate, run 2 | 6 | 0* | 5 | 0* | 1 | 12 |
| Local, gate, run 3 | 6 | 7 | 0* | 4 | 0* | 17 |
| Local, gate, run 4 | 7 | 8 | 5 | 4 | 2 | 26 |
| Local, gate, run 5 | 7 | 7 | 2 | 3 | 2 | 21 |
| Local, gate, run 6 | 7 | 6 | 0* | 4 | 4 | 21 |
| Local, gate without the latest fixes, run 1 | 8 | 8 | 4 | 3 | 2 | 25 |
| Local, gate without the latest fixes, run 2 | 6 | 8 | 0* | 4 | 3 | 21 |
| Local, gate without the latest fixes, run 3 | 6 | 8 | 5 | 3 | 0* | 22 |

| Local model, average per task | Runs 1 to 3 | Runs 4 to 6 | Without the latest fixes |
| --- | --- | --- | --- |
| Input tokens | 8,073 | 8,075 | 8,062 |
| Output tokens | 1,628 | 982 | 1,285 |
| Time | 48 s | 35 s | 40 s |
| Slowest reply | 157 s | 49 s | 98 s |

The other three runs without the latest fixes, and the full history, are the 100k rows in the next section.

</details>

## One version for chat and coding

Until `stage7_v8`, chat and coding picked their messages in different ways, and a question asked in a coding project got the older one. `stage7_v8` uses the same way for
both. It also always sends your house rules (`stage7_v9` [no longer does](#the-current-version-stage7_v9)), no longer takes pasted code for corrections, and accepts a whole file that the model sent without its file line.

**What is sent, checked without a model:**

| Measure | `stage7_v7` (baseline) | `stage7_v8` |
| --- | --- | --- |
| **Rule sentences sent, four questions in a coding project** | 3 of 29 | **29 of 29** |
| Text in such a question, tokens, estimated | **4,593** | 7,370 |
| Rule sentences sent, five coding tasks after 100,000 tokens | 32 of 32 | 32 of 32 |
| House rules sent in those tasks | 16 of 20 | **20 of 20** |
| House rules sent with 15 short follow-ups | 50 of 60 | **60 of 60** |
| Text in a short follow-up, tokens, estimated | 6,976 | **4,640** |
| Corrections typed next to pasted code, handled right | 12 of 24 | **24 of 24** |
| Messages wrongly taken for corrections, of 528 | 17 | **2** |
| Saved replies without a file line that can now be used | 0 of 14 | **12 of 14** |

**Coding with the local model,** the five tasks after 100,000 tokens, three runs each. The baseline is runs 4 to 6 from the first section:

| Measure | `stage7_v7` (baseline) | `stage7_v8` |
| --- | --- | --- |
| **Accuracy:** hidden tests passed | **68 of 105** (65%) | 65 of 105 (62%) |
| Replies that didn't build or had no code | **1 of 15** | 2 of 15 |
| **Input:** tokens per task | 8,075 | **7,459** |
| **Output:** tokens per task | **982** | 1,319 |
| **Speed:** average time per task | **35 s** | 40 s |

- **Coding is neither better nor worse, as far as three runs show.** Earlier sets through the gate passed 45 to 68 of 105.
- **The gain is in what reaches the model,** most of all for questions about a coding project. Whether the answers get better wasn't tested.

<details>
<summary><b>Every run</b></summary>

Hidden tests passed. `*` means the code didn't build.

| Setup | S1, of 8 | M1, of 8 | M2, of 6 | L1, of 7 | L2, of 6 | Total, of 35 |
| --- | --- | --- | --- | --- | --- | --- |
| Local, `stage7_v8`, run 1 | 6 | 8 | 3 | 4 | 3 | 24 |
| Local, `stage7_v8`, run 2 | 8 | 7 | 4 | 3 | 3 | 25 |
| Local, `stage7_v8`, run 3 | 6 | 8 | 0* | 0* | 2 | 16 |

</details>

## Long conversations on real project code

The largest test, with three lengths and full history next to the gate: `stage7_v5` with its fixed 60k window, before the latest fixes. Five tasks from a C# game project, each asked after a conversation of
three lengths, with 35 hidden tests per set of five. The local model ran three times
with the gate and once with the full history. Opus ran once each way. For the two longer lengths, the gate's own window was also set to 100k and 200k.

**Local model**

| Conversation | Hidden tests passed: full history (baseline) | Hidden tests passed: gate | Input tokens per task: full history / gate | Time per task: full history / gate |
| --- | --- | --- | --- | --- |
| 60k | 21 of 35 (60%) | **66 of 105 (63%)** | 76,476 / **7,953** | 173 s / **50 s** |
| 100k | 13 of 35 (37%) | **67 of 105 (64%)** | 120,922 / **8,062** | 262 s / **45 s** |
| 200k | 21 of 35 (60%) | **66 of 105 (63%)** | 229,576 / **10,011** | 692 s / **70 s** |
| All | 55 of 105 (52%) | **199 of 315 (63%)** | | |

**Claude Opus 5.5**

| Conversation | Hidden tests passed: full history (baseline) | Hidden tests passed: gate | Tokens per task: full history / gate | Saving |
| --- | --- | --- | --- | --- |
| 60k | 35 of 35 | 35 of 35 | 165,526 / **49,553** | 3.3 times fewer |
| 100k | 35 of 35 | 35 of 35 | 240,115 / **50,051** | 4.8 times fewer |
| 200k | 35 of 35 | 35 of 35 | 425,220 / **52,523** | 8.1 times fewer |

A longer conversation cost the gate nothing: it scored the same at 200k as at 60k. The Opus tokens include the agent's own overhead, so don't
compare them with the local model's.

<details>
<summary><b>More measures, and every run</b></summary>

| Local model, average per task | 60k: full / gate | 100k: full / gate | 200k: full / gate |
| --- | --- | --- | --- |
| Output tokens | 1,336 / 1,906 | 510 / 1,417 | 3,181 / 2,050 |
| Slowest reply | 206 s / 130 s | 285 s / 80 s | 798 s / 166 s |
| Time spent reading | 138 s / 13 s | 244 s / 14 s | 594 s / 22 s |
| Writing speed, tokens a second | 44.8 / 52.7 | 38.2 / 49.7 | 33.4 / 44.9 |

Hidden tests passed. `*` means the code didn't compile.

| Conversation | Setup | S1, of 8 | M1, of 8 | M2, of 6 | L1, of 7 | L2, of 6 | Total, of 35 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 60k | Local, gate, run 1 | 7 | 7 | 4 | 2 | 4 | 24 |
| 60k | Local, gate, run 2 | 7 | 8 | 3 | 4 | 3 | 25 |
| 60k | Local, gate, run 3 | 6 | 7 | 0* | 0 | 4 | 17 |
| 60k | Local, full history | 7 | 7 | 0* | 4 | 3 | 21 |
| 100k | Local, gate, run 1 | 7 | 5 | 3 | 3 | 3 | 21 |
| 100k | Local, gate, run 2 | 6 | 8 | 5 | 4 | 0* | 23 |
| 100k | Local, gate, run 3 | 6 | 8 | 5 | 2 | 2 | 23 |
| 100k | Local, full history | 0 | 8 | 5 | 0 | 0 | 13 |
| 200k | Local, gate, run 1 | 7 | 8 | 0* | 3 | 3 | 21 |
| 200k | Local, gate, run 2 | 6 | 8 | 6 | 4 | 4 | 28 |
| 200k | Local, gate, run 3 | 7 | 7 | 0 | 0 | 3 | 17 |
| 200k | Local, full history | 7 | 7 | 0 | 3 | 4 | 21 |
| All | Opus, gate and full history | 8 | 8 | 6 | 7 | 6 | 35 |

</details>

How to read it:

- **"At least as good" is safe to say for the local model, "better" isn't yet.** Its single runs range from 17 to 28 of 35, and full history had one
  run per length.
- **What's left is mostly the local model.** Opus passed everything from the same gate prompts. The local model broke 49 of the 114 earlier rules
  that could be judged with the gate (43%), and 10 of 29 with full history (34%). Opus broke none.
- **The larger windows were never filled.** The gate sent about 12,000 tokens at most, so this doesn't show a benefit from a larger window.
- **The 100k and 200k conversations** were stretched with messages from the other tasks, not with new work.

## Earlier test on real project code

Six tasks from a C# game project (two small, two medium, two large), each after about 4,000, 20,000 and 60,000 tokens of history. That makes 18 runs
per column. Full history got a window large enough to fit everything. Version `stage7_v4`.

| Measure | Local model, full history (baseline) | Local model, gate | Claude Opus 5.5, full history (baseline) | Claude Opus 5.5, gate |
| --- | --- | --- | --- | --- |
| **Accuracy:** hidden tests passed | 58 of 120 | **79 of 120** | 116 of 120 | **120 of 120** |
| Runs where the project still built | 14 of 18 | **15 of 18** | 18 of 18 | 18 of 18 |
| Existing tests still passing | 140 of 180 | **150 of 180** | 180 of 180 | 180 of 180 |
| **Input:** text sent, characters | 2,614,376 | **426,601** | 2,614,376 | **426,601** |
| Input tokens | 714,235 | **115,339** | about 1,260,000 | **about 250,000** |
| Largest context window needed | 106,496 | **16,384** | not recorded | not recorded |
| **Output:** tokens written | **22,804** | 27,091 | 108,520 | **103,854** |
| **Speed:** total time | 1,793 s | **698 s** | 918 s | **872 s** |
| Average time per task | 100 s | **39 s** | 51 s | **48 s** |

For the local model, that is 84% less to read and 61% less waiting, with 21 more tests passed. Opus ran as an agent in Claude's app, so
compare its times and tokens only with each other. Its input tokens are estimates with the agent's own overhead taken out, and its
output includes thinking. The gate's times leave out loading the old conversation into its memory, 79 seconds over all 18 local runs. In
normal use that happens bit by bit, as you talk.

**By length of history** (6 runs each; full history / gate):

| History | Local: hidden tests, of 40 | Local: input tokens | Local: total time | Opus: hidden tests, of 40 |
| --- | --- | --- | --- | --- |
| About 4,000 tokens | 15 / **29** | 80,760 / **33,336** | 266 s / **209 s** | 36 / **40** |
| About 20,000 tokens | **28** / 22 | 185,069 / **39,950** | 523 s / **186 s** | 40 / 40 |
| About 60,000 tokens | 15 / **28** | 448,406 / **42,053** | 1,005 s / **304 s** | 40 / 40 |

With full history, the input grows with the conversation. Through the gate it stays nearly flat. The gate scored lower at the
middle length. There is one run per task and length, and single runs of the local model vary a lot.

<details>
<summary><b>All 18 runs</b> (full history / gate)</summary>

| Task, history | Local: hidden tests | Local: input tokens | Local: output tokens | Local: seconds | Opus: hidden tests |
| --- | --- | --- | --- | --- | --- |
| S1, 4k | 7 / 4 of 8 | 9,080 / 4,720 | 245 / 484 | 24 / 21 | 8 / 8 of 8 |
| S1, 20k | 7 / 7 of 8 | 25,758 / 6,424 | 675 / 738 | 62 / 29 | 8 / 8 of 8 |
| S1, 60k | 0 / 8 of 8 | 69,918 / 7,440 | 865 / 2,858 | 148 / 65 | 8 / 8 of 8 |
| S2, 4k | 0 / 6 of 6 | 4,833 / 1,134 | 988 / 788 | 30 / 21 | 6 / 6 of 6 |
| S2, 20k | 6 / 6 of 6 | 22,169 / 1,590 | 732 / 831 | 54 / 16 | 6 / 6 of 6 |
| S2, 60k | 5 / 6 of 6 | 66,024 / 2,290 | 623 / 779 | 135 / 23 | 6 / 6 of 6 |
| M1, 4k | 6 / 6 of 7 | 12,613 / 4,449 | 305 / 614 | 30 / 23 | 7 / 7 of 7 |
| M1, 20k | 6 / 6 of 7 | 30,022 / 6,622 | 548 / 393 | 64 / 22 | 7 / 7 of 7 |
| M1, 60k | 6 / 7 of 7 | 74,533 / 6,814 | 584 / 522 | 150 / 20 | 7 / 7 of 7 |
| M2, 4k | 0 / 6 of 6 | 18,677 / 9,316 | 1,667 / 1,329 | 69 / 43 | 6 / 6 of 6 |
| M2, 20k | 0 / 0 of 6 | 36,288 / 9,396 | 1,283 / 1,687 | 92 / 44 | 6 / 6 of 6 |
| M2, 60k | 0 / 0 of 6 | 79,861 / 9,356 | 1,193 / 6,144 | 178 / 121 | 6 / 6 of 6 |
| L1, 4k | 0 / 3 of 7 | 17,729 / 4,319 | 96 / 1,051 | 36 / 30 | 7 / 7 of 7 |
| L1, 20k | 4 / 3 of 7 | 35,369 / 6,565 | 1,384 / 1,441 | 89 / 41 | 7 / 7 of 7 |
| L1, 60k | 0 / 4 of 7 | 79,151 / 6,663 | 2,178 / 1,202 | 198 / 30 | 7 / 7 of 7 |
| L2, 4k | 2 / 4 of 6 | 17,828 / 9,398 | 2,267 / 3,273 | 76 / 70 | 2 / 6 of 6 |
| L2, 20k | 5 / 0 of 6 | 35,463 / 9,353 | 5,091 / 1,224 | 162 / 34 | 6 / 6 of 6 |
| L2, 60k | 4 / 3 of 6 | 78,919 / 9,490 | 2,080 / 1,733 | 194 / 44 | 6 / 6 of 6 |

S, M and L are the small, medium and large tasks. A 0 usually means the code didn't compile or the reply had no usable code.

</details>

**Corrected scoring.** The first scoring counted code that didn't compile as breaking every rule, and some tests were too strict. A
second scoring fixed both. It covers five of the tasks at the two longer lengths, 10 runs per column:

| Measure | Local, full history (baseline) | Local, gate | Opus, full history (baseline) | Opus, gate |
| --- | --- | --- | --- | --- |
| Hidden tests passed | 34 of 70 | **40 of 70** | 70 of 70 | 70 of 70 |
| Runs that built | 6 of 10 | **7 of 10** | 10 of 10 | 10 of 10 |
| Earlier rules broken | **3** | 8 | 0 | 0 |
| Rules that couldn't be judged | 12 | 11 | 0 | 0 |

So the local model's lead with the gate is smaller here, and it broke more of the rules that could be judged. Opus broke none on the same
prompts, which suggests that the rules arrived and the local model didn't always follow them.

## Long coding session in a small window

You can play this session with your own model: see the [public coding test](public_tests/README.md#coding-one-session-both-ways).

30 messages building a C# inventory system, with 81 hidden tests along the way. Averages of three runs. Version `stage6_6_ec`.

| Measure, per session | 8,192 window: full history (baseline) | 8,192 window: gate | 16,384 window: full history (baseline) | 16,384 window: gate |
| --- | --- | --- | --- | --- |
| **Accuracy:** hidden tests passed, of 81 | 15.0 | **55.7** | 24.3 | **54.0** |
| Lowest and highest run | 15 to 15 | 40 to 65 | 15 to 29 | 32 to 74 |
| Messages after which the build failed, of 30 | 11.3 | **1.3** | 11.3 | **3.7** |
| Messages with outdated facts in the code | 16.3 | **9.7** | 21.3 | **0** |
| Replies cut off at the length limit | 19.7 | **0.3** | 15.7 | **0.7** |
| **Input:** tokens | 184,932 | **92,130** | 329,983 | **110,336** |
| **Output:** tokens | 14,572 | 46,789 | 25,165 | 50,389 |
| **Speed:** time per message | **15.8 s** | 29.1 s | **26.5 s** | 32.3 s |
| Time per hidden test passed | 31.6 s | **15.7 s** | 32.7 s | **18.0 s** |

The conversation didn't fit either window, so this shows the gate's advantage only when that happens. The gate takes longer per message here
because the model writes code nearly every time, where the baseline's replies are mostly cut off.

**The same session in live coding mode** (`stage7_v2`, 8,192 window, one run): 73 of 81 hidden tests,
30 of 30 messages built, 88,452 input tokens, 50,412 output tokens, 16 minutes in all.

## Remembering facts and corrections in chat

30 prompts about opening a bakery, with changed values, contradictions and a rule to keep. There was no full-history run in this test, so
the baseline is the original gate.

| Measure | Original gate (`core`, baseline) | `stage7_v2` |
| --- | --- | --- |
| **Accuracy:** answer checks passed | 24 of 57 | **53 of 57** |
| Needed facts found in what was sent | 4 of 88 | **72 of 88** |
| Checks on long prompts | 12 of 34 | **31 of 34** |
| Checks on short prompts | 12 of 23 | **22 of 23** |
| **Speed:** average time per prompt | **6.5 s** | 8.5 s |

## Ordinary chat: the 470-question public test

470 questions from [LongMemEval-S](https://github.com/xiaowu0162/LongMemEval), each after about 490 messages on many subjects. Counted: how often
**every message that holds part of the answer** reaches the model. No model was run, so this doesn't show whether it answers correctly.
The result for each question is in [results/longmemeval_470.csv](results/longmemeval_470.csv), where 1 means everything needed was sent. You can [repeat the test yourself](public_tests/README.md#memory-470-questions).

The baseline is a plain word search (BM25), which many tools use. It sends whole messages until its space is full.

| Measure | Plain word search (baseline) | `stage7_v5` | `stage7_v6` | `stage7_v7` | `stage7_v8` | `stage7_v9` (current) |
| --- | --- | --- | --- | --- | --- | --- |
| **All needed messages sent** | 77% (364 of 470) | 28% (132) | 90% (421) | 87% (407) | 87% (407) | **91%** (429) |
| The same, with every message whole | 77% | 3% | 82% | 75% | 75% | **85%** |
| Text sent, tokens | 3,993 | **about 400** | about 9,450 | about 2,250 | about 2,240 | about 2,390 |

With 8,000 tokens the word search reaches 80%. In the small space of `stage7_v5`, about 350 tokens, it reaches 50%.

**By kind of question:**

| Kind | Questions | Plain word search (baseline) | `stage7_v5` | `stage7_v6` | `stage7_v7` | `stage7_v8` | `stage7_v9` (current) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| One fact the user gave | 64 | 97% | 55% | **100%** | 98% | 98% | 98% |
| A fact that changed | 72 | 88% | 40% | 97% | **99%** | **99%** | **99%** |
| What the user likes | 30 | 67% | 0% | **97%** | 90% | 90% | 93% |
| When things happened | 127 | 79% | 22% | **93%** | 88% | 88% | **93%** |
| Facts spread over several chats | 121 | 55% | 30% | 85% | 79% | 79% | **88%** |
| Something the AI said | 56 | **93%** | 7% | 66% | 68% | 68% | 77% |

- **`stage7_v9` finds more than the word search with 60% of the text.** It gains most on facts spread over several chats.
- **The word search is better at what the AI said.** The gate sends only the one reply that matches best. Until `stage7_v8` it also shortened the replies, so part of an answer could be cut.
- **Over all questions, counting whole messages only,** the word search has 77% and `stage7_v9` 85%. The gate shortens your long messages to the sentences that match.
- **`stage7_v5` sends little, but that isn't a saving:** something needed is missing for 72% of the questions. Mostly because a
  message that holds a fact and a question is filed as a question, and those are never sent back.
- **`stage7_v6` and later were designed with the help of these same questions,** so their figures may be flattering. The word list of `stage7_v9` was also counted over these conversations. In a trial that left out each question's own
  conversation, it reached 429 too. In trials on the half that wasn't used to choose
  the settings, `stage7_v7` had 86.3%, against 87.7% on the other half. There is no test on a second set yet.
- **`stage7_v8` gets the very same questions right as `stage7_v7`.** In a project without code, the main difference is that it always sends house rules.
- The `stage7_v9` and `stage7_v8` figures come from the whole gate, with filing and database, on all 470 questions, run on a Windows PC. Ten questions run again came out the same. The `stage7_v7` figure comes from its selection code only.
- The text is what goes out with each message. From `stage7_v6` on, it includes the last messages of the conversation. The figure for `stage7_v9` is for the question itself, where `stage7_v8` has 2,267. The other figures of the gate are averages over the last 21 messages.

**Other checks of the same versions:**

| Measure | `stage7_v5` (baseline) | `stage7_v6` | `stage7_v7` |
| --- | --- | --- | --- |
| Facts in front of the model, the 30 bakery prompts above | 72 of 88 | 87 of 88 | **88 of 88** |
| Time per message at 300,000 tokens of history | 1.66 s | **0.35 s** | not measured |

**With the local model:** the 30 bakery prompts from the section before, on 2026-12-18. One run each, so a few checks can be chance:

| Measure | `stage7_v5` (baseline) | `stage7_v6` | `stage7_v7` |
| --- | --- | --- | --- |
| **Accuracy:** answer checks passed | 52 of 57 | **54 of 57** | **54 of 57** |
| Facts in front of the model in this run | 72 of 88 | **88 of 88** | **88 of 88** |
| Replies that use a corrected value as if it holds | 1 | 1 | 1 |
| **Input:** text sent per message, tokens, estimated | **1,033** | 7,790 | 2,082 |
| Most text in one message, tokens, estimated | **1,835** | 15,422 | 2,994 |
| **Speed:** median time per message | 7.7 s | **4.9 s** | 7.0 s |

- **The answers aren't shown to be better:** two checks more is too close to call.
- **A false claim:** told "7 am to 3 pm, like we agreed at the start", `stage7_v5` and `stage7_v7` noticed that this was never agreed. `stage7_v6` went along with it.
- **`stage7_v7` is slower than `stage7_v6`** on a home computer, most likely because the text changes with every message and the model can't reuse what it has read.

**Four questions about rules from a long coding conversation,** one answer each from the local model, with the stored code files taken out:

| Measure | `stage7_v5` (baseline) | `stage7_v6` | `stage7_v7` |
| --- | --- | --- | --- |
| **Accuracy:** answered right | 0 of 4 | **3 of 4** | **3 of 4** |
| Sentences of the rules that were sent | 3 of 29 | **29 of 29** | **29 of 29** |
| **Input:** tokens per question | **993** | 8,441 | 4,175 |

In long project talks like these, `stage7_v7` reaches its limit of 3,000 added tokens, so it sends about half as much as `stage7_v6`, not a quarter.

## Short follow-ups

What happens after code is rejected with only "That isn't right yet. Please fix it." `stage7_v5` is compared with the version
before it, using the first build of the fix.

| Measure | `stage7_v4` (baseline) | `stage7_v5` |
| --- | --- | --- |
| Earlier rule sentences sent, five tasks | 1 of 32 | **32 of 32** |
| Original request sent in full | 0 of 5 | **5 of 5** |
| Replies that contained code | 0 of 6 | **5 of 6** |
| Hidden tests, medium task, 3 runs | 0 of 18 | **3 of 18** |
| Hidden tests, small task, 3 runs | 0 of 24 | **20 of 24** |
| Runs that passed every test | 0 of 6 | 0 of 6 |

The rejected code in the small task already passed 6 of 8 tests, so the gain there is small. With thinking on, 1 of 3 runs passed everything. The
gate now sends what is needed; the local model doesn't always use it well.

## Recursion: repeated rounds on the model's own answer

Recursion here means that the model gets its own answer back, with the prompt it came from, and works on it again. All tests ran on 2026-12-18 with Qwen4 35B, thinking off. None of it
is built into the program.

**The goal** is to understand when the performance of the box, meaning the gate and the memory behind it, plateaus or peaks, and to use that to improve the AI model. In normal use the box stays closed: the model works with what the gate sends
and doesn't look inside. The rounds below were run on purpose, as tests.

### How the gate led to this

1. **It showed that performance had plateaued, and where.** In the [test with three lengths](#long-conversations-on-real-project-code), the local model with the gate passed 63, 64 and 63% of the hidden tests after 60,000, 100,000 and 200,000 tokens. Over all 15 sets at 100,000 tokens it is 60%. Opus passed 35 of 35 and Gemini 34 of 35 from the prompts the gate makes. The needed rules were in the prompt, so sending more text wouldn't help. What was left was how the model uses them.
2. **It keeps the rules in view.** A follow-up such as "check your files" brings back the request, the rules that belong to it and the last attempt. Before that was built, 1 of 32 rule sentences came
   along with a short follow-up; now all 32 do.
3. **It makes rounds affordable.** A round is a question and a fix, about 10,000 tokens read for each. Together they took about 51 seconds. One answer with a full conversation of 100,000 tokens took 262 seconds.

### Step 1: ordinary rounds

Four tasks, three wordings each, 81 hidden tests. The model was told to check its files against every rule and every point of the request, and to send them again.

| | First answer (baseline) | After one round | After two rounds |
| --- | --- | --- | --- |
| **Hidden tests passed** | 51 of 81 | 58 of 81 | **65 of 81** |
| Counted strictly, without files that lack their file line | 51 | 54 | **60** |

The gain per round is below the 8 tests that were set beforehand as the mark, so this alone was a lead and not a result.

### Step 2: finding the cause

No new runs: this came from saved answers.

- **The model approves its own draft.** At least 66 of 77 failures were already in the draft it had been told to check. Over 72 answers it marked 227 points as good and 15 as a problem.
- **It loses half of a rule.** When it puts a two-part rule in its own words, one part often disappears, and it then checks against what is left. In two rules, the result was wrong in 2 of 14 answers that wrote
  the second part down, and in 14 of 18 that didn't.
- **For the two hardest faults that isn't the reason.** There it writes the whole rule down and believes that its code already follows it. Gemini's only miss is one of these two.
- **Ordinary rounds never fix those two:** 0 of 13 each. On easier parts of rules, one round fixed up to 13 of 13.

### Step 3: one rule per round, with a worked example

Fifteen saved answers, each with one of the five heaviest faults. In each round the model got one rule, word for word, and the part that went wrong. The marks were written down before the run.

- **Plain check (baseline):** "Check whether your last file follows this part, and say why." Then it fixes the file.
- **Worked example:** "Give one concrete case, with real values" where code that misses this part goes wrong, and what its own file gives there. Then it fixes the file.

| Measure | Plain check (baseline) | Worked example | Mark |
| --- | --- | --- | --- |
| **Faults fixed** | 7 of 15 | **11 of 15** | 9 |
| The same, when the whole hidden test for the rule has to pass | 5 of 15 | **11 of 15** | |
| Fixed on the two hardest faults | 1 of 6 | **3 of 6** | 3 |
| Answers that still build | 12 of 15 | **15 of 15** | 14 |
| Answers that broke something that was right | 4 of 15 | **1 of 15** | 3 at most |
| **Hidden tests passed, of 102** (57 before the round) | 54 | **71** | |

| Fault | Plain check (baseline) | Worked example |
| --- | --- | --- |
| Stop early when too little is left (hardest) | 0 of 3 | **1 of 3** |
| A later step that must also change earlier ones (hardest) | 1 of 3 | **2 of 3** |
| One fixed order | 2 of 3 | 2 of 3 |
| Names of two words read back correctly | 1 of 3 | **3 of 3** |
| No ceiling, even at very large values | 3 of 3 | 3 of 3 |

- **All marks were met.** In ordinary rounds, the same five faults were fixed 12 of 65 times. Those started from other drafts, so it isn't an exact comparison.
- **Why it helps:** the example makes the model run its own code on numbers. It then finds faults that it talks itself out of when it only has to judge.

### What didn't work

| Try | Result | Compared with |
| --- | --- | --- |
| All rules at once, cut into parts, with a case for each part | 46 of 81, and 4 of 12 answers didn't build | 58 of 81, all built |
| Changing the model: 40 of its parts that react to rules used more | 57 of 81 | 58 |
| The same 40 used less, one round | 62 of 81, and only 3 of 31 rules broken | 58, and 13 of 33 |
| The same 40 used less, two rounds | 50 of 81, and 3 of 12 answers didn't build | 65, all built |

The parts are "experts": the model has 256 of them in each of its 40 layers and picks 8 for every word. They were changed only in a copy of the model.

### What this shows, and what it doesn't

- **The model can repair these faults over rounds.** The ability is there.
- **Finding the faulty rule isn't shown.** We chose the rule and the part that went wrong.
- **Noticing a plateau or a peak is still done by hand,** by comparing test results. Nothing in the program does it yet.
- **The model itself hasn't changed.** Only the way of asking has. The tests now give pairs to work from: the same draft and the same fault, repaired in one answer and approved in another.
- **It's a small test:** one answer per starting point, five faults, three tasks. The lead of the worked example over the plain check is likely, not certain.

## The Windows program

`ContextGate.exe` holds the gate (`stage7_v9` since version 1.13, `stage7_v8` before), the page, the app connection and Python. The table is from 2026-12-18, with `stage7_v8`, on one Windows 11 computer. There is no baseline, because these tests only
show whether it works.

| Test | Result |
| --- | --- |
| Short conversation with Claude Opus 5.5, one run | 8 of 8 messages right |
| The program itself: first start, memory, a C# build, a second start, a crash, quitting | 20 of 20 checks |
| App connection | 47 of 47 checks |
| The page | 49 of 51 checks, the other two need Linux |

- **The conversation** had facts, a correction, two rules, C# code that had to build, and a question asked the way an AI app would. The facts were made up for the test.
- **Which file:** these tests ran on a first exe, built by hand. Since 1.0, GitHub builds the download. Each version passed the program checks on GitHub's computer and on ours; the conversation with
  Opus and the checks of the page and the app connection weren't repeated.
- **Version 1.1** (2026-12-19) adds save files and context files. It passed the same program checks, also after downloading it from GitHub. We also updated from 1.0.1 on one computer, with a stand-in for the model:
  the project, its settings, conversation and memory were kept, opening a save file put a project back, and each of the 12 starting choices made a project.
- **Version 1.11** (2026-12-19) adds the six coding languages and the separate place for facts. The downloaded file passed the same program checks. Updating from 1.1 kept conversations, C# code and save files,
  Python files were checked, and facts were sent under their own heading. Again with a stand-in for the model. The other four new languages were checked from the source, not in the exe.
- **Version 1.12** (2026-12-19) adds [Default and a size of your own](README.md#context-size) for the context size. The downloaded file passed the same program checks. Updating from 1.11 kept the size, project and messages,
  and going back to 1.11 worked too. Again with a stand-in for the model. The [test of these choices with Qwen](#the-qwen4-settings) ran from the source.
- **Version 1.13** (2026-12-20) holds `stage7_v9`, the Rules window and the RAM limit. The downloaded file passed the program checks, now 25, which also confirm the version of the gate inside. Updating from 1.12 kept the conversation, project, size and save files,
  and going back to 1.12 worked too. Again with a stand-in for the model.
- **How Opus was reached:** it got the gate's prompts as files. The page's own connection to an outside AI wasn't used.
- **Not tried yet:** a real model in Ollama, a real AI app, an outside AI with a key, and a second computer.

## Known limits in detail

- **`stage7_v9` is new.** It has had [one series of coding runs and 60 chat questions](#the-current-version-stage7_v9), all with the local model. Something needed was missing for about 9% of the public questions.
- **Rules aren't sent by themselves.** Since `stage7_v9` the gate doesn't look for them in messages. A rule you only said in the chat comes along when its words fit. Your list of rules goes out on your button, and only from the page.
- **The model isn't told today's date,** so it may not be able to work out "10 days ago".
- **The coding languages other than C# are new.** Python, JavaScript, TypeScript, Java and C++ passed 79 checks with made-up replies: good files, mistakes, the user's tests and missing tools. TypeScript's
  compiler was a stand-in. No AI model has written code in them through the gate yet, so every coding result here is for C#.
- **Gemini can't be used for coding from the page yet,** see [the first result](#three-models-through-the-gate). Chat works.
- **The direct connection to outside AI services is new.** The page can send to services with an OpenAI-style address. That code has been used with Gemini's free tier, not
  yet with a paid service. Opus was tested with the gate's exact prompts in Claude's app, given to it as files and not through this connection. `main.py` talks only to Ollama.
- **Full history can be faster** when it fits the window and the model server has it cached.
- **Rules worded differently can be missed.** Messages are found mainly by shared words. In one coding test on `stage7_v4`, questions that
  shared no words with the rule they needed got it 0 of 15 times. In a small check on `stage7_v5`, 4 of 15 reworded questions found no memory. `stage7_v9` still goes by
  words. In chat it also knows 13,538 words with related ones, but not in coding.
- **Short coding messages on a new subject,** other than questions, are tied to the last coding request, which adds about 1,400 tokens that aren't needed.
- **Very long chats are untested on the current version.** The public test stops at about 490 messages. The older `stage7_v2` and v3 found almost none of
  the sampled current facts from 200 messages on.
- **The evidence is early:** three models, a few tasks and few repeats. Opus and Gemini answered each prompt once, with the coding prompts of `stage7_v5` to `stage7_v7`. The coding tests use the project's own
  words, so they don't show the word-matching problem above.

