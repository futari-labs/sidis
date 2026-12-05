---
name: verify
description: Drive the running sidis bot with fake Telegram updates against real Postgres and Redis, and check a scenario's pass predicate. Use for the live and perf boxes of any sidis PR.
---

# Verify sidis live

Run from the worktree root. Use synthetic learners only. Never put a real token or Telegram ID anywhere.

## Requirements

- Postgres on the default socket, reachable as the current OS user (superuser), and Redis on `127.0.0.1:6379`.
- `uv sync` done. The bot token in every live run is the fake `123456:TEST`.

## Run a scenario

```
uv run python -m tools.live.run <scenario>
```

The runner does all of this:

1. Creates the database `sidis_live_<worktree>`, runs Alembic, seeds the synthetic chunk.
2. Starts the fake Bot API (`tools/fake_telegram/`) on a free port.
3. Enrols synthetic learners, starts `python -m sidis` pointing `TELEGRAM_API_BASE` at the fake, and uses the Redis key prefix `live:<worktree>:`.
4. Injects the scenario's updates, checks the pass predicate against the fake's call log, Postgres, Redis and the bot log.
5. Writes `reports/live/<scenario>.json`, drops the database and deletes its Redis keys.

Exit code 0 means every check passed. A failed check, an exception, or a bot crash the scenario did not request is a failure, never "inconclusive". Read the JSON report for each check's name and detail.

## Scenarios

`slice_happy`, `slice_revise`, `slice_restart`, `slice_crash_after_send`, `prune`. List them with `uv run python -m tools.live.run --help`.

## Perf

```
uv run python -m tools.live.perf
```

200 messages from 5 synthetic learners, 3 runs. Prints p50, p95 and max per run and the median p95. It fails above 1000 ms. Clocks come from the fake server: from the `getUpdates` response that hands over the update to the matching `sendMessage`.

## Crash points

`SIDIS_CRASH_AT=<point>[:<update_id>]` makes the bot call `os._exit(137)` at that point. Points are listed in `src/sidis/crashpoints.py`. Only scenarios set it. Never put it in `.env.example` or a launchd plist.

## Fake server alone

`uv run python -m tools.fake_telegram --port 8081`, then `POST /control/inject` with `{"user_id": ..., "text": ...}` and `GET /control/calls`.
