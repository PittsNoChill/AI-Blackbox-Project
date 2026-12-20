# AI Blackbox Project: the Context Gate

The Context Gate is a memory filter for AI models. It stores every message of a conversation and sends the model only what
matters for the current question, so a long conversation takes a fraction of the text. It isn't tied to one model: the same gate
was tested with Claude Opus 5.5, Gemini Helium, and Qwen4 35B on a home computer.

**Free for noncommercial use** under the [PolyForm Noncommercial License](LICENSE.md).

> [!NOTE]
> **Priority work**
> 1. **Adding more coding languages.** Coding mode now knows [six languages](#coding-languages). The five new ones haven't been tried with an AI model yet.
> 2. **Mapping out the recursion methodology.** The [first tests](#recursion-letting-the-model-repair-its-own-work) are done, the method isn't settled.

> [!IMPORTANT]
> **Test data wanted.** The results below come from three models, one home computer and a few kinds of tasks, so they may not hold for yours. If you try the gate with another model, other hardware or another use,
> please [share your results](https://github.com/PittsNoChill/AI-Blackbox-Project/issues/new?template=test-results.yml). It's a short form, and all you need is a free GitHub account. Bad results help as much as good ones.
> Posts are public, so leave out anything private. No idea what to run? Start with the [public tests](public_tests/README.md).

## What it does

> **TL;DR**
> - **The problem:** resending a whole conversation gets slow and costly, and fails once it no longer fits.
> - **The fix:** the gate saves everything you say and sends the model only what the current question needs.
> - **The payoff:** Claude Opus 5.5 passed every coding test after conversations of up to 200,000 tokens, as it did with the full conversation, using 3 to 8
>   times fewer tokens. On a public test of 470 chat questions, everything needed was sent for 91%.
> - **The catch:** it's early. It can miss a rule you word differently later.

Say you're building an inventory system with a model on your own machine. In your second message you set a rule: the core code must never use
LINQ. Later the limit on an item stack drops from 99 to 64. By the thirtieth message you just want to ask for the next feature, without
explaining any of that again.

A model has no memory of its own, so the usual answer is to send it the whole conversation every time. In our test of this session, with an
8,192-token window, the conversation no longer fit by the tenth message, and most replies after that broke off partway. In a run through the gate, every
step compiled, the rule still held at the end, and the old limit of 99 never came back.

You keep typing as you did before. Fixed rules on your own machine pick what is sent, with no second AI deciding, and you can see exactly what went out
with each message. The model's own replies are stored as unverified notes, so a wrong guess isn't treated as something you said.

## How it works

1. **Read.** Your message is filed as a question, statement, rule, correction or pasted code.
2. **Store.** It's saved in a database on your machine, with links to what it repeats, corrects or contradicts.
3. **Choose.** The model gets the last exchange and the earlier messages that match your prompt best. A correction comes along with whatever it corrects. Your own [rules](#your-rules) go along when you say so.
4. **Add code,** in coding mode. Relevant files are sent whole if they fit, otherwise as excerpts.
5. **Ask.** The result goes to the model, and the reply is stored.

## Results

**Coding after a long conversation.** Five tasks from a C# game project, each after about 100,000 tokens, with 35 hidden tests per set:

| Hidden tests passed | Full conversation (baseline) | Through the gate |
| --- | --- | --- |
| Claude Opus 5.5 | 35 of 35 | 35 of 35 |
| Gemini Helium | not run | 34 of 35* |
| Qwen4 35B, home computer | 13 of 35 (37%), 1 set | **313 of 525 (60%)**, 15 sets |
| Input per task, Qwen4 35B | about 121,000 tokens | **about 7,900 tokens** |
| Time per task, Qwen4 35B, conversation read from the start | 262 s | **42 s** |

\* With the gate's two instruction messages joined into one. The page in the browser doesn't do that yet, and scored 0 of 35.

The Qwen4 row holds the sets run at this length up to 2026-12-18, on several versions of the gate. Single sets ranged from 12 to 26 of 35. The current version, `stage7_v9`, isn't in it: it passed [67 of 105](RESULTS.md#the-current-version-stage7_v9) (64%), three sets, which is inside the usual swing.

**The times are for a conversation that the model server has to read from the start,** for example after the model was unloaded. While the server still remembers the conversation, sending all of it can be faster than
the gate: the gate changes the text with every message, so most of it is read again each time. For a 1,000-token reply we calculated about 26 s with the remembered conversation and 33 s through the gate. We haven't timed that yet.

**Finding the right messages in chat.** 470 questions from the public test [LongMemEval-S](https://github.com/xiaowu0162/LongMemEval), each after about 490
messages. Counted: how often everything needed for the answer was sent. No model was run.

| | Plain word search (baseline) | `stage7_v6` | `stage7_v8` | Current (`stage7_v9`) |
| --- | --- | --- | --- | --- |
| **Everything needed was sent** | 77% (364 of 470) | 90% (421) | 87% (407) | **91%** (429) |
| Text sent, tokens | 3,993 | about 9,450 | **about 2,270** | about 2,390 |

`stage7_v6` and later were designed with the help of these questions, so their figures may be flattering. The [word list](#license) of `stage7_v9` was also counted over these conversations.

**[All results](RESULTS.md):** every run, the weak spots, and the 470 questions by kind. [One line per question](results/longmemeval_470.csv) is there too.

**Check it yourself:** the [public tests](public_tests/README.md) repeat the 470 questions without an AI model, and play a 30-message coding session with your own model, with and without the gate.

**The home computer** for the local model: an 8-core AMD Ryzen 7 8700F, 64 GB of memory and an NVIDIA RTX 5060 Ti with 16 GB, on Linux. [Full specs](RESULTS.md#the-test-computer)

**Its settings:** Qwen4 35B-A3B at Q4_K_M in Ollama, thinking off, temperature 1, top-p 0.95, top-k 20 and replies of up to 6,144 tokens. [All settings, and the window in each test](RESULTS.md#the-qwen4-settings)

**What the gate itself costs to run** is small: about 0.16 seconds per message, 50 to 60 MB of memory and 3 MB on disk for a chat of 500 messages. It uses no graphics memory. These stay the same
whether the context window is set to 60,000 (what the program starts with), 100,000 or 200,000 tokens. The model is the heavy part: about 27 GB here with the 60,000 window.
[How this was measured](RESULTS.md#what-the-gate-costs-to-run)

## Recursion: letting the model repair its own work

Recursion here means that the model gets its own answer back and works on it again, round after round. This is research: none of it is switched on in the program yet.

**The goal** is to understand when the performance of the box, meaning the gate and the memory behind it, plateaus or peaks, and to use that to improve the AI model. In normal use the box stays
closed: the model works with what the gate sends and doesn't look inside. The rounds here were run on purpose, as tests.

**How the gate led here.** In the test with three lengths, the local model with the gate stayed at 63 to 64% of the coding tests, whether the conversation had 60,000, 100,000
or 200,000 tokens. That was the plateau. (The 60% above counts every later set at 100,000 tokens too.) Opus passed every coding test and Gemini nearly every one, from the prompts the gate makes. So the information
was there, and what still failed was the local model itself. The gate also makes rounds affordable: one round took about 51 seconds, where a single answer with the full
conversation took over four minutes.

**What improved,** with Qwen4 35B:

| Step | Before | After |
| --- | --- | --- |
| Two rounds of "check your files against every rule", hidden tests passed | 51 of 81 | **65 of 81** |
| One rule per round, with a worked example first: stubborn faults fixed | 7 of 15, with a plain check | **11 of 15** |
| The same rounds, hidden tests passed | 57 of 102 | **71 of 102** |

- **The cause we found:** the model approves its own draft. It shortens a two-part rule to one part, or believes its code already does the rest.
- **What helped:** it takes one rule, works out a case with real numbers where its code goes wrong, and only then changes the code. That fixed half of the two hardest faults, which
  ordinary rounds had fixed 0 of 26 times.
- **What didn't:** asking about all rules at once gave worse code, and changing parts of the model itself hasn't helped over two rounds yet.
- **Not shown yet:** we noticed the plateau by hand, and pointed out which rule to look at.

The tests are small, with one answer per starting point. The first row counts files that came without their file line, which the gate now accepts; without them it is 60. [Everything measured, and the limits](RESULTS.md#recursion-repeated-rounds-on-the-models-own-answer).

## Known limits

- **Other words can be missed.** The gate matches words, not meaning. Ask about "sending something back" much later, and it may not find "the return window".
- **Gemini can't be used for coding from the page yet.** Chat works.
- **The evidence is early:** three models, a few tasks and few repeats. Full history had one run per model at each length. The main coding tasks come from a private project, so
  others can't repeat them. The [public tests](public_tests/README.md) can be repeated.
- **The current version is new.** It was tested with the local model only: [15 coding answers and 60 chat questions](RESULTS.md#the-current-version-stage7_v9). Opus and Gemini were tested with earlier versions.
- **The gate doesn't tell the model today's date.** It finds what you said "10 days ago", but the model may not be able to count back.
- **Rules aren't sent by themselves.** The gate doesn't look for them in your messages. See [your rules](#your-rules).
- **Coding mode has no sandbox.** It builds and runs model-written code as your own user.

More in [known limits in detail](RESULTS.md#known-limits-in-detail).

## Coding languages

Coding mode writes files, checks them and runs your own tests. You see the result and what would change, and nothing is written until you approve it. A project has one language.

| Language | How the files are checked | What you need installed |
| --- | --- | --- |
| C# | Built with .NET | [.NET SDK](#net-support) |
| Python | Syntax | Nothing extra |
| JavaScript | Syntax | Node.js |
| TypeScript | The TypeScript compiler | `tsc`, and Node.js 22.18 or newer for tests |
| Java | Compiled | A JDK, 17 or newer |
| C++ (C++17) | Compiler check | `g++` or `clang++` |

- **On the page,** pick the language under "Start with" when you make a project. With "Nothing", it's C#. In the terminal, add `--language python`.
- **If a tool is missing,** the page says that the files weren't checked. You can still approve them.
- **The five new languages haven't been tried with an AI model.** They passed our checks with made-up replies; TypeScript only with a stand-in for its compiler. All coding results on this page are for C#.

## .NET support

C# files are built with .NET.

- The code is C# 9 for .NET Standard 2.1, which also works in game engines such as Unity.
- Your own NUnit tests run with every change.
- It needs the [.NET SDK](https://dotnet.microsoft.com/download), version 6 or later. The first build downloads the official packages from nuget.org, so it needs internet once.

## Getting started

**On Windows, the easy way:** download [ContextGate.exe](https://github.com/PittsNoChill/AI-Blackbox-Project/releases/latest/download/ContextGate.exe) (9.8 MB) and double-click it. Chat needs nothing installed, not even Python. Coding mode writes [six languages](#coding-languages): Python works right away, the others need their usual tools, such as the [.NET SDK](#net-support) for C#.

- **The model:** it uses [Ollama](https://ollama.com) on the same computer and picks a model you have installed. Without Ollama it asks whether yours runs on another computer you reach with SSH.
  You can also skip that and use an outside AI with your own key.
- **The icon next to the clock:** closing the page doesn't stop the program. Right-click the icon to quit, pick the model, start it with Windows or open the data folder.
- **Updating:** quit the old version, then start the new file. Your projects and settings stay.
- **Your data** stays in `%LOCALAPPDATA%\ContextGate`. A saved key is in `.config\context-gate` in your user folder.
- **Windows may warn you** at the first start, because the file has no Windows certificate from a publisher. GitHub builds and tests it from the code in this
  repository, and [signs a proof](https://github.com/PittsNoChill/AI-Blackbox-Project/attestations) of which code it came from. With the [GitHub CLI](https://cli.github.com) you can check that proof:
  `gh attestation verify ContextGate.exe --repo PittsNoChill/AI-Blackbox-Project`. Without it, run `Get-FileHash ContextGate.exe` in PowerShell and compare it with the SHA-256 on the [release page](https://github.com/PittsNoChill/AI-Blackbox-Project/releases/latest).
- **It's new.** It was tested on one Windows 11 computer. Not tried yet: a real model in Ollama, a real AI app, an outside AI with a key, and a second computer. [What was tested](RESULTS.md#the-windows-program), [its source files](windows/README.md)

**From the source,** you need Python 3 (developed on 3.14, nothing to install with pip) and [Ollama](https://ollama.com) with a model. The default is `qwen4:latest`, a 37 GB
download. Set another one as `DEFAULT_MODEL` in `config.py`. With little graphics memory, also pick a smaller [context size](#context-size).
The gate, the page and the C# builds have run on both Linux and Windows. macOS hasn't been tried.

**In the browser,** with projects, undo, save files, coding mode and a view of what was sent:

```bash
cd ui
python3 server.py            # then open http://127.0.0.1:8765
```

It can also use an outside AI with your own key, and [your own AI apps](ui/README.md#your-own-ai-apps) can go through the gate. More in [ui/](ui/README.md).

**New on 2026-12-20,** in the source. ContextGate.exe 1.12 still has the version before, `stage7_v8`:

- **A better choice of messages** (`stage7_v9`). When everything that matches is short, nothing is left out. In chat it also finds related words: "older" finds "old", "hike" finds "trail", and "10 days ago" finds what you said on that day.
- **[Your rules](#your-rules),** in a window of their own.
- **A limit on the gate's own memory** (RAM): 100 MB unless you change it under Settings. At the limit the gate stops looking at what it sent least, the oldest first. Nothing is deleted.

**New since 2026-12-19,** in the source and in ContextGate.exe 1.12:

- **Save files** put a project back as it was. Only open ones you made yourself or trust.
- **[Context files](baseline/README.md)** are general facts that a new project can start with: six programming languages, work and five sciences. They have [a place of their own](baseline/README.md#how-facts-are-sent), so they don't push out what you said.
- **[Six coding languages](#coding-languages)** instead of C# only.
- **[Context size](#context-size):** a Default that leaves it to Ollama, and a box for your own number.

**In the terminal:**

```bash
python3 main.py "your prompt" --task my_task                  # chat through the gate
python3 main.py "your prompt" --task my_task --show-context   # also print what the model was sent
python3 main.py --code --task my_task                         # coding session in C#
python3 main.py --code --task my_shop --language python       # a new project in another language
```

Your conversations stay in `data/`, `logs/` and `workspaces/` on your machine. Git ignores them.

### Your rules

Click **Rules** at the top of a project to write down what the AI should follow, such as "Answer in metric units".

- **Only you write them.** The AI can't add or change a rule.
- **They are sent when you say so.** "Send my rules with my next message" puts every rule that is switched on in front of that one message. The messages after it go without them.
- **Changed since `stage7_v8`:** a message that starts with "Project rule:" is no longer taken for a rule and sent every time. It is found like any other message, when its words fit.
- **Only on the page.** The terminal has no button for it.

### Context size

The context size, or window, is how much the model can hold at once. Pick it on the page under **Settings**:

| Choice | What the model gets |
| --- | --- |
| **Default** | No size is sent. The model uses the one set in Ollama, and the gate fits its own text to it |
| **60k, 100k, 200k** | The sizes we measured. The program starts with 60k |
| **Your own size** | Any number from 8,192 to 1,048,576, typed in the box, such as `80000` or `80k` (81,920) |

- **Check the size when you use Default.** If you never set one, Ollama picks it by your graphics memory. On our 16 GB card it picked 4,096, which is small: long replies can break off. The page shows the size after your next message.
  To change it, use the context length in Ollama's settings, `OLLAMA_CONTEXT_LENGTH`, or `num_ctx` in a Modelfile.
- **Your own AI apps** follow the same choice. With Default, a size the app asks for itself is kept.
- **Without the page,** set `MODEL_WINDOW` in `config.py`. `MODEL_SEND_WINDOW = False` there does the same as Default; put Ollama's size in `MODEL_WINDOW` then, so the gate knows it.
- **In ContextGate.exe** since version 1.12.

## More

- [CODE.md](CODE.md): how the code is laid out, the versions of the gate, and the checks.
- [baseline/](baseline/README.md): the context files, and how to write your own.
- [test_kit/](test_kit/README.md): see what the gate keeps of your own conversations.
- [public_tests/](public_tests/README.md): the tests you can repeat yourself.
- [windows/](windows/README.md): the source files of the Windows program, and how to build it.

## License

[PolyForm Noncommercial 1.0.0](LICENSE.md). You may use, change and share this for any noncommercial purpose, such as personal projects, study and research. Schools, charities and public
institutions may use it too. Commercial use needs permission. The Windows program also holds Python and a few other parts under their own licenses, listed in the `THIRD_PARTY.txt` it unpacks.

`word_links.txt` lists which words often stand together. It was counted over the public conversations of [LongMemEval](https://github.com/xiaowu0162/LongMemEval) (Copyright (c) 2024 Di Wu, [MIT License](https://github.com/xiaowu0162/LongMemEval/blob/main/LICENSE)) and holds no sentences from them.
