# About
This repository is my collection of shell scripts and configuration files that
I use across various *nix machines. It takes the work out of installing
everything manually, and automatically configures everything to my preferred
workflow on both Linux, and Mac.

Feel free to copy anything you see in this repository. Credit is always welcome
but not required. I've tried to comment most of the files here to help other
readers learn from my experience. See the section on using this repository for
more details (please read before forking!). 

# Forking this repository
Please do not blindly fork this repository! I strongly recommend you read
through my dotfiles, and copy anything you like over to your own dotfiles
repository.

If you are starting from scratch (you don't have your own dotfiles repository
yet), then I recommend you do the following:

  1. Create a new dotfiles repository for yourself
  2. Copy the `./bootstrap.py` script that automates new machine setup.
  3. Create new files for each of the matching configs (`.bashrc`, `.vimrc`,
  etc) that you want, and copy over any interesting configuration settings.
  4. Modify `./bootstrap.py` to match your new setup.
  5. Continue copying what you need from my (and other peoples!) dotfile
  repositories.
  5. Profit!!

Feel free to contact me if you have questions!

# Instructions
## Registering SSH key with GitHub
Make sure to do this prior to cloning if you are on a machine that you want to
push dotfile updates from. Original instructions were copied from the [GitHub
official documentation](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/generating-a-new-ssh-key-and-adding-it-to-the-ssh-agent).

```
curl -fsSL https://raw.githubusercontent.com/smacdo/dotfiles/master/bin/generate-ssh-key | sh -s
```

## Setup

### Prerequisites

