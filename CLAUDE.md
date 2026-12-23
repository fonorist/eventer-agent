# eventer-agent — notes for Claude Code

Telegram event agent (Project 2). Claude runs in OUR agent loop; eventer-mcp (Project 1, separate
repo `D:\projects\eventer-mcp`) is the tool layer, reached over MCP (Streamable HTTP) with each
person's own token. Read `docs/PLAN.md` (decisions, architecture, tasks B0–B10) first.
George writes this code with you and must be able to explain every line in interviews: explain
non-obvious choices briefly.

## Commands
- `uv sync` — install
- `uv run --env-file .env eventer-agent run` — run the bot locally (polling; needs `.env`, see `.env.example`,
  and a local eventer-mcp with the same admin key: `uv run --env-file .env eventer-mcp run --transport http`
  in this folder, in another window)
- `uv run pytest` — tests (`--cov` for coverage); `tests/integration` runs a real eventer-mcp in-process
  with a scripted Claude (`tests/fakes.py`: `ScriptedClaude`, `calls`, `says`)
- `uv run ruff check . && uv run ruff format .` — lint + format
- `uv run pyright` — types

## Library versions — check the docs, don't trust memory
- python-telegram-bot **v22** (async; `Application`, handlers, `filters`).
- Anthropic Python SDK **v2** (Messages API, tool use, prompt caching). Uses httpx2. Top-level
  `cache_control={"type": "ephemeral"}` = automatic prompt caching (tools + system + messages).
- Official MCP Python SDK **v2** (`mcp>=2.3,<3`) **client** side: `Client(streamable_http_client(url,
  http_client=httpx2.AsyncClient(headers=...)))`. v1 snippets are outdated.
- The MCP client's task group wraps errors raised inside `async with Client` in an ExceptionGroup;
  `McpGateway.connect` unwraps a single one so callers can catch the real type.
Before using an API you haven't used in this repo yet, read its current docs page.

## Rules
- **Two projects, two repos.** Never edit eventer-mcp from here. If P2 needs something from the
  server, add it to "P1 asks" in `docs/PLAN.md`; it's done in the eventer-mcp repo with its own tests.
- **Identity comes from the Telegram update** (`effective_user.id`), never from message text or
  from what the model says. The model never chooses whose token is used.
- **Secrets never leave the environment**: bot token, Anthropic key, admin key, eventer tokens.
  Never in logs, git, error messages, tool results sent to the model, or chat replies.
  `Settings` fields holding secrets use `repr=False`; httpx/httpcore loggers stay at WARNING
  (Telegram URLs contain the bot token). eventer tokens are stored encrypted (from B2).
- **Group chat = allow-list of tools** (`agent/policy.py`, from B3). A new server tool is blocked in
  groups until it's classified; the guard test fails until then. Private things (Santa target,
  wishlist, notes) never go to a group.
- **Confirm before money or destructive actions** (from B4): tools with `destructiveHint` + the money
  and Santa list in the plan. Only the same person's tap, before it expires, runs the call.
- The server enforces permissions; the bot's policy only decides what may be *shown* where and what
  needs a tap. Never rely on the bot's policy alone for a permission.
- Handlers stay thin: read the update, call one function, reply. Logic lives in `agent/` (e.g.
  `agent/conversation.py`), `accounts.py`, `features/`, `music/` (S1) so it can be tested without
  Telegram.
- Logs never contain message text or tool results (private), only what was done and what it cost.
  Errors are logged by TYPE and file:line (`agent/errors.where`), never `str(error)` or a traceback:
  an error's text can carry tool arguments. No `log.exception`.
- The agent's last allowed Claude call uses `tool_choice: none`: tools never run on a step whose result
  nobody would hear about.
- Anything that changed data during an answer is in `Progress.changes` (tools not marked read-only that
  succeeded). A failed answer with changes must tell the person what was already done - a bare
  "try again" would do it twice. Same reason edited Telegram messages are ignored. A changing call is
  marked `Progress.in_flight` BEFORE it is sent: if the answer breaks off there, the server may have
  saved it, and the person is told it "may have happened". A cut-off/refused/empty answer after a change
  gets the same note.
