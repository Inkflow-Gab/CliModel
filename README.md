# CliAI

A minimalist AI CLI. Chat with a model, let it run Python and shell commands,
and connect MCP servers — all from your terminal.

Default endpoint: `https://bansos.gratis/v1` (any OpenAI-compatible `/v1` works).

## Install

```bash
# recommended (isolated, puts `CliAI` on your PATH)
pipx install .

# or plain pip
pip install .
```

Then just type:

```bash
CliAI
```

### Termux (Android)

```bash
pkg install python git -y
git clone -b arena/271c0c57-climodel https://github.com/Inkflow-Gab/CliModel.git
cd CliModel
pip install .
CliAI
```

The core install is pure Python, so it works on Termux out of the box.
MCP support is an optional extra (`pip install ".[mcp]"`) because the `mcp`
SDK needs `pydantic-core` (Rust), which has no Android wheels — on Termux
you'd need `pkg install rust` first. Without it, CliAI still runs fine
(chat + Python execution); it just skips MCP servers.

## Update

You installed from a git checkout, so update = pull + reinstall:

```bash
cd ~/CliModel          # or wherever you cloned it
git pull
pip install --upgrade .        # pipx users: pipx install --force .
```

### "I updated but nothing changed"

Almost always a stale install, not a broken update. Check which copy is
actually running:

```bash
CliAI --doctor
```

It prints the version, the path of the code being executed, whether the
checkout has a newer version, and warns if an older copy is shadowed in
`site-packages`. The TUI header shows the version too (`CliAI  v0.2.0 · …`),
so you can see at a glance whether the new build is live.

If `--doctor` shows a stale copy:

```bash
pip uninstall -y cliai && pip install --upgrade .
```

Or skip the manual cd and do it in one line:

```bash
pip install --upgrade "cliai @ git+https://github.com/Inkflow-Gab/CliModel.git@arena/271c0c57-climodel"
```

If you used `pipx`, the equivalent is:

```bash
pipx install --force "cliai @ git+https://github.com/Inkflow-Gab/CliModel.git@arena/271c0c57-climodel"
```

Then check the version and restart CliAI:

```bash
CliAI --version
```

Your settings (`~/.cliai/config.json`), API key, and saved sessions
(`~/.cliai/sessions/`) are kept — reinstalling never wipes them.

> On Termux, run `git pull && pip install --upgrade .` the same way. Nothing
> extra is needed even if you installed the MCP extra; reinstall with
> `pip install --upgrade ".[mcp]"` to keep it.

## First run

CliAI asks for your **API key**, verifies it against `GET /v1/models`,
lists the models it found, and lets you pick one. That's saved to
`~/.cliai/config.json` — you only do it once.

## Usage

```bash
CliAI                     # open the chat (full-screen TUI)
CliAI --continue          # jump back into your last session
CliAI --session <id>      # resume a specific session
CliAI --model <name>      # use a specific model
CliAI -p "what is 2+2?"   # one-shot answer, no chat
CliAI --list-models       # verify the key and list models
CliAI --mcp <file>        # extra MCP config file
CliAI --no-mcp            # skip MCP servers
CliAI --plain             # simple line-based UI instead of the TUI
CliAI --doctor            # show which build is installed, warn if stale
```

## Interface

`CliAI` opens a full-screen, OpenCode-style TUI: header with version + model +
MCP status, a gradient rule, scrollable message history, a bordered input box,
and a status bar. Replies stream in live, tool calls show as dim blocks, and
finished answers render as Markdown.

The palette is a **pink → violet → indigo** gradient on near-black purple. All
accent colours are gradients rather than flat fills: the header logo shimmers,
the rule under it flows, and the `thinking…` indicator shifts hue as it runs.

On launch you get a short **startup animation**: the mark assembles out of
blocks, `CliAI` types itself in with the gradient flowing across it, a
"ready" check appears, then it fades out and the welcome card takes over.
It lasts about a second and never blocks input — you can type immediately.

While the model works you can watch it:

- a braille spinner in the status bar (`⠋ thinking…`)
- its **reasoning** streamed live in a dim `thinking` block (when the model
  sends `reasoning_content`, e.g. DeepSeek-style models)