- **macOS**: install [Homebrew](https://brew.sh/) first. These dotfiles assume `brew` is already on your `PATH` and do not install it for you.

### Bootstrap

Clone the repository and run bootstrap to install the configuration files.

```
git clone git@github.com:smacdo/dotfiles.git ~/.dotfiles
cd ~/.dotfiles && ./bootstrap.py
```	

Bootstrap creates local `~/.bashrc` and `~/.zshrc` files that source the shared
files in the checkout. Installers can append settings locally. Edit the files
in the checkout for changes you want on every machine. Most other files,
including `~/.vimrc`, remain symlinks.

To upgrade, check `git diff -- .bashrc .zshrc` for lines previously added by
installers. Save machine-specific lines privately and remove them from the
checkout before rerunning bootstrap. It replaces links to the shared files
in place. You can then append your saved lines to the local files. Bootstrap
backs up an existing regular file to `.ORIGINAL` before replacing it and
leaves unrelated symlinks alone.

Bootstrap also enables git hooks (the leak guard) that block commits and pushes containing secrets or denylisted terms. Add your own private terms to `~/.config/dotfiles/commit-denylist`, which bootstrap creates as a template.

Restart or reload your shell. This step varies depending on the shell you are
using, for example on bash you should run `source ~/.bashrc` and on zsh you want
to run `source ~/.zshrc`.

`bootstrap.py` only handles symlinks, vim plugin manager, p10k, and a few other
configs — it does not install system packages. Install the tools you want with
your platform's package manager (Homebrew, apt, dnf). The optional helpers in
`tools/` install a few extras:

```
./tools/install_uv.sh             # uv (used by lint_all.py)
./tools/install_rust.sh           # rustup
./tools/install_nerd_fonts.sh     # JetBrainsMono Nerd Font (macOS/Linux)
./tools/install_powerlevel10k.sh  # zsh powerlevel10k theme
sudo ./tools/install_vscode.sh    # VS Code (Debian/Ubuntu, Fedora/RHEL/CentOS)
```

Under WSL, install the Nerd Font in Windows so the terminal application can use it.

Don't forget to tell (neo)vim to install plugins the first time you start it up
by running `:PlugInstall`.

## Coding agents

Repository-wide guidance for coding agents lives in `AGENTS.md`. Codex loads it
directly; Claude Code loads the same instructions through the import in
`CLAUDE.md`. Keep shared rules in `AGENTS.md` so the two agents cannot drift.

Tool-specific user configuration remains separate: Claude Code uses
`~/.claude/settings.json`, while Codex uses `~/.codex/config.toml`.

# Manual Configuration Notes
These notes are here because I haven't fully automated all my machine
configuration yet. Maybe I'll do that someday.

## MacOS
* Settings -> Security & Privacy -> Full Disk Access -> + "Visual Studio Code"
* Configure Terminal
  * Profiles -> Basic -> Font -> JetBrainsMono Nerd Font 11
* Install iTerm2
* Configure iTerm2
  * General -> Startup -> Window restoration policy -> Only Restore Hotkey Window
  * General -> Closing -> Quit when all windows are closed [x]
  * General -> Closing -> Confirm "Quit iTerm2" [ ]
  * Keys -> Navigation Shortcuts -> Shortcut to choose a split pane = ^ Number
  * Keys -> Hotkey -> Create a dedicated hotkey window...
  * General -> Profiles -> Default
    * Colors -> Color Presets (Smoooooth)
    * Text -> Font -> JetBrainsMono Nerd Font Regular 12
    * Text -> Use built-in Powerline glyphs [x]
    * Terminal -> Scrollback lines unlimited scrollback [x]
    * Terminal -> Flash visual bell [x]
    * Keys -> Left Option Key = Esc+a

## Meeting Reminders (next-meeting)
The `next-meeting` script shows upcoming Google Calendar meetings in the tmux
status bar. On personal machines it uses the public `gcalcli` integration when
available.

### Setup
This feature is optional. To use it, install and authenticate `gcalcli`:

1. Install: `pip install gcalcli` or `brew install gcalcli`
2. Authenticate: `gcalcli init`
3. Restart tmux or run `tmux source ~/.tmux.conf`

`bootstrap.py` does not install calendar tooling.

Run `next-meeting` with no arguments for a quick list of today's meetings.

### Configuration
Common settings are optional environment variables, set in
`~/.config/dotfiles/my_shell_profile.sh`:

| Variable | Default | Description |
|----------|---------|-------------|
| `NEXT_MEETING_SHOW` | 30 | Show in tmux when within N minutes |
| `NEXT_MEETING_WARN` | 5 | Yellow warning threshold (minutes) |
| `NEXT_MEETING_CRITICAL` | 2 | Red critical threshold (minutes) |
| `NEXT_MEETING_CACHE_TTL` | 120 | Seconds between calendar refreshes |
| `NEXT_MEETING_ALERT_AT` | 5,0 | Fire tmux alerts at these minute marks |
| `NEXT_MEETING_PROVIDER` | (unset) | Absolute path to an optional external calendar provider executable |

### External calendar provider

For a calendar source other than `gcalcli`, set `NEXT_MEETING_PROVIDER` to an
absolute executable path. The executable is trusted local code, receives no
arguments, and must print versioned JSON on stdout:

```json
{
  "version": 1,
  "meetings": [
    {
      "subject": "Project sync",
      "start": "2026-08-05T10:00:00-07:00",
      "end": "2026-08-05T10:30:00-07:00",
      "response_status": "accepted"
    }
  ]
}
```

Timestamps must include timezone offsets. `response_status` is optional and may
be `accepted`, `declined`, `tentative`, or `needs-action`. If the provider
fails, times out, or returns invalid data, `next-meeting` falls back to
`gcalcli` when available. A valid empty `meetings` list is authoritative.

## Claude Code status line
`bin/claude-status` renders the Claude Code status line — model + effort, token
usage and cost, context-window fill, working directory with git branch / Sapling
bookmark, and session duration. `bootstrap.py` points Claude Code's `statusLine`
at it.

### Configuration
Optional environment variable, set in `~/.config/dotfiles/my_shell_profile.sh`:

| Variable | Default | Description |
|----------|---------|-------------|
| `CLAUDE_STATUS_MONOREPOS` | (unset) | Space/comma-separated repo basenames whose deep paths collapse to `~/<repo>/.../<dir>` in the status line (e.g. `export CLAUDE_STATUS_MONOREPOS="monorepo bigrepo"`). |

## Claude Code state icons in tmux
When you run Claude Code inside tmux, each window tab shows a small colored Nerd
Font icon for what Claude is doing in *that* window — so a glance across your
tabs tells you which sessions are working, which finished, and which need you.
Windows with no Claude session show nothing; an idle session shows a muted grey
icon so you can still tell it's there.

The glyph carries the category and the color carries the urgency: "working"
(thinking or running a command) is one icon that shifts cyan → orange as it runs
long, so you don't have to distinguish thinking from shelling out at a glance.

| Icon state | Glyph | Color | When |
|------------|-------|-------|------|
| working | bolt | cyan → orange | thinking or running a command; turns orange once it passes `@CL_SLOW_AFTER` (30s) |
| needs your input | question | red | Claude is asking you a question (an `AskUserQuestion` prompt) and is waiting on your answer |
| needs approval | lock | magenta | Claude is blocked on a tool-permission prompt |
| waiting | clock | blue | opt-in: explicitly blocked on an external event |
| idle / present | crescent | grey | a Claude session is here but doing nothing |
| (no session) | — | — | no Claude in this window / session ended |

It's hook-driven — `bin/claude-tmux-state` pushes the state onto a per-window
tmux user option (`@claude_state`) and the `window-status-format` renders it.
No polling, no daemon, near-zero idle cost. A crashed/killed Claude can't leave a
stuck icon for long: a `Stop`/`SessionEnd` clears it, a fresh session reclaims
the window, and any leftover *transient* (busy/running) icon auto-hides after
`@CL_STALE_AFTER` (15 min).

### Setup
1. Reload tmux to pick up the rendering: `tmux source ~/.tmux.conf` (or `prefix + r`).
2. Install the hooks: `./bootstrap.py` merges the `claude-tmux-state` hooks into
   `~/.claude/settings.json` idempotently, leaving your other hooks untouched.
3. Start a *new* Claude session — hook changes only take effect in new sessions.

Requires a Nerd Font (the same one the rest of this status bar uses) and tmux
3.5a+ (the icon uses `#{e|...}` format math).

### Configuration
Tweak the `@CL_*` options near the top of the status-bar section in `.tmux.conf`
(glyphs, colors, and the two timers `@CL_SLOW_AFTER` / `@CL_STALE_AFTER`). Color
carries more signal than the glyph in a row of tabs, so the defaults lean on it.

The icon is per-*window*, so if you run two Claude sessions in two panes of the
same window they share one icon: the first one started owns it until it ends (or
its pane closes), and the second is silent. Use separate windows to see both.

## Clipboard (ccopy / cpaste)
`ccopy` copies stdin / a file (`-f`) / command-line arguments to the clipboard;
`cpaste` writes the clipboard to stdout. They work both locally and over SSH:

- **Locally** they use the native clipboard tool (`pbcopy`/`pbpaste` on macOS,
  `wl-copy`/`wl-paste` or `xclip`/`xsel` on Linux, `clip.exe`/`powershell.exe`
  on WSL).
- **Over SSH** there is no local clipboard to reach, so `ccopy` emits an
  [OSC 52](https://invisible-island.net/xterm/ctlseqs/ctlseqs.html) escape
  sequence and your *terminal* puts the text on your local machine's clipboard —
  no X11 forwarding, no extra daemon.

Copy over SSH works on most modern terminals (Ghostty, WezTerm, kitty,
alacritty, Windows Terminal, …). **Paste over SSH is best-effort**: terminals
disable OSC 52 clipboard *reads* by default (a remote host could otherwise
exfiltrate your clipboard), and tmux never forwards the read query — so remote
`cpaste` usually fails fast with a hint to use your terminal's paste
(Ctrl/Cmd-Shift-V) or a tmux paste-buffer.

### Configuration
Optional environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `CLIPBOARD_BACKEND` | `auto` | Force a backend: `native`, `osc52`, or `auto`. |
| `CLIPBOARD_PASTE_TIMEOUT_MS` | `5000` | How long `cpaste` waits for an OSC 52 read reply — covers terminals that prompt to approve the read (e.g. Ghostty/kitty); raise it over slow links. |

You can also force per-invocation with `--native` / `--osc52`, and `ccopy --clear` empties the
clipboard deliberately. Run `ccopy --help` / `cpaste --help` for the full flag and exit-code reference.

### Troubleshooting
- **tmux:** the default `set-clipboard external` already forwards copies to your
  OS clipboard. If copy does nothing, confirm `tmux show -gv set-clipboard` isn't
  `off`, and that your terminal advertises the `Ms` terminfo capability
  (otherwise add `set -ga terminal-features ',<your-TERM>:clipboard'`).
- **iTerm2:** enable *Settings → General → Selection → "Applications in terminal
  may access clipboard"* (off by default).
- **macOS Terminal.app:** no OSC 52 support — copy works locally via `pbcopy`,
  but not over SSH; use iTerm2/Ghostty/WezTerm for remote copy.
- **mosh** may drop OSC 52 sequences.

## Packages
* lesspipe

## Troubleshooting
### Exception urllib.error.URLError: <urlopen error [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate (_ssl.c:1020)>
MacOS Python installations (especially from brew, python.org) ship without bundling the system's certificate store. You will need to run the following once to initialize the certifacte store:

   open /Applications/Python\ 3.X/Install\ Certificates.command

so for Python 3.13, you'd run:

   open /Applications/Python\ 3.13/Install\ Certificates.command

Try re-running the script, and it should work.
