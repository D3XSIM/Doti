<div align="center">

<img src="assets/doti.png" width="104" alt="">

# Doti

**An AI agent that runs on your own computer.**

[Website](https://dotiagent.com/) · [Download](https://github.com/D3XSIM/Doti/releases/latest) · [Guide](docs/guide.md) · [Türkçe](README.md)

<img src="assets/window-en.png" width="860" alt="The Doti window: each step it took, then the answer">

</div>

Doti runs an open-weight model (Qwen3.5 9B) by itself and gives it tools to get things done. You don't need LM Studio or
Ollama. The window speaks English, German, Spanish, French, Portuguese, Russian, Chinese and Turkish, and so does the model.

- "Create notes.txt on my desktop and write a shopping list in it"
- "Research how to prune mulberry trees and write a report with sources"
- "Open the calculator and multiply 47 by 89"
- "Summarize the news every morning at 9"

## Video

https://github.com/user-attachments/assets/64499a60-8a5c-4907-8e66-a8bc8fcf62ee

<details>
<summary>Vertical version (for phones)</summary>

https://github.com/user-attachments/assets/9233b490-13db-46bb-a737-238633600dc3

</details>

The text is in Turkish. The video starts muted; turn the sound on in the player.

Music: "Ethereal Pulse" by [Surf House Productions](https://surf-house-productions.bandcamp.com),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), shortened and edited.

## Install

1. Download the file whose name starts with `Doti-Kurulum` from the
   [latest release](https://github.com/D3XSIM/Doti/releases/latest) and run it. It doesn't need administrator rights.
2. The program isn't code-signed, so Windows may warn about an unknown publisher: choose "More info", then "Run anyway".
   You can check the file against the SHA-256 on the release page.
3. On first start Doti downloads a model and an engine that fit your computer (3.5-7 GB). An interrupted download
   continues where it stopped.

From 3.1.0 on, Doti [updates itself](docs/guide.md#updates).

**Requirements:** 64-bit Windows 10 (1809) or 11, 10 GB of free disk space. Doti suggests Qwen3.5 9B
for graphics cards with 8 GB of memory or more and the smaller Qwen3.5 4B for less; you can change it with the model button at the top right. It also runs without a graphics card, slowly.

## What it does

| | |
|---|---|
| **Files and commands** | Creates, edits, moves and deletes files (to the Recycle Bin) and runs PowerShell commands. File changes can be undone with one click. |
| **Web** | Searches, reads pages and writes reports with source links. Search needs no key. |
| **Browser** | Opens Edge with a separate profile, browses, fills in forms and downloads files. |
| **Desktop** | Finds buttons and fields in open programs by name and uses them. |
| **Memory** | Notes what you tell it about yourself and knows it in later chats. Searches earlier chats. You can see, edit and delete every note. |
| **Microphone** | Turns what you say into text and sends it. Your voice doesn't leave your computer. |
| **Tasks** | Runs scheduled tasks at the time you set. |
| **MCP** | Connects tools from other programs. |

## You stay in control

Doti asks before it changes anything. The mode decides how much it asks:

| Mode | Read and search | Write files, open apps | Commands, deleting, clicking |
|---|---|---|---|
| Plan | free | off | off |
| Normal | free | asks | asks |
| Accept edits | free | free in your main folders | asks |
| Bypass permissions | free | free | free |

- **Ctrl+Alt+Esc** stops whatever is running. While Doti uses the mouse, moving it yourself stops Doti.
- Formatting a disk or deleting your user folder is blocked in every mode. This is a seat belt, not a sandbox: a command you
  allow can do anything your account can do.
- Doti doesn't fill in passwords, verification codes or card details. It leaves the mouse and keyboard alone while
  FACEIT or a game it recognizes is running; don't give it desktop tasks while you play a game it may not know.

## Privacy and cloud models

With the local model, your messages and files don't go to an AI company. Doti only uses the internet when your task needs
it, and to ask GitHub whether there is a new version (you can turn that off). Search words go to the search service,
addresses it opens and forms you approve go to that site, and MCP calls you approve go to that server. The model may use
something from a file it read as a search word, and that isn't asked separately. For sensitive folders, set
[`local_only_dirs`](docs/guide.md#permissions) in `%LOCALAPPDATA%\Doti\v3\ayarlar.json`; once Doti has read something in them,
it asks before anything goes online.

You can also use ChatGPT, Gemini, Claude or Grok with your own API key. Your messages and the files it reads then go to that
company, the window keeps showing **CLOUD**, and the provider bills you. Doti never switches to the cloud by itself
when the local model fails. The notes in its memory go to that company with the chat too; before searching your earlier
chats, Doti asks. Keys are stored in Windows Credential Manager.

## Good to know

- A 9-billion-parameter model makes mistakes. Check the result of long, multi-step work. Measured success rates and known
  weaknesses (in Turkish): [docs/olcumler.md](docs/olcumler.md)
- The cloud connections were tested against fake servers, not yet with real accounts.

## Development

You need [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
uv run doti window
```

Tests: `uv run ruff check .` and `uv run pytest -q`. Building the installer needs
[Inno Setup 6](https://jrsoftware.org/isinfo.php): `uv run --group paket python paket/yap.py`

v2 and earlier were released as NeuroX: [v2.1.0](https://github.com/D3XSIM/Doti/releases/tag/v2.1.0). Doti doesn't touch its
data, and both can be installed side by side.

## License

[MIT](LICENSE). Licenses of the bundled libraries are in `UCUNCU-TARAF-LISANSLARI.txt` in the install folder.
