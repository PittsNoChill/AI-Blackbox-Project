# The Windows program

The sources of [ContextGate.exe](../README.md#getting-started). To use the program you only need the exe. This folder is for reading how it works, or building it yourself.

| File | What it does |
| --- | --- |
| `ContextGate.cs` | The program: unpacks itself, starts the gate without a window, opens the page, and shows the icon next to the clock |
| `start_exe.py` | Starts the gate inside it. Sets the folders, the model and its address; no file of the gate is changed |
| `build.ps1` | Makes the exe |
| `app.manifest`, `licenses/` | Windows settings, and the license texts that go into `THIRD_PARTY.txt` |
| `tests/` | The checks, with a stand-in for Ollama |

## How the download is made

GitHub builds it from this repository, runs the three tests below, and publishes it on the [release page](https://github.com/PittsNoChill/AI-Blackbox-Project/releases/latest) only if they pass. The steps are in
[windows-exe.yml](../.github/workflows/windows-exe.yml). The release names the commit and links to the log of the build, which shows the same SHA-256. The branch `download` holds the same file.

Since `windows-v1.0.1`, GitHub also signs a [proof of origin](https://github.com/PittsNoChill/AI-Blackbox-Project/attestations): it ties the file's SHA-256 to this repository, the commit and the build steps. To check it with the
[GitHub CLI](https://cli.github.com): `gh attestation verify ContextGate.exe --repo PittsNoChill/AI-Blackbox-Project`. It isn't a Windows certificate, so Windows may still warn at the first start.

A new version is made by pushing a tag such as `windows-v1.1`.

## Building it

You need Windows, a clone of this repository made with Git, and Python 3.13 for Windows from [python.org](https://www.python.org/downloads/windows/). The compiler is part of Windows.

```powershell
.\build.ps1 -Python C:\path\to\Python313
```

This makes `ContextGate.exe` in this folder, from the last commit. Changes you haven't committed to the gate aren't in it. The exe includes the Python from that folder, without extra packages.
Your file won't have the same SHA-256 as the download, because every build is a little different.

If Windows doesn't allow the script to run, use `powershell -ExecutionPolicy Bypass -File build.ps1 -Python C:\path\to\Python313`.

## Checking it

Quit a running Context Gate and Ollama first, because the tests use the same addresses. The folder you give must be new. It can be deleted afterwards.

```powershell
python tests\test_exe.py ContextGate.exe C:\path\to\new_folder_1
python tests\test_new_user.py ContextGate.exe C:\path\to\new_folder_2
.\tests\test_quit.ps1 -Exe C:\full\path\ContextGate.exe -Folder C:\path\to\new_folder_3
```

The coding check needs the .NET SDK.
