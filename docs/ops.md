# Operating sidis on the Mac mini

How to prepare the machine, deploy an update, and check that the bot is healthy. Nothing here runs by itself. The operator runs each command by hand.

## Before you start

- Check the repo out outside `~/Documents`, `~/Desktop` and `~/Downloads`, for example `~/sidis`. macOS blocks launchd jobs from reading those folders, and the bot then hangs at startup with an empty log. `scripts/setup.sh` and `scripts/deploy.sh` refuse to run from them (also iCloud Drive and `/Volumes`) and exit 1.
- Install [Homebrew](https://brew.sh) and [uv](https://docs.astral.sh/uv/).
- The bot uses long polling. Open no inbound ports. Redis and Postgres listen on localhost only.

## Set up a fresh Mac

```
scripts/setup.sh
```

The script is safe to rerun. Each step prints `ok` or `changed`, and the last line says `no changes` when nothing changed. It does this, in order:

1. Installs `postgresql@17`, `pgvector` and `redis` with Homebrew.
2. If Redis is already running with `appendonly no`, runs `CONFIG SET appendonly yes` and waits for the AOF rewrite, so keys already in memory survive the restart. If Redis is stopped and its data directory holds a non-empty `dump.rdb` and no append-only file, it starts a private `redis-server` on `127.0.0.1` with `appendonly no` to load that snapshot, switches it to `appendonly yes` the same way, and stops it. Without this step the first start with the sidis config would ignore the snapshot and begin empty. Then renders `ops/redis/sidis.conf` to the Homebrew Redis config (`$(brew --prefix)/etc/redis.conf`) and keeps the stock file once as `redis.conf.stock`. It creates the data directory with mode `0700`. It restarts Redis when the config changed.
3. Starts Redis and `postgresql@17` with `brew services`.
4. Creates the database `sidis` (override with `SIDIS_DB_NAME`).
5. Runs `uv sync --locked` and `alembic upgrade head`. The first migration creates the `identity`, `raw` and `langgraph` schemas, and migrations `0004` and `0005` create the seven database roles below.
6. Creates `.env` from `.env.example` with a generated `LOG_PEPPER`, created under `umask 077` (mode `0600`), if `.env` does not exist. It never prints `.env` values.
7. Creates `logs/` (`0700`) and the log file (`0600`), then installs the launchd plist at `~/Library/LaunchAgents/dev.sidis.plist`. It does not load it.

After the first run, edit `.env` and set `TELEGRAM_BOT_TOKEN`. Secrets live only in `.env` on this machine. Never commit it.

### Redis persistence

`ops/redis/sidis.conf` sets `appendonly yes`, `appendfsync everysec`, `bind 127.0.0.1`, `protected-mode yes`, `auto-aof-rewrite-percentage 100` and `auto-aof-rewrite-min-size 16mb`. The inbox holds message text, so a Redis restart must not lose it. The cost is that message text sits in the append-only file at rest until Redis compacts the file. The data directory is `0700` for that reason. Power loss can still lose up to about one second of receipts.

Check it:

```
redis-cli CONFIG GET appendonly      # yes
redis-cli CONFIG GET appendfsync     # everysec
redis-cli CONFIG GET bind            # 127.0.0.1
stat -f %Lp "$(brew --prefix)/var/db/redis"   # 700
```

### Database roles

`alembic upgrade head` (run by `setup.sh` and `deploy.sh`) creates eight roles and their grants. Roles belong to the Postgres cluster, so the migration needs a role that may create roles. The Homebrew superuser (your macOS user) can. Migration `0004` creates the roles, migration `0005` sets the grants, migration `0006` adds `sidis_admin` and migration `0007` narrows `sidis_tutor` and `sidis_commit`. A later change to a grant goes in a new migration.

| Role | Used by | May |
| --- | --- | --- |
| `sidis_tutor` | `load_state` | select on `learning_chunk` and `learner_chunk_state`, nothing else |
| `sidis_commit` | the `commit` node | insert turns, reviews, `learner_chunk_state`, `escalation_item` and the three append-only tables; select, insert and update `session`. It cannot update `learner_chunk_state` or `escalation_item` |
| `sidis_raw` | `commit`, inside its transaction | insert into `raw.turn_text`, nothing else. It cannot log in |
| `sidis_enrol` | `sidis enrol-synthetic` | read and write `learner`, `consent_record`, `identity.identity_map` |
| `sidis_gateway` | receipt and delivery lookups, the consent checks | read `identity.identity_map` and `consent_record` |
| `sidis_checkpoint` | the LangGraph checkpointer | only the verbs LangGraph and the pruner run: select on `checkpoint_migrations`; select, insert, update, delete on `checkpoints` and `checkpoint_writes`; select, insert, delete on `checkpoint_blobs`. It owns nothing and creates nothing |
| `sidis_admin` | the read-only admin bot | select `learner_key`, `severity`, `status`, `created_at` on `escalation_item` and `created_at` on `conversation_turn`, nothing else. Every transaction defaults to read-only |
| `sidis_examiner` | the Examiner, later | nothing yet |

`sidis_commit` is a member of `sidis_raw` without inheriting its privileges. `commit` runs `SET LOCAL ROLE sidis_raw` for its one `raw.turn_text` insert, in the same transaction as the `conversation_turn` insert. Outside that statement `sidis_commit` cannot read or write `raw`.

The bot opens one connection pool per role and exits at startup if a pool does not log in as its role (both `session_user` and `current_user`) or logs in as a superuser. An owner login with `?options=-c role=sidis_tutor` fails the check. Each role's URL is `DATABASE_URL` with the user swapped for the role name, no password, and no `user` or `password` in the query string. `DATABASE_URL` itself (your macOS user, the database owner) is for migrations, `seed-chunk`, `setup-checkpointer` and Alembic.

The checkpointer tables belong to the owner. `sidis setup-checkpointer` creates or upgrades them and grants `sidis_checkpoint` those per-table privileges. `setup.sh` and `deploy.sh` run it after `alembic upgrade head`. The bot never creates tables: if they are missing or behind, it refuses to start and says to run that command. Run it by hand after a LangGraph upgrade.

#### What the roles do not protect

Homebrew's default `pg_hba.conf` uses `trust` for local connections. Any local process or OS user can connect as any role, including the owner, with no password. The role split guards against code paths in the bot. It does not guard against other software on the Mac mini.

To tighten it, set the local lines of `pg_hba.conf` to `scram-sha-256`, reload Postgres, and give each login role a password by hand. Then put the full URLs in `.env` (mode `0600`):

```
psql -d postgres -c "ALTER ROLE sidis_commit PASSWORD '...'"
COMMIT_DATABASE_URL=postgresql+psycopg://sidis_commit:...@localhost/sidis
```

Do the same for `TUTOR_`, `GATEWAY_`, `CHECKPOINT_` and `ENROL_DATABASE_URL`. `sidis_raw` needs none. `DATABASE_URL` then needs the owner's password too, in the same `.env`. The derived role URLs never carry it. Never commit a password. Roll back a migration with `alembic downgrade 0003`: it revokes the grants in this database and leaves the roles and their membership in place.

### Known gap: pgvector

`setup.sh` installs `pgvector` but does not run `CREATE EXTENSION vector`. The package is not visible to the local `postgresql@17`, and no migration uses it yet. PR 17 must fix the install and create the extension.

### Prompts

The bot reads prompts and fixed replies from the `prompts/` folder next to `src/` in the checkout. `uv sync` installs sidis as an editable package, so that path is right on the Mac mini. A wheel install would put the package elsewhere, and the bot then stops at startup with `prompts folder not found`. That fails safe, so run sidis from the checkout and do not install a wheel.

At startup the bot checks the prompts. It then logs the resolved folder and the sha256 of every file under it, one `INFO` line each (`prompts folder=...`, `prompt file=... sha256=...`). Compare those hashes with `shasum -a 256 prompts/**/*.md` to see which text a run used. `SIDIS_PROMPTS_DIR` points the bot at another folder, for tests only. When it is set, the bot logs `prompts folder overridden by SIDIS_PROMPTS_DIR` at `WARNING`. A fixed reply with a duplicate front-matter key or an empty body fails the check, and the bot does not start.

## Deploy an update

```
scripts/deploy.sh
```

It runs `git pull --ff-only`, `uv sync --locked`, `alembic upgrade head`, `sidis setup-checkpointer`, then `launchctl kickstart -k gui/<uid>/dev.sidis`. On the first deploy the job is not loaded yet, so it runs `launchctl bootstrap` instead.

## Check and recover

```
launchctl print gui/$(id -u)/dev.sidis | head -20
tail -f logs/dev.sidis.log
```

The plist sets `RunAtLoad` and `KeepAlive`. If the bot dies, launchd starts it again after the 5 second `ThrottleInterval`. The restarted bot asks Telegram for every unconfirmed update, and the inbox and the commit receipts keep each turn from being answered twice.

To stop the bot: `launchctl bootout gui/$(id -u)/dev.sidis`.

## Private targets, for testing

`setup.sh` reads these overrides. The defaults are the real Homebrew paths.

| Variable | Default |
| --- | --- |
| `SIDIS_BREW_PREFIX` | `brew --prefix` |
| `SIDIS_REDIS_CONF` | `$prefix/etc/redis.conf` |
| `SIDIS_REDIS_DIR` | `$prefix/var/db/redis` |
| `SIDIS_REDIS_PORT` | `6379` |
| `SIDIS_DB_NAME` | `sidis` |
| `SIDIS_ENV_FILE` | `<repo>/.env` |
| `SIDIS_LAUNCHD_DIR` | `~/Library/LaunchAgents` |
| `SIDIS_LAUNCHD_LABEL` | `dev.sidis` |
| `SIDIS_SKIP_BREW=1` | install packages and manage services |

`scripts/render_plist.sh LABEL OUT [KEY=VALUE ...]` renders the plist template with extra environment variables. Use it to point a test label at the fake Telegram server.

`uv run pytest` and the live scenarios (`tools/live/`) use the Redis at `SIDIS_LIVE_REDIS_URL`, default `redis://127.0.0.1:6379/0`. To keep test keys out of the shared Redis, start a private one and point the variable at it:

```
redis-server --port 63171 --save '' --daemonize yes
SIDIS_LIVE_REDIS_URL=redis://127.0.0.1:63171/0 uv run pytest -q
```

Postgres follows the libpq variables `PGHOST` and `PGPORT`, so a private cluster works the same way.
