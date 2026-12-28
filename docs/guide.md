# Using Doti

Overview and installation: [README](../README.en.md)

## The window

<p align="center"><img src="../assets/window-en.png" alt="The Doti window: steps and answer"></p>

Everything the terminal can do, the window can do too: chat, permission questions, mode, model and key selection, undo,
old chats, memory, tasks, MCP.

- **The dots in the message box** light up while Doti works. They move differently while it thinks, uses a tool or
  writes. Amber means it is waiting for your answer.
- **Steps:** everything Doti does appears in order above the answer. Click a step to see its result.
- **CLOUD** at the top means what you write goes to a company's server.
- **The model button** (the model's name at the top right) opens the models you can use: the ones downloaded to this
  computer and the services you added an API key for. Click one to switch. "Download a model" gets a new one; when
  it is ready, it joins the list and Doti switches to it.
- **The microphone button** turns what you say into text and sends it: [Writing by speaking](#writing-by-speaking).
- **Settings** opens as a separate page from the button at the top right: appearance, language, updates, model, API keys,
  memory, scheduled tasks, MCP servers, permission rules. Work in progress continues in the background; Esc or "Back to
  chat" takes you back.
- **Language** follows Windows; if Doti doesn't know that language, it speaks English. In Settings > General you can
  choose Turkish, English, German, Spanish, French, Portuguese (Brazil), Russian or Chinese. The model answers in that
  language too; if you write in another one, it answers in the one you wrote.
- **Appearance** follows the light or dark theme of Windows; you can choose one in Settings > General. If animations are
  off in Windows, Doti doesn't move either.
- **The close button only hides the window.** Doti keeps running in the notification area next to the clock. To quit,
  right-click its icon and choose "Exit".
- **Shortcuts:** Ctrl+Alt+N shows or hides the window, Ctrl+Alt+Esc stops the work in progress.
- **Folder:** the window starts on the Desktop and remembers the folder you choose.
- **Permission questions** can be answered only a moment after they appear, so you don't allow something by accident while
  typing elsewhere. Enter allows nothing unless you have selected a button. A long command has to be scrolled to its end
  first.
- Microsoft Edge WebView2 is required; Windows 11 comes with it.

## Writing by speaking

Press the microphone button, speak, and press it again when you are done. What you said is turned into text and sent.
Press Esc to cancel.

- **To read it first,** turn off "Send when I finish speaking" in Settings > General; the text is written in the box and
  you send it. A message you had started isn't erased, your words are added to its end. You can also speak while Doti
  works; the text then waits in the box.
- **The first time,** Doti asks before downloading the speech model (about 850 MB, once). The microphone doesn't turn on
  by itself when the download ends.
- **Your voice doesn't leave this computer and isn't written to disk.** [whisper.cpp](https://github.com/ggml-org/whisper.cpp)
  turns it into text on this computer and closes when it is done. The text is like a message you typed: with a cloud
  model, it goes there.
- **How long does it take?** If a local model is installed, this uses the graphics card like the model does, and your
  words are written in a second or two. Without a graphics card, or when its memory isn't enough, the processor does the
  work and you wait 10-15 seconds.
- **The microphone listens only after you press the button.** Hiding the window or pressing Ctrl+Alt+Esc throws the
  recording away. One recording lasts 5 minutes at most. If the time runs out or the microphone is unplugged, what you
  said until then waits in the box and isn't sent by itself.
- Doti expects you to speak the language you use it in.
- If the microphone doesn't open, "Let desktop apps access your microphone" has to be on in Windows Settings > Privacy &
  security > Microphone.

## Updates

Doti asks GitHub whether there is a new version when it starts and every 6 hours while it is open. If there is one, it
downloads the installer in the background and checks its SHA-256. After that:

- the **Update** button at the top closes Doti, installs the new version and opens it again; your chat and your unfinished
  message are kept,
- if you don't press it, the update is installed when you choose "Exit" from the icon next to the clock. Nothing is
  installed while Windows shuts down.

What you write and your files aren't sent to GitHub; as with any download, it sees your IP address and your version of
Doti. You can turn this off in Settings > General; "Check now" works even then. If Doti is also open in a terminal or in
a scheduled task, the update isn't installed; press Update again once they are closed, or leave it for the next time you
exit. 3.0.0 can't update itself: install a newer version by hand once, and your settings and chats stay. Doti run from
source is updated with `git pull`.

## Terminal

For the `doti` commands below, run this first if you installed Doti (it applies to that terminal window):

```powershell
Set-Alias doti "$env:LOCALAPPDATA\Programs\Doti\doti.exe"
```

If you run it from source, write `uv run doti` instead of `doti`.

`doti` opens the chat in the terminal. Ctrl+C stops the work in progress, `/undo` takes back the last file change, `/help`
lists the other commands. The commands also have Turkish names, and both work in every language. For a single request:
`doti -p "your request"`. No questions can be asked that way, so anything that needs permission is denied.

To use a cloud model (`openai`, `gemini`, `claude`, `grok`):

```powershell
doti key add openai
doti --provider openai
```

For another OpenAI-compatible server: `doti address http://127.0.0.1:1234/v1 model-name`

## Web

If you say "research how to prune mulberry trees and write a report to my desktop", Doti searches, reads suitable pages and
writes a report with the addresses of its sources. Search needs no key: the words go to DuckDuckGo and, if that doesn't
answer or finds nothing suitable, to Tavily, Bing and Wikipedia in turn. These services may block very frequent searches
for a while. If you add your own [Tavily](https://tavily.com) key, it is used first: `doti key add tavily`

- Pages that load their content with JavaScript or need a sign-in are opened with the browser described below.
- Only pages on the internet are opened, not addresses on your local network such as your router.
- Text on a page doesn't count as an instruction. Once a chat contains something from the internet, commands you always
  allow are asked again.
- After Doti has read a file or the output of a command, or you have pasted text or written personal information such as a
  phone number, only addresses you wrote yourself and search results are opened without asking. A malicious text could learn
  what was read from which of its links gets opened. That is why links written on a page or in a file are asked once per
  site for each message you send, and addresses the model writes itself are always asked (except in "Bypass permissions").
- Search words aren't asked: if the model searches for something it read in a file, the search service sees it. Put folders
  where you don't want that in the `local_only_dirs` list. After something in them has been read, anything that goes online
  (opening pages, searching, known commands such as `git push`, `gh`, cloud tools, e-mail, network shares) is asked in every
  mode. Doti can't see a script written by the model going online by itself.

## Browser

If you say "go to example.com and check the price of that book", "fill in this form" or "download the invoice", Doti opens
your installed Edge (or Chrome if Edge is missing or won't open) **with a separate profile**. It doesn't touch your
own Edge windows, bookmarks or sign-ins. It lists the links, buttons and fields on the page with numbers, and the
model picks a number.

- **Signing in:** Doti doesn't type passwords, verification codes or card details and removes them from the pages it reads.
  Sign in yourself in that window and write "continue"; the sign-in stays in Doti's profile
  (`%LOCALAPPDATA%\Doti\v3\tarayici`). You also solve "I'm not a robot" checks yourself.
- **Permission:** opening pages and links is free. Pressing buttons and filling in forms is asked once per site, and again
  if content from another site or a file comes in between. Buttons that buy or pay are asked in every mode.
- **Your sign-ins:** a page read in the browser counts as private towards other sites. A link that leads to another site is
  asked once per site for each message you send.
- **Downloads:** files are saved to Downloads, or to another folder if you want. An existing file is never overwritten, the
  file is marked as coming from the internet, and `/undo` deletes it. A file that may be a program is asked every time; a
  download the page starts by itself is stopped.
- **Local network:** all traffic of this window goes through Doti; your router and programs on your computer can't be opened.
- Doti doesn't upload files to sites; you choose the file in the window yourself.

## Desktop

If you say "open the calculator and multiply 47 by 89" or "look up my screen resolution in Settings", Doti uses the programs
that are open. It lists the buttons and fields of a window with numbers from the accessibility information of Windows, and
the model picks a number. Text that doesn't show up there is recognized from the screen; a screenshot is the last resort.

- **Stopping:** Ctrl+Alt+Esc stops everything. If you move the mouse, the action is broken off. If the shortcut can't be
  registered, the mouse and keyboard aren't used at all.
- **Games and FACEIT:** the desktop tools turn off while a game or anti-cheat software is running, and no mode overrides
  this. If you play a game Doti may not recognize, don't give it desktop tasks.
- **Passwords and payment:** Doti leaves these fields to you. It doesn't touch command windows, programs running as
  administrator or its own window.
- **Your open documents:** the model is turned away the first time it touches a document that already has content; if you
  asked for a new text, it is told to open an empty document. If it shows by repeating that it really means that document,
  and you allow it, it changes it.
- **Permission:** clicking and typing are asked once per program. Buttons that may spend money and permanent deletion are
  asked in every mode; deleting files, starting programs and the like are asked again even in a program you allowed.
- **Privacy:** with a cloud model, the content of the window that is read goes to that company. If your `local_only_dirs`
  list isn't empty, every reading is asked first.

## Chats and memory

A chat is saved after every step and stays when the window closes. `/resume` or `doti --resume` continues the last chat
in this folder, `/chats` lists old ones, `/chats delete` deletes. A chat that isn't opened for 90 days is deleted by
itself. A resumed chat doesn't bring back its old mode or what you allowed "for this session" back then; the mode that
is on now applies.

- **Automatic notes:** when you mention something lasting about yourself ("I'm a teacher", "always keep it short"), Doti
  notes it after its answer and knows it in later chats too. Every note is shown in the chat with an "Undo" button. Only
  what you type counts: files and pages it reads and long texts you paste don't. Passwords, cards, phone numbers, health,
  beliefs, politics and money matters aren't noted. Nothing is noted in a "local only" folder, in a chat with content
  from one, with `doti -p` or in scheduled tasks; what you type in Plan mode is looked at only after you leave that mode.
  Turn it off in Settings > Memory or with `/memory off`.
- **Notes you ask for:** say "I drink my coffee without sugar, remember that" or "forget my cat's name"; Doti asks for
  permission and does it. When a fact changes ("she is called Smoky now, update the note") the old note is overwritten;
  the permission box shows the old text too. After a page or a file has been read, these are asked in every mode.
- **Editing notes:** Settings > Memory lists them all, with who added each one and when; you can edit, delete and add. In
  the terminal: `/memory`, `/memory add`, `/memory edit`, `/memory delete`. At most 100 notes are kept.
- **Earlier chats:** you can ask "we talked about the holiday budget the other day, how much was it?"; Doti searches your
  saved chats. With a cloud model it asks before searching, because what it finds goes to that company; chats with
  "local only" content are never shown there. This can be turned off in Settings > Memory too.
- **Project instructions:** if there is a `DOTI.md` in the working folder, its content is shown and you are asked once; if
  you agree, the model always follows it in that folder. If the file changes, you are asked again.
- **Where it is kept:** everything is in `%LOCALAPPDATA%\Doti\v3\doti.db`, unencrypted. With a cloud model, your memory and
  the project instructions also go to that company. The content of a "local only" folder isn't written to memory, a `DOTI.md`
  there isn't sent to the cloud, and a chat with such content can't be continued with a cloud model.
- **Subtask:** for long research the model can give the work to a helper that can only read. What the helper reads doesn't
  fill the chat, only its result comes back. It has the same permissions as the chat.

## MCP servers

Connects tools of other programs to Doti:

```powershell
doti mcp add github npx -y @example/github-mcp
doti mcp add remote https://mcp.example.com/mcp
```

Then say its name in the chat: "list my open issues on the github server". The server is started only then and closes with
Doti. Manage servers with `doti mcp list` and `doti mcp delete NAME`.

- **If it needs a key,** don't write it into the settings file: save it with `doti key add mcp:github` and write
  `"GITHUB_TOKEN": "anahtar:github"` in the `env` or `headers` field of the server in `ayarlar.json`. The server doesn't see
  the other environment variables of your computer.
- **Permission:** every tool is asked together with the values that will be sent. If content from elsewhere, or from another
  tool of the same server, comes in between, even a tool you always allow is asked again. The path of a "local only" folder
  is asked in every mode and denied with a cloud model.
- **Its limit:** a server is a separate program. Doti checks what is sent to it but can't check what it does by itself. Add
  only servers you trust.
- If a server has too many tools, they don't all fit; list the ones you will use in the `tools` field:
  `"tools": ["search_issues"]`.

## Scheduled tasks

Say "summarize the news every morning at 9" or "remind me of the tea in 20 minutes". Creating a task is asked in every mode.
When the time comes, Windows Task Scheduler starts Doti without a window; the result appears in a small window and is saved
as a chat. If the computer is off at that time, the task runs when it is turned on.

- A task can only read and search the web. If the question says "Can write files", it can also write to the Desktop,
  Documents, Downloads and the working folder. Anything else that needs permission is denied: what you "always allow" doesn't
  apply in a task, and no program is opened.
- It uses the model that was in use when the task was created. If that is a cloud model, every run costs money.
- It doesn't run while a game is open. `/tasks` lists, `/tasks delete NO` cancels.

## Permissions

| Mode | Reading, searching the web, opening pages | Writing files, opening apps | Commands, deleting, clicking, forms |
|---|---|---|---|
| Plan | free | off | off |
| Normal | free | asks | asks |
| Accept edits | free | free in Desktop, Documents, Downloads and the working folder | asks |
| Bypass permissions | free | free | free |

Change the mode with Shift+Tab or `/mode`. "Bypass permissions" opens from the list or with `/mode bypass`, after you
confirm; starting with `doti --mode bypass` doesn't ask again. Even in that mode you are asked in four cases: a command
that may delete or move a lot (`del *.docx` in Documents, emptying the Recycle Bin, moving a whole folder) and buttons
that delete or may spend money; when the model insists on something that may come from a text it read and isn't in your
request; for that reason also a command too long to check; and anything that goes online after a "local only" folder has
been read. In the other modes, reading files that may contain passwords is asked too. Formatting a disk or deleting your
user folder is blocked in every mode. These checks are a seat belt, not a sandbox: a command that runs can do anything
your account can do.

Permanent rules are in `%LOCALAPPDATA%\Doti\v3\ayarlar.json`:

```json
{
  "local_only_dirs": ["Documents/Private"],
  "permissions": {
    "allow": ["Command(git status)", "Command[~/project](npm test)", "Write(Desktop/**)"],
    "ask": ["Write(**/*.xlsx)"],
    "deny": ["Read(Documents/Salary)"]
  }
}
```

- Kinds of rules: `Read`, `Write`, `Delete`, `Command`, `App`, `Search`, `Control`, `Screen`, `Mcp`, `Memory`. Their names in
  Doti's other languages work too; Doti itself saves them in Turkish. `deny` wins in every mode.
- An MCP tool is written with the name of its server: `Mcp(github: search_issues(*))`, or `Mcp(github: *)` for the whole
  server. In `deny`, `Mcp(github)` or `Mcp(delete_repo)` is enough.
- `Control` is for the mouse, the keyboard and clicking on web pages, `Screen` for reading a window:
  `Control(notepad.exe: *)`, `Control(example.com: *)`, `Screen(*bank*)`. A rule for opening pages is written with `Search`:
  `Search(https://example.com/*)`. In `deny` and `ask`, `http`, `https` and `www` make no difference; `allow` applies exactly
  as written. Other subdomains are written separately.
- If a folder is denied for `Read`, a command that reads or copies a folder above it with its subfolders is asked.
- `*` doesn't cross a folder boundary, `**` covers subfolders too.
- Files in `local_only_dirs` aren't sent to cloud models.
- Folder names such as `Desktop`, `Documents` and `Downloads` are understood in all of Doti's languages in `deny`, `ask` and
  `local_only_dirs` (`Dokumente`, `Загрузки`). In `allow`, only the English and Turkish names work, so changing the language
  never moves a permission to another folder.
- If the file has a mistake in it, Doti doesn't ignore the rules: it shows the mistake and doesn't open.

## Uninstalling

Windows Settings > Apps > Doti > Uninstall. Your scheduled tasks are deleted. You are asked whether to delete your chats,
settings, keys and downloaded models. If you say "No", your keys stay in Windows Credential Manager (entries with "Doti" in
their name) and the rest in the `%LOCALAPPDATA%\Doti` folder.