- each **tool call** with a running spinner, the actual code/command it's
  about to execute, and the result when done

- `Enter` send · `Shift+Enter` newline · `Ctrl+C` stop · `Ctrl+Q` quit
- All slash commands work the same as in `--plain` mode.

### Slash-command autocomplete

Type `/` and a list of commands appears above the input box. Keep typing and
it narrows to what matches — by prefix (`/mo` → `/model`) or loosely by
spelling (`/mdl` → `/model`). Works with a real keyboard and on Termux:

| Key | Action |
| --- | --- |
| `↑` / `↓` (or `Ctrl+P` / `Ctrl+N`) | move the highlight |
| `Tab` | insert the highlighted command |
| `Enter` | insert it and run it |
| `Esc` | close the list (your text stays) |

`/mcp ` also offers `/mcp add` and `/mcp list`. The list is capped to 8 rows
with a `(3/12)` counter so it fits on a phone screen, and the selected row is
highlighted in green.

Why a TUI and not a website? MCP servers are local processes and Python
execution runs on your machine — a web page (e.g. on GitHub Pages, which is
static hosting with no backend) can't do either, and it would put your API
key in the browser. The TUI keeps everything local, where it belongs.

Inside the chat:

| Command      | What it does                                  |
| ------------ | --------------------------------------------- |
| `/help`      | show commands                                 |
| `/model`     | pick a model from a menu (type to filter)     |
| `/new`       | start a fresh session                         |
| `/continue`  | resume the last session                       |
| `/sessions`  | list saved sessions                           |
| `/mcp`       | MCP menu: add a server or show servers        |
| `/mcp add`   | add an MCP server: URL + optional Bearer auth |
| `/tools`     | list tools the model can call                 |
| `/key`       | change the API key                            |
| `/clear`     | clear the screen                              |
| `/exit`      | quit                                          |
| `!<cmd>`     | run a shell command directly (no AI involved) |

Sessions auto-save to `~/.cliai/sessions/` after every reply, so `--continue`
always picks up where you left off.

## Tools the model can use

- **`execute_python`** — runs Python code locally, returns the output.
- **`execute_bash`** — runs shell commands locally.
- **MCP tools** — anything your MCP servers expose (see below).

## MCP support

CliAI is an MCP client. It connects to every server in your MCP config,
lists their tools, and hands them to the model as function calls.

Config files (merged, later wins):

1. `~/.cliai/mcp.json`
2. `./mcp.json` (in your project folder)
3. any file passed with `--mcp <file>`

Format (same as Claude Code):

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]
    },
    "my-remote": {
      "url": "http://localhost:8000/mcp"
    }
  }
}
```

- `command` + `args` (+ optional `env`) → stdio server
- `url` → streamable HTTP server; add `"transport": "sse"` for SSE servers
- `headers` → extra HTTP headers, e.g. `{"Authorization": "Bearer <token>"}` for servers that need sign-in

No need to hand-edit JSON: in the TUI, `/mcp add` walks you through it —
server name → MCP link (URL) → transport → "does it need sign-in?" → header
name → Bearer token. It saves to `~/.cliai/mcp.json` and connects immediately.

A ready-to-run example lives in [`examples/`](examples/):

```bash
cp examples/mcp.json ./mcp.json   # demo server + filesystem + remote
CliAI
```

The demo server (`examples/mcp_server.py`) exposes `add` and `shout` tools —
ask the model to use them and watch it call `mcp__demo__add`.

## Config & env

| Location / var | Purpose |
| -------------- | ------- |
| `~/.cliai/config.json` | endpoint, API key, model, MCP servers |
| `~/.cliai/mcp.json` | MCP servers |
| `~/.cliai/sessions/` | saved chat sessions |
| `CLIAI_API_KEY` / `OPENAI_API_KEY` | API key override |
| `CLIAI_BASE_URL` | endpoint override |
| `CLIAI_MODEL` | model override |
| `CLIAI_HOME` | config dir override |

## Security note

`execute_python` / `execute_bash` run with **your** user privileges on your
machine. That's the point (the model can actually do work), but only point
CliAI at endpoints and MCP servers you trust.

## Dev

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e .
python tests/run_smoke.py   # end-to-end test against a mock API + MCP server
```
