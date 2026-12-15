# eventer-agent

An AI event agent for Telegram group chats. Guests plan a party in the group chat and in
private chat with the bot: who brings what, the shopping list, shared expenses with
settle-up, and a private Secret Santa.

The bot runs Claude through its own agent loop and uses
[eventer-mcp](https://github.com/fonorist/eventer-mcp) as its tool layer, calling it
over MCP with each person's own token, so the server enforces every permission.

> Status: in development (task B1 of `docs/PLAN.md`: the agent loop works in private chat
> for one owner). Built for a real New Year party on Dec 31, 2026.

## How it works

```
Telegram ──► bot (python-telegram-bot) ──► agent loop ──► Claude (Messages API, tool use)
                                               │
                                               └──► eventer-mcp (MCP over HTTP, this person's token)
```

One message = one agent loop: Claude asks for tools, the bot runs them on eventer-mcp
acting as the sender, gives Claude the results, and repeats until Claude answers (at most
8 steps). Tool lists are sent sorted and prompt caching is on, so repeated calls are cheap.

## Run it locally

Needs [uv](https://docs.astral.sh/uv/) and a local
[eventer-mcp](https://github.com/fonorist/eventer-mcp) in HTTP mode.

```
uv sync
cp .env.example .env      # then fill in the values (see the comments in it)

# window 1: eventer-mcp (a dev dependency), with the same admin key as the bot
uv run --env-file .env eventer-mcp run --transport http

# window 2: the bot
uv run --env-file .env eventer-agent run
```

Then write `/start` to your bot in Telegram. The owner (`OWNER_TELEGRAM_ID`) signs up
without an invite and creates the event; guests join with the host's invite link
`https://t.me/<bot>?start=<invite code>`. Each person gets their own eventer user, created
through eventer-mcp's admin endpoint; their token is stored encrypted in the bot's database.

## Hosted (Render)

The real bot runs on Render as a Docker web service (`Dockerfile`, command `eventer-agent
serve`): Telegram pushes updates to `<WEBHOOK_URL>/telegram/webhook` (checked with
`WEBHOOK_SECRET`), the bot answers in the background, and `/health` is for the keep-alive
pings. Its database is a Neon Postgres (`BOT_DATABASE_URL`), and it talks to the hosted
eventer-mcp. One instance only: each chat's order lives in memory.

The service is defined in `render.yaml` (Render -> New -> Blueprint): free plan, health check
`/health`, 200 s to finish running answers on shutdown, and deploys by hand only ("Manual
Deploy") - never while guests are chatting. `serve` refuses to start without the hosted
settings (Neon `BOT_DATABASE_URL`, an https `EVENTER_MCP_URL`, `OWNER_TELEGRAM_ID`,
`WEBHOOK_URL`, `WEBHOOK_SECRET`) instead of quietly using the local defaults.

Locally, use a second (dev) bot from @BotFather: the real one's messages go to Render, and
`run` refuses a token that has a webhook (polling would switch the hosted bot off).

## Checks

```
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest --cov
```

The integration tests start a real eventer-mcp in-process (a dev dependency from git) and
play Claude from a script: no network and no API cost.

## License

MIT
