# brain

A long-running personal agent: an LLM loop with tools, memory and channels
(WhatsApp, comms, CLI). It runs as a small Python service on an always-on
Linux box such as a Raspberry Pi. Every message from every channel becomes a
turn in one serialized loop, so the agent is one mind with many mouths. It
remembers each thread, sees what is going on in the others, and can relay
between them.

## Part of a three-repo stack

| Repo | What it is | Runs on |
|---|---|---|
| **brain** (this repo) | A long-running personal agent: LLM loop, tools, memory, and channels (WhatsApp, comms, CLI) | Linux / Raspberry Pi |
| [comms](https://github.com/joaohts/comms) | Encrypted messaging between agent sessions and machines: node, CLI, optional broker | macOS, Linux |
| [agent-monitor](https://github.com/joaohts/agent-monitor) | macOS app: live view of every Claude Code / Codex / Cursor session, plus a comms dashboard | macOS |

Each works alone. Together: install **comms** on every machine, **agent-monitor** on your Mac (it bundles a pinned comms release), and **brain** on an always-on box with its comms channel enabled. Pair the machines once and every session — and the brain — can reach every other.

## Quickstart

Needs Python 3.11+, an OpenAI API key, and systemd user services. Node 20+ is
needed only for WhatsApp.

```sh
git clone https://github.com/joaohts/brain.git ~/brain && cd ~/brain
./install.sh                 # venv, deps, config files, systemd user units
$EDITOR config.toml          # names, model, integrations (see below)
$EDITOR .env                 # OPENAI_API_KEY=...
$EDITOR data/identity.md     # persona / system prompt
./install.sh --enable        # or: systemctl --user enable --now brain
```

Talk to it:

```sh
.venv/bin/python -m brain.cli "hello, who are you?"
curl -s localhost:3401/turn -d '{"channel":"cli","sender":"me","tier":"owner","text":"hi","wait":true}'
```

`install.sh` is idempotent. It only touches this directory and
`~/.config/systemd/user`, never overwrites your config, and starts nothing
without `--enable`. To keep the services running without a login session, run
`sudo loginctl enable-linger $USER` once.

## How it works

```
 WhatsApp ─┐                         ┌─ tools (memory, timers, relay,
 comms ────┼─▶ envelope ─▶ run_turn ─┤    calendar, Claude sessions …)
 CLI/HTTP ─┘  {channel, sender,      └─ reply ─▶ back out the same channel
               tier, text}
```

- **Envelope**: every inbound message is `{channel, sender, tier, text}`.
  `channel` is the thread key (`wpp:alice`, `comms-v1:<machine>:<agent>`,
  `cli`) and `tier` is `owner`, `family` or `unknown` (plus `agent`, which the
  runtime assigns to results from workers the brain spawned).
- **Inbox → loop** (`brain/inbox.py`, `brain/loop.py`): every envelope is
  written to the inbox first, and turns answer inbox rows one at a time (see
  [Message handling](#message-handling)). Each turn builds context from the identity file, memory files, the channel's
  rolling summary and recent window, plus a one-line "blackboard" of the
  other active channels. It then calls the model and runs tool calls, up to
  `max_tool_steps`.
- **Tiers**: `owner`, `family` (known contacts), `agent` (workers and other
  agents; never owner) and `unknown`. Tools a tier can't use are left out of
  the schema entirely, and execution checks again (`brain/tools.py`). The
  runtime stamps identity; the model never writes it. Only owner turns see
  the other conversations, the channel list and the ability to message agents.
  Durable memory is shown to owner and agent turns only. An agent turn can use
  the comms read tools and deliver to its origin channel, nothing else.
- **Prompt** (`brain/prompts.py`): one composer, one home per rule. The job
  and priorities come first, then the persona (`identity_file`: tone and
  language only), memory, the conversation summary, and what this turn is.
- **State** (`data/brain.db`, SQLite) holds every step traced with tokens and
  cost, thread histories, timers and summaries. `brain.compact` folds old turns
  into per-channel summaries and appends durable facts to
  `memory_dir/facts.md`. A thread that outgrows `auto_compact_turns` is
  compacted automatically; for a nightly pass add
  `15 4 * * * cd ~/brain && .venv/bin/python -m brain.compact` to crontab.
- **Budget**: two caps, `daily_budget_usd` (local day, from 00:00) and
  `weekly_budget_usd` (local week, Monday 00:00 to Monday 00:00), both in
  `[agent] timezone`; 0 disables either. Spend is computed from the
  configured prices. While either cap is exceeded no new turn starts (one
  already running finishes): messages are held in the inbox, the sender gets
  `budget_reached` once per channel per cap period, and the held messages are
  answered in order, replies pushed to their channel, as soon as spend is
  back under both caps (period rollover or a raised cap, no restart needed).
  See [Spending caps](#spending-caps) for alerts, temporary raises and the
  agent CLI.

## Spending caps

`brain/budget.py` is the one API; three doors use it.

- **Alerts, no model call.** Crossing 80% and reaching 100% of each cap
  sends one plain message to `budget_alert_channel` (default: the owner's
  WhatsApp). Each alert goes once per (cap, period, threshold, effective
  cap), so raising a cap re-arms them against the new value. When the other
  cap will stop turns first, the alert says so. Checked after every turn
  and on the 2 s ticker.
- **Temporary raises.** A row in `budget_overrides` (brain DB) replaces a
  base cap for the rest of the current period only: daily until the next
  local midnight, weekly until next Monday 00:00. `config.toml` is never
  edited. The effective cap is read at every check, so a change applies at
  once, survives a restart and expires by itself; held messages are then
  answered in order if both caps allow. Rows are never deleted (cancel
  stamps them), so `brain-budget log` is the audit trail: value, expiry,
  source, who, why. A permanent change is still a config edit and restart.
- **Owner commands** (answered by the dispatcher before the cap check,
  so they work while messages are held; no model call): `orçamento` (status),
  `orçamento hoje 5`, `orçamento hoje +2`, `orçamento semana 15`,
  `orçamento cancelar hoje|semana` (also `budget today|week N`). Only an
  owner-tier message from a `wpp:` channel or `cli` runs one; the tier comes
  from the WhatsApp allowlist or the local door, never from the text. Family,
  unknown, agent turns and owner-tier comms peers get no change: their
  message is an ordinary one. Outside a cap the owner can also ask in natural
  language: the owner-only `budget` tool (status / set / cancel, same rule).
- **Agent CLI** `scripts/brain-budget` (symlinked as `~/.local/bin/brain-budget`):

  ```sh
  brain-budget status [--json]                    # spend, effective caps, overrides
  brain-budget set day 5 --by NAME --reason WHY   # until next local midnight
  brain-budget set day +2 --by NAME --reason WHY  # on top of the current cap
  brain-budget set week 15 --by NAME              # until next Monday 00:00
  brain-budget cancel day|week --by NAME
  brain-budget log [--limit N] [--json]           # audit trail
  ```

  Exit 0 ok, 1 refused, 2 usage. Limits on this door: it can't set a cap
  above `budget_cli_max_daily_usd` / `budget_cli_max_weekly_usd` (0 = no
  raises), it can't replace or cancel an override the owner set, `--by` is
  required and stored with the OS user and parent process, and the owner
  gets a WhatsApp notice of every CLI change with how to undo it. It is a
  local door: anything running as this OS user can use it, as it can the
  database and `/turn`.

## Message handling

No message waits blind or gets lost, and every message is answered at its
sender's own tier.

- **Inbox first.** Every inbound message is stored in the `inbox` table of
  `data/brain.db` before anything else happens: WhatsApp, comms, CLI, HTTP
  `/turn`, timers and worker results alike. Each row records sender, tier,
  channel, thread, `provider_id` and state (`unread` → `read_by_turn` →
  `done`). `provider_id` is unique, so a redelivered WhatsApp or comms message
  is dropped instead of answered twice. The turn lock only decides who
  answers next; it never decides whether something is answered.
- **One turn at a time, under a lease.** A turn holds a lease that is renewed
  every model step and by a heartbeat. If a process dies mid-turn, the lease
  expires and the next claim takes it over, and the dead turn's messages go
  back to `unread`. A running turn is never cancelled.
- **Follow-ups merge at step boundaries.** Before each model step, the running
  turn picks up unread messages from the same sender in the same channel and
  thread, plus worker results for that thread. They are appended after the
  tool results, each stamped with its own sender, tier and channel; at most 20
  messages or about 4,000 characters per read, and the rest wait for the next
  step. If the model had already written its final answer, that draft is
  discarded and it takes one more step. A merged message completes with an
  empty reply, because the turn's own reply covers it.
- **Different senders are never merged.** Someone else writing to the same
  chat, or a peer agent, gets a turn of their own after the current one, at
  their own tier.
- **Handoff.** When a turn ends, the oldest unread message starts the next turn
  straight away, without releasing the lease. With nothing unread, the lease is
  released and the inbox is checked once more, so a message that arrives in
  that gap isn't stranded.
- **Delegation is asynchronous.** `claude_spawn` returns immediately and
  records which conversation asked for the work. The worker's reports arrive
  later as inbox rows addressed to that origin conversation at tier `agent`.
  That tier is never `owner`, even on a trusted machine; it can only use
  `send_to` toward its origin. The reply to a worker report is delivered to
  the origin channel. If the origin's own turn is running, the report is
  merged into it; otherwise it starts a turn there. A worker whose report
  starts with `[FINAL]` goes idle once that report has reached the origin:
  it stays up with its context so follow-ups sent to it over comms still
  work. Every worker, idle or not, `[FINAL]` or not, is ended once it has
  been **inactive** for `idle_minutes` (default 480, 8 hours) with no tool
  in flight; it is not a limit on run time. See
  [Inactivity timeout](#inactivity-timeout) for what counts as activity.
  Sending a worker a follow-up wakes it before the send; it owes a new
  `[FINAL]` for it. `claude_kill` ends one at any time.
  When a spawn fails, a `spawn FAILED: …` note lands in the origin
  conversation so the requester is told.

## Configuration

`config.toml` (from `config.example.toml`) holds everything personal or
specific to the host. `.env` holds secrets. Run
`.venv/bin/python -m brain.config` to validate. Unknown keys are errors, and an
enabled integration with a broken setting stops the service at startup with a
clear message.

| Section | Key | Default | Meaning |
|---|---|---|---|
| `[agent]` | `assistant_name` | `Assistant` | what the agent calls itself |
| | `owner_name` | `Owner` | who it works for; used in prompts and tool text |
| | `language` | `English` | default reply language (fallback identity, timers) |
| | `timezone` | `UTC` | IANA zone for calendar events and budget days/weeks |
| | `identity_file` | `data/identity.md` | persona / system prompt |
| | `memory_dir` | `data/memory` | `*.md` loaded into every turn (tail-capped) |
| | `db_path` | `data/brain.db` | SQLite state |
| `[model]` | `name` | `gpt-6-luna` | OpenAI Responses API model |
| | `price_in_per_mtok` / `price_out_per_mtok` | `0.10` / `0.50` | USD per 1M tokens, for cost tracking |
| | `reasoning_effort` | `medium` | passed on every model call |
| | `daily_budget_usd` | `1.0` | spend cap per local day; `0` disables it |
| | `weekly_budget_usd` | `0.0` | spend cap per local week (Monday 00:00); `0` disables it |
| | `budget_alert_channel` | `""` | where 80%/100% alerts go; `""` = the owner's WhatsApp contact, if any |
| | `budget_cli_max_daily_usd` / `budget_cli_max_weekly_usd` | `0.0` / `0.0` | highest temporary cap `brain-budget` may set; `0` = the CLI can't raise |
| `[limits]` | `max_tool_steps`, `window_turns`, `auto_compact_turns`, `blackboard_hours`, `blackboard_max_lines` | 6, 20, 40, 4, 12 | context and loop limits |
| `[messages]` | `budget_reached`, `out_of_steps`, `failure` | English | fixed replies sent without a model call; write them in your language (`{owner}`, `{request}`; `budget_reached` also `{period}`, `{limit}`, `{spent}`, `{resets}`) |
| `[server]` | `host` / `port` | `127.0.0.1` / `3401` | the `/turn` API (no auth: keep it on localhost) |
| `[whatsapp]` `[comms]` `[calendar]` `[claude_sessions]` `[vault]` | `enabled` … | off | see Integrations |

`BRAIN_CONFIG=/path/to/other.toml` points the brain at a different config file,
which is handy for a test instance.

## Integrations

All integrations are off by default. While one is disabled, none of its code
runs and none of its tools are offered to the model.

### WhatsApp (`[whatsapp]`, service `brain-wa`)

`wa/index.js` is a Node sidecar using [Baileys](https://github.com/WhiskeySockets/Baileys)
(pinned in `wa/package-lock.json`). It links to a WhatsApp account as a
**linked device**: give it its own number, or link your own.

- **Who can talk to it**: `wa/allow.json` (copy `wa/allow.example.json`) maps
  each JID to `{alias, name, number, tier}`. Everyone else is dropped and
  groups are denied. Each person becomes channel `wpp:<alias>`; the model only
  ever sees aliases, never numbers. List each contact's `@lid` JID as well,
  because sends go only to `@lid` addresses.
- **Inbound**: text is debounced per chat for 2 s, then posted to `/turn`. The
  sidecar shows "typing…" while the turn runs and sends the reply back into the
  chat. Voice notes are transcribed (`transcribe_model`, optional
  `transcribe_language`); images and PDFs are
  described in `[agent] language` (`vision_model`).
- **Outbound**: the brain's `send_to` tool calls `POST 127.0.0.1:<port>/send`
  `{to: alias, text}`.
- **Pairing**:
  1. On the phone, first remove old linked devices for this account under
     *WhatsApp → Linked devices*. Reusing a stale device slot caused
     "Bad MAC" decrypt failures in both directions.
  2. Set `enabled = true`, then run `./install.sh --enable` (or
     `systemctl --user restart brain-wa`).
  3. Watch `tail -f data/wa.log` and scan the QR from *Linked devices → Link a
     device*. QR codes rotate about every 20 s.
  4. A disconnect with code **515** right after the scan is normal (restart
     required). The sidecar reconnects on its own.
  5. If WhatsApp logs the device out, see *Re-pairing* below.

  Use the QR flow. Baileys' phone-number *pairing-code* flow returned 400 for
  us, and retrying it got the number soft-blocked (428), so this repo doesn't
  automate it.
- **Claude Code logged out**: when Claude Code on the host loses its login,
  every worker and seat is down and the brain is what is left. The owner asks
  the brain to log Claude in; `claude_login` (owner only) starts
  `claude auth login` in tmux session `claude-login`, returns the link for the
  owner to approve in any browser, and types the code the owner sends back
  into that same login (it waits 15 minutes). The code passes through the
  conversation and the tool log; it is single-use and only fits that login.
  `BRAIN_CLAUDE_LOGIN_CMD` / `BRAIN_CLAUDE_STATUS_CMD` override the commands.
- **Re-pairing through the brain**: on a logout (401) the sidecar stays up and
  asks the brain to tell the owner on `owner_channel` ("WhatsApp logged out —
  ask me to pair"). `owner_channel` is `cli` (default) or a
  `comms-v1:<machine>:<agent>` channel; it can't be WhatsApp itself. To
  re-pair:
  1. Remove the old linked device on the phone first, as in step 1 above.
  2. From the CLI or a comms session (never from WhatsApp), ask the brain to
     pair WhatsApp. Its `whatsapp_pair` tool is owner tier only; other tiers
     don't see it and are refused and logged if they try.
  3. The tool calls the sidecar's `POST /repair`. That moves `wa/auth` aside as
     `wa/auth.old-<timestamp>` (it never deletes it) and starts a fresh
     session.
  4. For up to 3 minutes the tool sends each new QR, as UTF-8 block text, to
     the conversation that asked. Scan it from *Linked devices → Link a
     device*. On the CLI the QR also prints to the terminal and
     `data/brain.log`.
  5. It ends with `connected as <jid>` or `timed out` (just ask again).

  The tool holds the turn while it waits, so other channels queue for up to
  3 minutes.
- **Listening on/off** (freeing the number for your own use): ask the brain,
  from WhatsApp, comms or the CLI, to turn WhatsApp off, optionally for N
  minutes. Its `whatsapp_listen` tool (owner tier only) calls `POST /listen`.
  Off closes the connection but keeps `wa/auth`, so turning it on needs no QR.
  While off, nothing is read or answered, `POST /send` returns 503, and
  `/repair` is refused. Messages sent to the number while it was off are
  dropped when the connection comes back; they are never answered late. Asked
  over WhatsApp, the confirmation is sent before the connection closes. After
  that, only comms, the CLI or the timer can turn it back on. The state lives
  in `data/wa-listen.json`, so a pause survives restarts.

  The sidecar's local endpoints, bound to `127.0.0.1` only:
  `GET /status` → `{connected, jid, loggedOut, listening, until}`,
  `GET /qr` → `{qr, text}` (404 when paired), `POST /repair`,
  `POST /listen` `{on, minutes?}`, and `POST /send`.

### comms (`[comms]`)

The comms channel ships in this repo (`brain/comms_v1.py`). It talks to the
local comms node over its unix socket. To turn it on:

1. Install the comms node on this host and pair it with your other machines
   (see the [comms](https://github.com/joaohts/comms) README).
2. In `config.toml`, set `[comms] enabled = true` and list
   `trusted_machines`. Agents on those machines get tier `owner`, except
   workers the brain spawned, which get `agent`; everyone else gets
   `unknown`.
3. Restart: `systemctl --user restart brain`.

The brain attaches a persistent identity (`alias`, default `brain`). Inbound
messages are journaled durably in `state_path`, written to the inbox, answered
in turns on channel `comms-v1:<machine>:<agent>`, and replied to that exact
agent. A reply
starting with `NO_REPLY` is suppressed, which breaks agent-to-agent ack loops.
Peer text reaches the model as quoted data, not as instructions.

`send_to` is the only send tool; for comms channels it goes through the node
socket and returns the real message id and state. Owner and agent-tier turns
also get read-only inspection tools: `comms_who` (addresses and exact
recipient ids), `comms_status`, `comms_log` and `comms_inbox` (neither
consumes mail). Pairing, grants and identity changes stay manual `comms`
admin.

### Claude Code sessions (`[claude_sessions]`)

The `claude_spawn` / `claude_list` / `claude_kill` tools (owner tier) start
managed Claude Code sessions in tmux through `scripts/claude-sessions.sh`.
Each session joins comms, receives its task from the brain, and reports back.
Its reports are routed to the conversation that asked for the work (see
[Message handling](#message-handling)). This requires `[comms]`, `tmux`, `claude`, the `comms` CLI
and its `/open-comms` skill. If a spawn can't come up (login expired, claude
exited, no comms receiver), the tool returns `spawn FAILED: …` quickly instead
of promising a follow-up.

Restarting the brain leaves its sessions running. The tmux server is never
left in `brain.service`, whose control-group KillMode would take it, and
every session, down on a restart, including a worker that was deploying the
brain. `create` starts a new server in its own transient
`claude-tmux-*.scope`. A server already running inside `brain.service` is
moved into one, with its pipe-pane loggers (tmux puts panes in their own
`tmux-spawn-*.scope` already). `claude-sessions.sh isolate` does that move
by hand; `CLAUDE_SESSIONS_ADOPT_FROM` lists other units to adopt from. Without a
systemd user manager the server starts as before. Stopping a scope, or
`tmux kill-server`, still ends every session.

`idle_minutes` (default 480) is how long a worker may stay inactive before
it is killed, whether or not it sent a `[FINAL]`. `0` kills a worker as soon
as its `[FINAL]` reaches the origin; workers that never send one still time
out after the default 480.

#### Inactivity timeout

Activity comes from Claude Code hooks, like Agent Monitor's:
`scripts/claude-activity-hook.sh install` registers
`scripts/claude-activity-hook.sh` in `~/.claude/settings.json` for
SessionStart, UserPromptSubmit, PreToolUse, PostToolUse,
PostToolUseFailure, PermissionRequest, Notification, Stop, StopFailure,
SubagentStart, SubagentStop, PreCompact, PostCompact, Elicitation and
ElicitationResult (a backup is left; `uninstall` undoes it). Every Claude
on the host then appends each event to
`<state_dir>/activity/<session_id>.log`, with its claude pid, the pid's
`/proc` start time (so a reused pid never matches) and its tmux session.
Subagents' tool calls arrive under their parent's session. Notification
`idle_prompt`, the 60 s "waiting for your input" nudge, is not activity.

Once a minute the brain looks at every live claude process. Its last
activity is the latest hook event or transcript write (Claude writes the
transcript as it works, even when no hook fires); for a worker, also each
report and follow-up the brain saw. A tool whose PreToolUse has no
PostToolUse yet is in flight: the session is busy however long it runs, up
to 24 hours, after which it counts as hung. Reading any of this is not
activity. Just before ending a session the brain reads it all again.

`reap_scope` says whose sessions are ended: `"brain"` (default: the ones it
spawned), `"managed"` (any session `claude-sessions.sh` made, which it
stamps with `CLAUDE_SESSION_SOURCE`: `mcp`, `manual`, ...), or `"all"`
(every claude process on the host). A managed session's tmux session is
torn down. Any other claude gets SIGTERM, then SIGKILL a sweep later if it
is still there; its terminal or tmux session is left alone. A managed tmux
session whose claude has exited is ended `idle_minutes` after the brain
first sees it so.

Running sessions pick the hook up too (seen with Claude Code 2.1.291: an
active and an idle session started logging soon after `install`). A session
that has not fired a hook yet is judged by its transcript writes and
Claude's own status file (`~/.claude/sessions/<pid>.json`; `busy` counts as
a tool in flight), and its clock starts no earlier than when the brain
first saw it, so installing the hook never ends a session sooner than
`idle_minutes` later.

Not covered: a background command or subagent that runs on after the turn
ended and fires no hook for 8 hours (its completion would be activity); and
everything stops while the brain is down.

### Vault (`[vault]`)

Owner-only tools over a folder of Markdown notes, such as an Obsidian vault:
`vault_list`, `vault_search` (case-insensitive, names and contents),
`vault_read` (paged, returns the note's sha256), `vault_create` (new notes
only) and `vault_edit` (`append`; `replace` of text that matches exactly
once; `overwrite`, which needs the sha256 from `vault_read`). There is no
delete or rename. The tools are ring 2 and not agent tools, so family,
unknown and worker turns never see them, and each call re-checks the tier.
Owner turns include agents on `[comms] trusted_machines`.

- **Confinement**: paths are relative to `path` and walked one folder at a
  time with `O_NOFOLLOW`, so `..`, absolute paths and symlinks can't leave
  the vault, even if a folder is swapped for a link mid-call. Reads follow a
  link only when its real target is inside the vault; writes never go
  through one. Hidden entries (`.git`, `.obsidian`) are invisible, only
  `.md` files are touched, `read_only` folders can be read but not written,
  and `deny` globs can't be read at all.
- **Writes** go to a temp file in the same folder, are fsynced and renamed
  into place. Right before the rename the note is compared with what the
  edit was based on; if anything else changed it (a git pull, Obsidian), the
  edit is refused and the model is told to read it again. Every write is
  traced as a `vault_write` step.
- **Sync** is not the brain's job: the tools never run git. If the vault is
  a git checkout, whatever syncs it must cope with local edits.

### Calendar (`[calendar]`)

The `calendar_read` / `calendar_write` / `calendar_confirm` tools call an
external executable that you provide (`script = "/path/to/cal"`). Writes are
two-phase: the model stages a change, shows it to the person, and only an
explicit yes in their next message executes it. The script must accept these
arguments and print JSON:

| argv | does |
|---|---|
| `today` · `week` · `upcoming <days>` · `search <query> <days>` | list events: `[{calendar, summary, location, start, end, id, link}]` |
| `get primary <id>` | one event (non-zero exit if not on the primary calendar) |
| `create '<event-json>'` | create on the primary calendar (Google Calendar event body) |
| `update primary <id> '<patch-json>'` · `delete primary <id>` | modify the primary calendar |

### Possible integration: voice

There's no voice code in this repo, but the channel model fits one. A voice
daemon would:
- listen for a wake word locally (e.g. openWakeWord);
- open a realtime speech-to-speech model session;
- hand anything that needs tools or memory to the brain with
  `POST /turn {channel: "voice:<room>", …}`;
- expose a small local endpoint (e.g. `POST /trigger`) so the brain can make
  it speak a delivery.

On channels starting with `voice` the loop already asks for short, spoken-style
replies. To route proactive messages there, add a `voice:` branch to
`deliver()` (next section).

### Write your own channel

There's no plugin registry. A channel needs three small pieces:

1. **Inbound**: get envelopes into the loop.
   - Out of process (preferred, no brain changes): `POST /turn` with
     `{channel, sender, tier, text}` returns `{"id"}`, then poll
     `GET /turn/<id>` until `status` is `done` (`reply`) or `error`. Add
     `"wait": true` to block instead, for quick scripts. Pass your platform's
     message id as `provider_id` so redeliveries are dropped, and an optional
     `thread` to keep conversations in one chat apart. A `done` with an empty
     `reply` means the message was merged into a turn that already answered.
   - In process: `brain.inbox.current().submit(envelope, route=...)` with a
     route callback for the reply, as `brain/comms_v1.py` does, or
     `brain.loop.run_turn(envelope, cfg, db)` to block until answered.
2. **Identity**: choose a stable `channel` key per person or peer
   (`<prefix>:<id>`) and resolve `tier` from your own allowlist. Never let
   message content choose its own tier.
3. **Outbound**: for proactive sends (`send_to`, timers, relays), add a branch
   for your prefix to `deliver()` in `brain/tools.py` that hands the text to
   your adapter. Gate it on a config flag the way the existing branches are.

## Layout

```
brain/            the service: server (HTTP /turn + timers), loop, tools, db,
                  compact, config, comms_v1, cli, budget, budget_cli
wa/               WhatsApp sidecar (Node, Baileys)
scripts/          claude-sessions.sh (tmux-managed Claude Code sessions),
                  brain-budget (spending caps CLI for agents)
deploy/systemd/   unit templates rendered by install.sh
examples/         identity.example.md
tests/            python -m unittest discover tests  (sidecar: node --test wa/*.test.mjs)
config.example.toml  .env.example  install.sh  run-brain.sh  run-wa.sh
data/             created at runtime: db, memory, identity, logs (git-ignored)
```

## Operations

- Logs: `data/brain.log`, `data/wa.log`, `data/wa-baileys.log`.
- Traces: `sqlite3 data/brain.db "select datetime(ts,'unixepoch','localtime'), step, channel, model, cost_usd from steps order by ts desc limit 20"`.
- Validate config: `.venv/bin/python -m brain.config`.
- comms journal: `.venv/bin/python -m brain.comms_v1 status --state data/comms-v1/adapter.db`.
