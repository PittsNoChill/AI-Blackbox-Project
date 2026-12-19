# AI Blackbox Project: the Context Gate

The Context Gate is a memory filter for AI models. It stores every message of a conversation and sends the model only what
matters for the current question, so a long conversation takes a fraction of the text. It isn't tied to one model: the same gate
was tested with Claude Opus 5.5, Gemini Helium, and Qwen4 35B on a home computer.

## What it does

> **TL;DR**
> - **The problem:** resending a whole conversation gets slow and costly, and fails once it no longer fits.
> - **The fix:** the gate saves everything you say and sends the model only what the current question needs.
> - **The payoff:** on real project code, after conversations of about 60,000 to 200,000 tokens ([results](#results)):
>   - Claude Opus 5.5 passed **every test** with the gate, as it did with the full conversation, using 3 to 8 times fewer tokens.
>   - Gemini Helium, on its free tier, passed **34 of 35** tests through the gate after a 100,000-token conversation, from about 8,400 tokens per task. Coding
>     with Gemini [needs a fix first](#three-models-through-the-gate) in the page.
>   - Qwen4 35B, on a home computer, passed **63%** of the tests against 52%, reading 4 to 10% of the text and answering 3 to 10
>     times faster. Later sets of three runs at 100,000 tokens ranged from 43% to 65%.
> - **The catch:** it's early. It can miss a rule you word differently later ([known limits](#known-limits)).
> - **How it decides:** the gate runs on your own machine, with fixed rules and no second AI deciding what is sent.

Say you're building an inventory system with a model running on your own machine. In your second message you set a rule: the
core code must never use LINQ. Twenty messages later you change your mind about something smaller, and the limit on an item
stack drops from 99 to 64. By the thirtieth message you just want to ask for the next feature, without explaining any of that
again.

A model has no memory of its own, so the usual answer is to send it the whole conversation every time. We tried that with this
exact session and an 8,192-token window. By the tenth message the conversation no longer fit, and from then on most replies broke
off partway, with hardly any code in them.

With the gate in between, you keep typing as you did before. Everything you say is saved on your machine, and each new request
goes out with only the part of the past it depends on: here, the LINQ rule and the current version of the files being worked on.
In a test of the same thirty messages through the gate, every step compiled, the rule set in message two still held at the end,
and the old limit of 99 never came back.

The same thing happens in ordinary conversation. Correct a date or a budget once, and the new value takes over from the old one.

No second AI decides what the model gets to see. Fixed rules pick it, and you can print exactly what was sent with any message.
The model has no tools to search or edit your history, and its own replies are stored as unverified notes, so a wrong guess isn't
treated as something you said. In coding mode, each change is built and tested first, and kept only if you approve it.

## How it works

1. **Read.** The analyzer files your message as a question, statement, rule, correction or pasted code.
   It looks for repeats, conflicts and facts that the message replaces.
2. **Store.** `blackbox.py` saves it in SQLite with links to the messages it repeats, corrects or contradicts. Replaced
   messages stay in the database, marked as replaced.
3. **Choose.** In chat, the model gets the last exchange as it was, plus the earlier messages that score highest against your prompt: at most about
   3,000 tokens, and usually far less. A later correction comes along with whatever it corrects. Coding works the same way, with
   up to about 2,300 tokens, so that the code has room. Rules that you call project-wide, and house rules, are added first.
4. **Add code** (coding mode). Relevant files are sent whole if they fit, otherwise as excerpts with the most relevant parts
   in full. A short follow-up such as "fix it" also brings back the request it follows and any code you rejected.
5. **Ask.** `ollama_client.py` sends the result to the model. The reply is stored, and the exchange is logged.

## Results

The tests look at four things: **accuracy** (hidden tests or answer checks that the model never sees), **input** (how much it has to
read), **output** (how much it writes) and **speed**. Unless noted, the baseline is the same model given the full history, meaning the
whole conversation. Bold marks the better result.

The tests ran from 2026-12-16 to 2026-12-18. "Local model" means **Qwen4 35B-A3B** (Q4_K_M, `qwen4:latest` in Ollama). It ran on one
16 GB graphics card (RTX 5060 Ti), with part of it in regular memory, and with its
thinking mode off unless noted. The gate was improved between tests, so each result names the version it measured.

> **Which version is which.** On 2026-12-18 ten bugs were fixed in the memory, coding mode and the page, and long chat messages that set a rule now
> also keep their other facts. Each section says whether it was measured before or after that. Coding prompts were the same after those
> fixes in `stage7_v5`, `stage7_v6` and `stage7_v7`, so the first section holds for those three. The current version, `stage7_v8`, changes them a little and has been
> run [with the local model only](#one-version-for-chat-and-coding).

### Three models through the gate

Five tasks from a C# game project, each asked after a conversation of about 100,000 tokens, with 35 hidden tests per set of five. Every model got the same
text, picked by the gate after the latest fixes.

| Measure | Claude Opus 5.5 | Gemini Helium | Qwen4 35B, local |
| --- | --- | --- | --- |
| **Accuracy:** hidden tests passed, with the gate | **35 of 35** (100%) | **34 of 35** (97%)* | 113 of 210 (54%) |
| The same, full history (baseline) | 35 of 35 | not run | 13 of 35 (37%) |
| Sets of five tasks run with the gate | 1 | 1 | 6 |
| Questions about earlier rules answered right, in chat | 4 of 4 | 4 of 4 | 3 of 4 |
| Earlier rules broken, of those that could be judged | 0 of 16 | 1 of 16 | about half |
| **Input:** tokens per task | not comparable | 8,353 | 8,074 |
| **Output:** tokens per task | not comparable | 7,870, with thinking | 1,305, no thinking |
| **Speed:** average time per task | 34 s | 44 s | 42 s |

\* With the gate's two instruction messages joined into one. **As the [page in the browser](ui/README.md) sends them, Gemini scored 0 of 35:** it loses the first of the
two, which says how to mark a file, so none of its code could be used. This isn't fixed in the page yet. It affects coding only, since chat
sends one such message.

How to read it:

- **What the gate sends is enough.** Two strong models from different companies got nearly everything right from about 8,000 tokens, in place of a conversation of
  100,000.
- **Gemini's one miss** was half of a rule that was in its prompt. It missed the same half in both of its runs.
- **The local model varies a lot.** The same prompts gave 45 of 105 in one series of three runs and 68 of 105 in the next.
- **The latest fixes made no clear difference to it.** Without them it passed 67 and 68 of 105, together 135 of 210. Most of the gap to 113 is on two tasks whose
  prompts are the same either way, so that part is chance.
- **What's left is mostly the local model.** Over 90 saved answers it lost 250 of 630 tests: 91 to replies without working code, and 60 to the same
  four tests, which it failed in every answer that did build. In those four, one part of a rule that was in the prompt didn't get built.

Gemini Helium was used through Google's API on the free tier, with thinking on High. Opus ran as an agent in the cloud, so its tokens and time don't compare directly. The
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

### One version for chat and coding

Until `stage7_v8`, chat and coding picked their messages in different ways, and a question asked in a coding project got the older one. `stage7_v8` uses the same way for
both. It also always sends your house rules, no longer takes pasted code for corrections, and accepts a whole file that the model sent without its file line.

**What is sent, checked without a model:**

| Measure | `stage7_v7` (baseline) | `stage7_v8` (current) |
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

| Measure | `stage7_v7` (baseline) | `stage7_v8` (current) |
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

### Long conversations on real project code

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

### Earlier test on real project code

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

For the local model, that is 84% less to read and 61% less waiting, with 21 more tests passed. Opus ran as an agent in the cloud, so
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

### Long coding session in a small window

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

### Remembering facts and corrections in chat

30 prompts about opening a bakery, with changed values, contradictions and a rule to keep. There was no full-history run in this test, so
the baseline is the original gate.

| Measure | Original gate (`core`, baseline) | `stage7_v2` |
| --- | --- | --- |
| **Accuracy:** answer checks passed | 24 of 57 | **53 of 57** |
| Needed facts found in what was sent | 4 of 88 | **72 of 88** |
| Checks on long prompts | 12 of 34 | **31 of 34** |
| Checks on short prompts | 12 of 23 | **22 of 23** |
| **Speed:** average time per prompt | **6.5 s** | 8.5 s |

### Ordinary chat, on a public test

470 questions from [LongMemEval-S](https://github.com/xiaowu0162/LongMemEval), each after about 490 messages on many subjects. Counted: how often
**every message that holds part of the answer** reaches the model. No model was run, so this doesn't show whether it answers correctly.

| Measure | `stage7_v5` (baseline) | `stage7_v6` | `stage7_v7` |
| --- | --- | --- | --- |
| All needed messages reach the model | 28% (132 of 470) | **90%** (421 of 470) | 87% (407 of 470) |
| The same, with every message whole | 3% | **82%** | 75% |
| Text in each request, tokens | **about 400** | about 9,450 | about 2,250 |
| Facts in front of the model, the 30 bakery prompts above | 72 of 88 | 87 of 88 | **88 of 88** |
| Time per message at 300,000 tokens of history | 1.66 s | **0.35 s** | not measured |

- **`stage7_v7` keeps nearly all of the gain with about a quarter of the text** of `stage7_v6`.
- **`stage7_v5` sends little, but that isn't a saving:** something needed is missing for 72% of the questions. Mostly because a
  message that holds a fact and a question is filed as a question, and those are never sent back.
- **By kind of question, `stage7_v7`:** one fact 98%, a changed fact 99%, likes 90%, when things happened 88%, facts spread over several chats 79%,
  something the AI said 68%.
- **Both newer versions were designed with the help of these same questions,** so 90% and 87% may be flattering. In trials on the half that wasn't used to choose
  the settings, `stage7_v7` had 86.3%, against 87.7% on the other half. There is no test on a second set yet.
- The `stage7_v7` figure comes from its own code without the filing step and the database. On 94 questions run through the whole gate, every result was the same.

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

### Short follow-ups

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

### Known limits

- **`stage7_v8` is new.** It has had one set of coding runs with the local model, and none in chat. Without code in the project it picks like `stage7_v7`, apart from house rules, so the
  chat results for `stage7_v7` should still hold. Those come from one run each. Something needed was missing for about 13% of the public questions.
- **Gemini can't be used for coding from the page yet,** see [the first result](#three-models-through-the-gate). Chat works.
- **The direct connection to outside AI services is new.** The page can send to services with an OpenAI-style address. That code has been used with Gemini's free tier, not
  yet with a paid service. The Opus answers came from the gate's exact prompts, exported and run by a separate agent. `main.py` talks only to Ollama.
- **Full history can be faster** when it fits the window and the model server has it cached.
- **Rules worded differently can be missed.** Messages are found mainly by shared words. In one coding test on `stage7_v4`, questions that
  shared no words with the rule they needed got it 0 of 15 times. In a small check on `stage7_v5`, 4 of 15 reworded questions found no memory. `stage7_v8` still goes by shared
  words, and helps only when the rule is in the last exchanges or near a message that was found.
- **Short coding messages on a new subject,** other than questions, are tied to the last coding request, which adds about 1,400 tokens that aren't needed.
- **Very long chats are untested on the current version.** The public test stops at about 490 messages. The older `stage7_v2` and v3 found almost none of
  the sampled current facts from 200 messages on.
- **The evidence is early:** three models, a few tasks and few repeats. Opus and Gemini answered each prompt once, with the coding prompts of `stage7_v5` to `stage7_v7`. The coding tests use the project's own
  words, so they don't show the word-matching problem above.

## Requirements

- Python 3 (developed on 3.14). Standard library only, nothing to install with pip.
- [Ollama](https://ollama.com) on `http://localhost:11434` with the model set as `DEFAULT_MODEL` in `config.py`. The default is
  `qwen4:latest`, which was Qwen4 35B-A3B (Q4_K_M, a 37 GB download) when this was tested.
- Memory for the model's window. `MODEL_WINDOW` in `config.py` keeps 60k tokens (61,440) open for every message, so Ollama doesn't reload the
  model between messages. That takes about 1.6 GB of graphics memory. Set it to 8192 for the old behaviour. It doesn't make the gate send more.
- For coding mode only: a .NET SDK, version 6 or later. The NuGet packages are in `coding_workload/packages/`.

## Use

```bash
python3 main.py "your prompt" --task my_task        # chat through the gate
python3 main.py "your prompt" --task my_task --show-context   # also print what the model was sent
python3 main.py "your prompt" --bypass              # straight to the model, nothing stored
python3 main.py --inspect                           # look at stored records, no model call
python3 main.py --code --task my_task               # live C# coding session
```

Or use the page in the browser. It has projects, undo, coding mode with approval, and shows exactly what was sent with each message:

```bash
cd ui
python3 server.py            # then open http://127.0.0.1:8765
```

It works on its own copy of the memory, so nothing you do there changes what `main.py` uses. More in [ui/](ui/README.md).

While the page's program runs, your own AI app can use the gate too, if it can be pointed at another address: see [your own AI apps](ui/README.md#your-own-ai-apps).

Coding mode builds and runs model-written C# as your own user, without a sandbox.

`data/`, `logs/` and `workspaces/` are created on first use and are never committed: they hold real prompts and replies.

## Gate profiles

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
| `stage6_6_*`, `stage7_*` | Gate versions. Each wraps the one before it, so all of them are needed |
| `coding_workload/` | The empty C# project and offline packages that coding mode starts from |
| `ui/` | The page in the browser: chat, coding, undo, and what was sent. Also lets your own AI apps use the gate |
| `test_kit/` | Talk to the model, then compare what each memory kept |
| `stage7_open_memory.py`, `stage7_v5_conflict_scope.py` | Experimental, used only by the test kit |

## Tests

Neither of these calls a model, and both run from a fresh clone:

```bash
python3 test_kit/test_offline.py        # 30 checks
python3 live_coding_offline_test.py     # 18 checks, needs the .NET SDK
```

The first one checks the version that is switched on by default. With `GATE_PROFILE` set to `stage7_v5`, four of its checks fail, because that version leaves more out.

To see what the gate keeps of your own conversations, use [test_kit/](test_kit/README.md). The coding tasks and hidden tests behind the
results above are not in this repo.