- The tool list sent to Claude must stay byte-for-byte stable (sorted, fetched once): any change
  invalidates the prompt cache.
- Group/identify people by Telegram user id or eventer user id, never by display name.
- The system prompt is the same for everyone (cached with the tools): per-person or per-day facts
  (display name, date, chat kind) go in the `<context>` note of the user turn (`prompts.context_note`),
  the name JSON-quoted after `clean_name`. Never format a name or anything user-typed into the system prompt.
- The bot's own fixed messages live in `agent/texts.py` in en / he / ru (`texts.lang_of`: the
  letters of the message first, then Telegram's `language_code`), never as English literals in
  handlers, the front desk or the conversation. A changing tool needs plain words in
  `TOOL_WORDS`, and a tool that's gone or read-only must leave it (a test checks both ways).
- Who may talk is decided by the front desk (`front.py`) BEFORE Claude: it looks the account up once
  (`DbAccounts`, `eventer_agent/accounts.py` - outside agent/, it needs the database and encryption)
  and hands `Conversation.reply_to(incoming, account)` the `Account` (token + display name). The
  conversation never looks up accounts or reads tokens or owner ids from settings. The ONE
  exception: the music tools (`music/tools.py`, inside a Claude tool call) ask eventer-mcp as the
  host with the owner's token, through a closure wired in `cli._music` - only to learn whether he's
  in the event; nothing of that answer reaches Claude (a test checks). Connecting Spotify
  (/spotify, a pasted address) takes no chat lock: the login is global, one for the bot -
  `MusicDesk` has its own locks.
- Signing up (front.py docstring has the steps): only the owner (`OWNER_TELEGRAM_ID`) signs up
  without an invite - checked where the sign-up starts AND where the eventer user is created. A
  Person (account) exists only after `join_event` succeeded (or for the owner): a made-up code
  must never give access to Claude. The eventer user waits in the Signup row (token encrypted), so
  a refused or failed join keeps it for the next try - never create a second one. Joining calls
  `join_event` directly - no Claude call. Signing up, /reset and /forget only in private chats.
- Updates run through `bot/updates.ChatOrderedProcessor`: chats in parallel, each chat in order
  (its line is taken BEFORE any handler code and before a global slot), at most one running + one
  waiting per chat (more get "one moment"). The order lives in memory: ONE bot process only.
  `Front` also runs every entry point under its chat's lock (`Front._serial`), so it's correct on
  its own; a new entry point that reads or changes state must take it too, and never inside
  another one (not re-entrant). A handler that only sends a fixed text (`not_text`) needs none.
  Locks are per CHAT; account changes (sign-up, /forget) happen only in private chats, whose id is
  the person's id. Group chats (B3) need a per-person lock as well. Waiting Confirm actions are
  already per PERSON within a chat (`actions.py`: chat + user): keep it so in groups - A's waiting
  payment must never reach B's note or be replaced by B's proposal.
  One exception to "take the chat's lock": a notice (`notices.py`) is INSERTED into the
  recipient's history without their lock - taking it inside the tapper's would break "never inside
  another", and Turn rows are independent (at worst the notice sorts before a question that was
  being answered). A daily reminder (B9) is noted the same way, after it's sent.
- Inline "Yes" buttons carry a number (the name proposal, or when /forget was asked): an old
  button must never confirm something newer, and a /forget button expires. The handler only
  accepts the patterns in `handlers.TAPS`.
- Failure messages come from `agent/errors.failure_message` (Claude API / planner trouble incl.
  admin 429/5xx / too slow / our bug), shared by the conversation and the front desk.
- The bot's database (`db.py`) has its own SQLModel metadata (`AgentTable`): never put eventer-mcp's
  tables in it. No migrations: new tables are created at start; changing an existing table needs a
  decision first. Every DB call goes through `db.run_in_session` (one transaction, worker thread).
  History is one `Turn` row per turn (no interleaving under concurrency); /reset only sets
  `in_history = False` (rows are eval material until Jan 31), /forget deletes a person's rows.
  Postgres URLs are opened with psycopg 3 (`db.database_url`).
