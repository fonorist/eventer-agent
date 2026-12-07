# eventer-agent

An AI event agent for Telegram group chats. Guests plan a party in the group chat and in
private chat with the bot: who brings what, the shopping list, shared expenses with
settle-up, and a private Secret Santa.

The bot runs Claude through its own agent loop and uses
[eventer-mcp](https://github.com/fonorist/eventer-mcp) as its tool layer, calling it
over MCP with each person's own token, so the server enforces every permission.

> Status: in development (task B0 of `docs/PLAN.md`). Built for a real New Year party
> on Dec 31, 2026.

## Run it locally

Needs [uv](https://docs.astral.sh/uv/).

```
uv sync
copy .env.example .env      # Windows; cp on macOS/Linux. Then put your bot token in .env
uv run --env-file .env eventer-agent run
```

Then write to your bot in a private chat in Telegram.

## Checks

```
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest --cov
```

## License

MIT
