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

Every paragraph becomes one entry in the project's memory. From then on the gate treats it like anything else in there: an entry is sent when it fits the message.
The gate itself is unchanged, and without a context file nothing is different.

## Good to know

- **Coding mode still builds C# only.** The files for the other languages help in chat.
- **They take room.** With a file loaded, a question about its subject got about 10 to 19 facts, or 500 to 900 tokens. In a 30-message test on another subject,
  about 1 in 85 of the user's own sentences no longer fitted. So pick only what the project needs.
- **How often the right fact comes along:** in 198 of 220 questions made up for this test, about the six languages. No AI model was asked, so this says nothing yet about better answers.
- What you say in the project counts more than a fact from a file, because the newer of two statements holds.

## Writing your own

One fact per paragraph, at most 220 characters and 200 entries. Lines starting with `#` are notes and aren't loaded. Then check the file:

```bash
python3 baseline.py check baseline/my_file.txt
```
