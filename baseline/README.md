# Context files

Short lists of general facts a new project can start with, so its memory isn't empty on the first day. They are plain text. You can read, change and add to them.

| File | What's in it |
| --- | --- |
| `csharp.txt`, `cpp.txt`, `java.txt`, `javascript.txt`, `python.txt`, `typescript.txt` | Facts about the language: common errors, surprises, which tool for what. TypeScript loads JavaScript's facts too |
| `work.txt` | Other names for the words in email, contracts and business reports |
| `research/general.txt` | Words used in papers of any field. Loaded with each of the sciences below |
| `research/biology.txt`, `chemistry.txt`, `math.txt`, `physics.txt`, `statistics.txt` | Words, symbols and distinctions of that field |

## Using one

On the page: **New project**, then pick one under **Start with**. Or from the command line, before the project's first message:

```bash
python3 baseline.py load my_project baseline/python.txt
```

Every paragraph becomes one entry in the project's memory. On the page, the language you pick is also the one the project's [code](../README.md#coding-languages) is written in.

## How facts are sent

- **Your messages come first.** The gate picks them exactly as it would without the facts. Then it adds at most 5 facts, or 350 tokens, that fit your message.
- **They have their own heading,** which tells the AI that you didn't say them and that what you say counts more. A fact about something you clearly corrected isn't sent.
- **Without a context file nothing is different:** 30 chat messages and a C# session of 12 messages were sent exactly as before.

| With a language file loaded | Before, among your messages | Now, in their own place |
| --- | --- | --- |
| The right fact came along | 198 of 220 questions | **217 of 220** |
| On 100 questions not seen while building it | 90 | **98** |
| Facts sent per question | 12.7 (621 tokens) | **3.9 (171 tokens)** |
| Your own sentences pushed out, in a 30-message test on another subject | 23 to 24 of 2,020 | **0** |

The questions were made up for this test, about the six languages. No AI model was asked, so this says nothing yet about better answers.

## Good to know

- **Search words:** in the language files, a line starting with `~` holds words people use for the problem. They help the gate find the fact, and the AI doesn't get them.
- **This works in the current version, `stage7_v8`.** Older versions of the gate treat the facts like your messages, and send the search words too.
- **Projects made before this version** keep the facts they were made with, without search words.

## Writing your own

One fact per paragraph, at most 220 characters and 200 entries. Lines starting with `#` are notes and aren't loaded. A line starting with `~` under a fact holds its search words. Then check the file:

```bash
python3 baseline.py check baseline/my_file.txt
```