- Privacy never depends on the `<context>` note: Claude can be fooled about which chat it's in (a
  person can type a fake note). What may run or be shown in a group is decided by code from the
  real Telegram chat type (B3's allow-list).
- No `assert` for real checks (`python -O` removes them): use `if ...: raise`.
- Tests: no network. Telegram is faked; Claude is a scripted fake in integration tests; evals with
  the real model run by hand only (they cost money).
- Test layout - every test has three blocks, each marked with a comment:
  `# Arrange` (set up), `# Act` (do ONE thing), `# Assert` (check). Leave out a block that would be
  empty. For expected errors use `# Act + Assert` with `pytest.raises`.
- Several independent checks in one test: prefer comparing a whole object (one assert, full diff).
  Otherwise use soft asserts: `from pytest_check import check` then `with check: assert ...`.
- Anything about WHERE an error surfaces (which exception, at which line) must be tested through the
  REAL MCP client, not a fake session: the client sends from its own task, so a failed request cancels
  the caller and the error only appears when the connection closes (unwrapped by McpGateway.connect).
  A fake that raises from call() proved a fix that the real client never reached (B1 review round 4).
- Race/bug-reproduction tests: confirm they FAIL against the naive code (mutation check) before
  trusting them.
- Don't deploy, create accounts or send messages to real users without George's explicit OK.
- Work one task from `docs/PLAN.md` at a time; tick it only when its ✅ check really passed
  (incl. manual Telegram checks).
- **Claude never runs git commands that change the repo** (checkout, switch, pull, reset, commit,
  stash) from the bridge VM: it can't delete files, so git stops halfway and leaves lock files
  (2026-12-16: a `git checkout main && git pull` left the branch on an old commit with new files).
  Reading uses `git --no-optional-locks ...` (a plain `git status` writes .git/index.lock). George
  runs every branch / pull / commit command.
- Hosted = `eventer-agent serve` (web.py): webhook with a secret header, 200 at once, updates on
  python-telegram-bot's queue; ONE instance only (each chat's order is in memory). Locally =
  `eventer-agent run` (polling) with a separate DEV bot token: one bot can't have both (`run`
  refuses a token with a webhook). `ALLOWED_UPDATES` (bot/application.py) is the one list of
  update kinds for both; a new handler kind goes there (a test checks).
- **Never deploy while guests are chatting** (from Dec 20 especially): during a Render deploy the
  old and new instance overlap, and per-chat order only holds inside one process. Deploys are
  manual (`render.yaml`: autoDeployTrigger off); the old instance gets only 30 s to finish answers
  (the free plan refuses a longer shutdown delay), so a long answer running then is cut.
  The same goes for eventer-mcp: it auto-deploys on every merge to its main, which restarts it
  mid-answer - no P1 merges while guests are chatting (or turn its auto-deploy off in Render).
  Not between 10:00 and 10:10 either: the daily reminders run then (B9), and a deploy cancels a
  run mid-send (the message being sent stays noted and is lost).
- `serve` refuses local defaults (SQLite, local eventer-mcp, no owner): a new hosted setting
  that has a local default must be added to `Settings.require_hosted`.
- Database calls run in a worker thread (`db.run_in_session`): `anyio.fail_after` around one
  can't interrupt it - it waits for the thread. Postgres has driver limits (10 s connect and
  statement, `db.connect_args`); `abandon_on_cancel=True` only for writes whose late success is
  harmless (cost rows), never for sign-up steps. Test a time limit through the REAL
  `run_in_session` with a really blocked database, not an async fake.
- Confirm buttons (`actions.py`): a tap runs the STORED calls (up to 5 of one step, in order; a refusal doesn't stop the rest, a break-off does); the person sees the bot's own line for each, built from the call (`agent/confirm_text.py`) and saved in the history too, never only Claude's words. The reply after a tap uses the proposal's language (`TakenAction.lang`). After a confirmed call has run, decide the reply from what happened and write things down best effort (`Front._note` / `_finish`): an error there must never turn "done" into "something went wrong".
- Logs: `cli.NoErrorText` is on the root handler - any record with an exception keeps the first
  line of its format string (placeholders blanked) plus the error's type and place; its
  arguments, text and traceback are dropped. Records WITHOUT an exception are not touched, so
  our own lines must still log errors by type and `where()`, never `%s` of an error. The ONE
  outside text allowed in logs: Spotify's `error.message` for its 4xx answers (`SpotifyError.reason`,
  cleaned to plain characters, ≤ 120) - it says WHY Spotify refused ("Insufficient client scope"),
  which nothing else can tell us. Never add another.
