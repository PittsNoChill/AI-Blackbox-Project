# Context Gate UI

A page in the browser for the Context Gate. Standard Python only. It uses the gate in the folder above it and changes no gate file.

```bash
cd ui
python3 server.py            # then open http://127.0.0.1:8765
```

The page only answers on the machine it runs on. If that is another computer, connect to it first, then open the same address:
`ssh -N -L 8765:127.0.0.1:8765 your-server`

## What it does

- **Chat and coding.** Talk through the gate, per project. In coding mode the reply's C# files are built and wait for your approval.
- **What was sent.** After each message you see how full the window is, and the exact text the model got.
- **Undo and clear.** A snapshot is taken before every message and before clearing a project. The last 50 are kept, and Undo goes back one step.
- **Window size.** The setting applies to this program only.
- **Which AI answers.** The local model (the default), or an outside AI with an OpenAI-style address: OpenAI, Google Gemini, OpenRouter or any
  other. The gate picks what to send in the same way for both.
- **Your own AI apps.** They can go through the gate too, see [below](#your-own-ai-apps).
- **Help.** A window that explains the page and what to do when something doesn't work.
- **Context files.** You can store and edit them per project. The gate does not read them yet.

## Your data

- It works on its own copy of the memory, `data/blackbox.db`, and of the code folders. It starts empty if the gate has no memory yet. `python3 server.py --live` uses the
  gate's own memory instead; this has not been tried yet.
- Git ignores `data/` and `live/`, so your conversations stay on your machine.
- With an outside AI, what the gate picks is sent to that service. The page says so above the message box.
- API keys are kept in `~/.config/context-gate/keys.json`, outside this folder, one per address. On Linux and macOS only your user can read the file.

## Good to know

- **The connection to outside AIs is new.** It has been tested with a stand-in, with Ollama's OpenAI-style address and with Google Gemini's free tier, not yet with a
  paid service. Claude's own API format isn't built in.
- **Don't use Gemini for coding here yet.** The gate sends two instruction messages in coding mode and Gemini loses the first, which says how to mark a file. Its code is
  then ignored. With the two joined into one it passed 34 of 35 hidden tests, but the page doesn't join them yet. Chat works.
- One reply from an outside AI can use up to 16,384 tokens, and the page has no spending limit. Set one at the service.
- Don't point "Another service" at Ollama: that address has no window setting, so Ollama picks its own. Use the local model for it.
- The speeds shown next to the window sizes were measured on one computer with a 16 GB graphics card. Yours will differ.
- A message that is being answered can't be stopped, and an undo can't be redone.
- Coding mode builds and runs model-written C# as your own user, without a sandbox.

## Your own AI apps

The program also listens at `http://127.0.0.1:8766`. An app that can be pointed at another address can use that as if it were Ollama or an OpenAI-style service:

| App talks to | Address |
| --- | --- |
| Ollama | `http://127.0.0.1:8766` |
| The local model, OpenAI-style | `http://127.0.0.1:8766/v1` |
| OpenAI, Gemini, OpenRouter | `http://127.0.0.1:8766/openai/v1`, `.../gemini/v1`, `.../openrouter/v1`, with your own key and model in the app |

- **Ordinary chat messages** get what fits from memory. Tools, pictures and everything else go straight through, unchanged.
- **What is stored:** a chat, once you send a second message in it. A single question is stored only if you press Keep in the settings.
- **Who can use it:** only programs on the same computer. Web sites are refused.
- **To turn it off:** Settings, Your AI apps, or start with `--app-port 0`.
- **This is new.** This connection has been tested with stand-ins for Ollama and an outside AI. No app has been pointed at its address yet. The [tests with Opus and Gemini](../RESULTS.md#three-models-through-the-gate) got the gate's prompts another way.

## Running in the background

On Linux, `sh start.sh` starts the program in the background and `sh stop.sh` stops it. On Windows, [ContextGate.exe](../README.md#getting-started) runs in the background by itself.

`CONTEXT_GATE_DIR` points the page at a gate in another folder.
