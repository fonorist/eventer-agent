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
# in the eventer-mcp folder
uv run eventer-mcp user create --name George          # prints a token: EVENTER_TOKEN below
uv run eventer-mcp run --transport http                # keep it running

# in this folder
uv sync
cp .env.example .env      # then fill in the values (see the comments in it)
uv run --env-file .env eventer-agent run
```

Then write to your bot in a private chat in Telegram.

## Checks

```
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest --cov
```

The integration tests start a real eventer-mcp in-process (a dev dependency from git) and
play Claude from a script: no network and no API cost.

## License

MIT
