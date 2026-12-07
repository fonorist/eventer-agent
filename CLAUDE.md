# eventer-agent — notes for Claude Code

Telegram event agent (Project 2). Claude runs in OUR agent loop; eventer-mcp (Project 1, separate
repo `D:\projects\eventer-mcp`) is the tool layer, reached over MCP (Streamable HTTP) with each
person's own token. Read `docs/PLAN.md` (decisions, architecture, tasks B0–B10) first.
George writes this code with you and must be able to explain every line in interviews: explain
non-obvious choices briefly.

## Commands
- `uv sync` — install
- `uv run --env-file .env eventer-agent run` — run the bot locally (polling; needs `.env`, see `.env.example`)
- `uv run pytest` — tests (`--cov` for coverage)
- `uv run ruff check . && uv run ruff format .` — lint + format
- `uv run pyright` — types

## Library versions — check the docs, don't trust memory
- python-telegram-bot **v22** (async; `Application`, handlers, `filters`).
- Anthropic Python SDK **v2** (Messages API, tool use, prompt caching) — from B1.
- Official MCP Python SDK **v2** (`mcp>=2.3,<3`) **client** side — from B1. v1 snippets are outdated.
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
- Handlers stay thin: read the update, call one function, reply. Logic lives in `agent/`, `accounts`,
  `features/` so it can be tested without Telegram.
- Group/identify people by Telegram user id or eventer user id, never by display name.
- No `assert` for real checks (`python -O` removes them): use `if ...: raise`.
- Tests: no network. Telegram is faked; Claude is a scripted fake in integration tests; evals with
  the real model run by hand only (they cost money).
- Test layout - every test has three blocks, each marked with a comment:
  `# Arrange` (set up), `# Act` (do ONE thing), `# Assert` (check). Leave out a block that would be
  empty. For expected errors use `# Act + Assert` with `pytest.raises`.
- Several independent checks in one test: prefer comparing a whole object (one assert, full diff).
  Otherwise use soft asserts: `from pytest_check import check` then `with check: assert ...`.
- Race/bug-reproduction tests: confirm they FAIL against the naive code (mutation check) before
  trusting them.
- Don't deploy, create accounts or send messages to real users without George's explicit OK.
- Work one task from `docs/PLAN.md` at a time; tick it only when its ✅ check really passed
  (incl. manual Telegram checks).
- On Windows the working tree is CRLF; when inspecting from Linux use `git -c core.autocrlf=true status`.
