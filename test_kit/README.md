# Test kit

Talk to the model, then see whether its memory kept what matters. There is nothing to fill in: a session starts empty,
and every exchange is captured as you go. Chat, code or anything else works the same way.

```bash
cd test_kit
python3 kit.py talk shop             # opens a session; type /quit to stop, run it again to go on
python3 kit.py compare shop          # what would each memory have sent for your last question? No model call
python3 kit.py compare shop --go     # also get a reply from each, and pick the better one
```

Conversations you had through `main.py` are captured already. `python3 kit.py list` shows them, and `compare` works on
them too.

## Comparing

`compare` takes a question you really asked, goes back to that point in the conversation, and shows what each memory
would have sent, and which of your earlier messages it left out. It uses your last question; `--turns all` or
`--turns 3,8` picks others.

| `--memories` | What the model gets |
| --- | --- |
| `full` | The whole conversation, as without a gate |
| `gate` | What the installed gate picks (`GATE_PROFILE` in `config.py`) |
| `gate-v5` | Experimental, not the installed `stage7_v5`: `stage7_v4` with the conflict scope |
| `open` | Experimental: everything you said that still holds, then the newest replies |

With `--go` you see the replies in random order without names, and pick the best. Nobody has to write down what a good
answer is. The table, every prompt and every reply are saved in `runs/`.

A message counts as kept when at least one of its sentences was sent. Left out isn't always bad: small talk is better
left out. A rule or a correction isn't.

## The open memory

The installed gate (`stage7_v7`) finds messages by the words they share with your question, and always sends the last exchange, or more while they are short. It can
still lose messages it should keep:

- **Other words.** Ask about "sending something back" a long while later, and it doesn't find "the return window is 30 days".
- **Coding projects.** Once a project has stored code files, the earlier `stage7_v5` picks for every message. It looks for your rules only when a request names a
  `.cs` file or contains code, or is a short follow-up to one that got C# files back. After "Add a save button to the profile page", it can take "Add a delete
  button to the profile page" for a repeat and never send it.

`open` ([stage7_open_memory.py](../stage7_open_memory.py)) sends all you said that still holds while it fits, whatever the
subject. Corrected values are left out. Your messages go first and the AI's replies fill the rest. It isn't installed;
try it with `talk NAME --memory open`.

It has a limit of about 2,000 tokens, or some 40 short messages. Past that it has to choose: rules and decisions that fit
your question, plus the last exchange. It can then miss a message that shares no word with your question. It also sends
more than the gate does in short conversations, up to that limit.

## Filling a session from another program

Any program, with any AI, can fill a session, one call per exchange:

```python
from kit import capture

capture("poster", "Draw our shop at sunset, in warm colours.", "A watercolour of the shop at dusk.", files=["shop.png"])
```

That is also how image generation fits in: describe the picture as the reply and name the file. `compare` then shows what
each memory would have sent to the image model. Getting new pictures with `--go` isn't built yet; it calls Ollama chat
models only.

## Your data

Git ignores `sessions/` and `runs/`, so your conversations stay on your machine. The kit reads the gate's log but never
writes to the gate's data. Prompts sent past the gate are not read.

Files the gate itself attaches to a C# request are not part of the conversation, so `compare` leaves them out.

`python3 test_offline.py` checks all of this without a model.