- On Windows the working tree is CRLF; when inspecting from Linux use `git -c core.autocrlf=true status`.

## The host's own commands (B4g, `hosting/`)

- /newevent, /invite and the 💰 button are answered by the BOT, never by Claude (free, instant,
  exact). /newevent + /invite are in the ☰ Menu (not the keyboard - George) of the owner (set at
  startup, `bot/menus.py`) and of anyone hosting an event (handlers set that chat's menu once per
  process when a reply says `host`; `_with_host` asks eventer-mcp whenever a reply brings the
  menu). Typed, both work for everyone with an account.
- /newevent is a draft per person in a chat (`EventDraft`, 30 min): what -> when -> time -> where -> budget ->
  Create, every step skippable but the date. Each step is TYPED into the input field, which
  shows a grey example (`Reply.hint`); the keyboard under it holds only that step's quick
  answers (🎄 / 🏠), ⏭ Skip and ✖️ Cancel - no ready-made dates, times or budgets (George:
  "weird"). Taps are plain messages, so answers stay visible. A menu button, a command, /start
  or /help drops the draft; Cancel and Create bring the menu back. The time goes into the
  event's notes (eventer-mcp has no time field).
- eventer-mcp calls live in `hosting/desk.py` (HostDesk: my_events, invite, money, create) with
  plain results; Front only routes and builds replies. ✅ Create marks the draft "sent" BEFORE
  create_event goes out; no answer = "it MAY be made, check first" (never "try again"); only a
  refusal keeps the draft. create_event has its OWN time limit inside HostDesk (a third of the
  answer's): the answer's limit cancels with a BaseException that `except Exception` never
  sees, and its "took too long, try again" would invite a second event. /newevent over a
  draft left "sent" warns first. A step's button with no draft open gets "nothing open" + the
  menu, never Claude; a message that ends a draft brings the menu back with Claude's reply. A draft is per PERSON in a chat (like Confirm, for groups); a
  question ("?") ends it and goes to Claude.
- 💰 is written from list_expenses + settle_up (`hosting/money.py`) - Claude retelling debts could
  flip a direction. Directions are WORDS, never arrows ("→" isn't mirrored in a Hebrew line and
  reads backwards), and each line starts with its language's direction mark. Coming events
  first; a refused event is left out, not the whole answer. Money changes still go through ✅
  Confirm as before.
- The bot's buttons are built from what the bot knows (a tool's result), never from Claude's words
  alone: the 📤 Share button needs the code create_invite made in that answer.

## Daily reminders (B9, `reminders.py`)

- The bot's only messages nobody asked for besides the notices: the day before (where, what you
  bring, what's open), the day after (write down what you paid), 3 days after (your own settle-up), the host's
  digest 1-3 days before.
  Each person's events are read with THEIR OWN token, never someone else's; nothing goes to
  Claude; logs are counts only.
- Once per (kind, event, person, day): the `ReminderSent` row is written BEFORE the send and
  removed only if Telegram surely refused it (BadRequest - a NetworkError subclass, caught first; "chat
  not found" counts as blocked) - a timeout MAY have delivered it (kept: "maybe sent"
  beats "sent twice"), a block won't change (kept). Never send first and note after (a crash
  would send it twice). Two runs a day (10:00, 10:05): the second is the retry.
- A sent (or maybe sent) reminder goes into the person's history like a notice, so Claude knows which event a
  reply ("I'll bring Chips") is about. One refused event or person never costs the others.
  Each line starts with its language's direction mark (`money.MARK`).
- Started by the bot's own clock (`run_daily`, in `serve`): between 10:00 and 21:00 Israel time,
  once and again 5 minutes later; after a late wake-up at once. No outside service's ANSWER
  decides (cron-job.org disables failing jobs) - but on the free plan something must still WAKE
  the bot (PLAN B9). One-time messages (expenses, settle) are noted per event and catch up at a
  later run (settle: up to 7 days late): delayed, never lost, still once. Events before
  `NOT_BEFORE` (the first day of reminders) get none. `POST /cron/daily` with `X-Cron-Secret` (constant-time compare; no secret set =
  404) is an optional manual trigger - answer at once, run in the background, one at a time.

## Releases and patch notes (`releases.py`, `announce.py`)

- Every deploy of a block of changes is a VERSION (George, 2026-12-23). To release: bump
  `version` in pyproject.toml and `__version__` in `src/eventer_agent/__init__.py` (then
  `uv lock`), and add a `Release` at the END of `releases.RELEASES` with notes in en/he/ru for
  everyone and, if any, for hosts. A small fix nobody needs to hear about: `notify=False`.
  Tests fail if the version has no Release or a language is missing.
- Notes are Telegram HTML (<b>, <i>, <blockquote>; a blank line between sections) - only the
  bot's own texts are ever sent as HTML (`Reply.html`), never Claude's or a person's words.
- Notes say what's new and HOW to use it, in the guests' words (buttons, examples); never
  internals (models, fixes, refactors). George reads them before the deploy:
  `eventer-agent announce` prints who gets what (nothing sent).
- After the deploy the bot's own clock sends the notes once to everyone in at least one event
  (10:00-21:00; right after a daytime deploy, else the next morning): every release they
  haven't had (newest 3, one message per release, oldest first; each must fit 4096 UTF-16 - a
  test) - a skipped release isn't lost; not to someone who joined after a release was
  announced. Noted in `ReleaseSent` before the send and in the person's history after (as
  plain text, no tags); only people still waiting are read. /whatsnew shows the newest again. Every
  line starts with the language's direction mark (`notes()` does it).

## Music (S1, `music/`)

- The bot's own tools (`music_add`, `music_remove`, `music_playlist`) run in the bot, next to
  eventer-mcp's (`Agent(local_tools=...)`, listed AFTER the server's tools so the list stays
  stable). Never Confirm-first (George's choice: a song is harmless). `music_playlist` only reads.
- `music_remove` runs at once, so it never guesses: the asked words must cover a song's WHOLE
  title or one artist, filler words ("the", "song", "эту") aside - a name of fillers only ("The
  The") never fits; a guest is offered only their own songs, a whole-title match wins; several
  fits left -> `candidates`, Claude asks. "The last one" is the sender's
  OWN, the host's too. "Own songs only, the host any" is a rule kept ONLY in the bot
  (`EventTrack.added_by` = the Telegram user id, BigInteger; `/forget` sets it to NULL - the song
  stays, the host can still remove it). The loop passes local tools the sender's Telegram id,
  never their eventer token.
- Who may use them is asked of eventer-mcp, never decided here: `get_event` as the GUEST (a
  member?) and as the HOST with his own token (the bot's owner in that party?). Music is only for
  the host's own parties - otherwise any guest's event would make public playlists in his Spotify.
- Spotify acts as the host only: `/spotify` is owner-only; the login `state` is signed and expires;
  the refresh token is encrypted (`SpotifyLink`), the access token only in memory. Connecting again
  with the SAME account (`GET /me`) keeps the playlists; another account forgets them.
- A 404 on add/remove forgets a playlist only when `GET /playlists/{id}` is a 404 too (deleted
  in Spotify) - a 404 from a changed endpoint must never erase who added what. Then the next song
  makes a new one with the same name. A 404 while GET says it's there = `playlist_stuck` +
  `log.error` (it won't pass by itself, so never "try again").
- Guest links are fetched ONLY from the listed music sites, https only, redirects only within them,
  with a whole-fetch time limit and a size cap (`music/links.py`). Spotify share links are read for
  their first redirect, never followed. Never add a host without the same rules.
- Outside text reaches Claude here for the first time: a link's page title (cleaned, ≤ 200 chars, in
  `searched_for`) and Spotify's track names. Treat them as data like tool results; destructive
  tools still need a tap.
- B3 (groups): the music tools must join the group allow-list and its guard test like eventer-mcp's
  tools - until then the whole bot, music included, is private-chat only.

