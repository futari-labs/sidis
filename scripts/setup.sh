#!/usr/bin/env bash
# Prepares a Mac for sidis. Safe to rerun: a rerun changes nothing and says so.
#
# Overrides, for a private target (defaults are the real Homebrew paths):
#   SIDIS_BREW_PREFIX      Homebrew prefix                      (brew --prefix)
#   SIDIS_REDIS_CONF       where the rendered Redis config goes ($prefix/etc/redis.conf)
#   SIDIS_REDIS_DIR        Redis data directory                 ($prefix/var/db/redis)
#   SIDIS_REDIS_PORT       Redis port                           (6379)
#   SIDIS_DB_NAME          Postgres database name               (sidis)
#   SIDIS_ENV_FILE         .env location                        (<repo>/.env)
#   SIDIS_LAUNCHD_DIR      where the plist is installed         (~/Library/LaunchAgents)
#   SIDIS_LAUNCHD_LABEL    launchd label                        (dev.sidis)
#   SIDIS_SKIP_BREW=1      do not install packages or touch brew services
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

skip_brew="${SIDIS_SKIP_BREW:-0}"
if [[ -n "${SIDIS_BREW_PREFIX:-}" ]]; then
    prefix="$SIDIS_BREW_PREFIX"
elif [[ "$skip_brew" == "1" ]]; then
    prefix="/opt/homebrew"
else
    prefix="$(brew --prefix)"
fi
redis_conf="${SIDIS_REDIS_CONF:-$prefix/etc/redis.conf}"
redis_dir="${SIDIS_REDIS_DIR:-$prefix/var/db/redis}"
redis_port="${SIDIS_REDIS_PORT:-6379}"
db_name="${SIDIS_DB_NAME:-sidis}"
env_file="${SIDIS_ENV_FILE:-$root/.env}"
launchd_dir="${SIDIS_LAUNCHD_DIR:-$HOME/Library/LaunchAgents}"
label="${SIDIS_LAUNCHD_LABEL:-dev.sidis}"

[[ "$db_name" =~ ^[a-z_][a-z0-9_]*$ ]] || { echo "SIDIS_DB_NAME must match [a-z_][a-z0-9_]*" >&2; exit 1; }
[[ "$redis_port" =~ ^[0-9]+$ ]] || { echo "SIDIS_REDIS_PORT must be a number" >&2; exit 1; }
command -v uv >/dev/null || { echo "uv is required: https://docs.astral.sh/uv/" >&2; exit 1; }

source "$root/scripts/check_location.sh" "$root"

changes=0
redis_conf_changed=0
ok() { echo "ok       $*"; }
changed() { echo "changed  $*"; changes=$((changes + 1)); }

service_state() { brew services list | awk -v n="$1" '$1 == n { print $2 }'; }

ensure_package() {
    if brew list --versions "$1" >/dev/null 2>&1; then
        ok "package $1"
    else
        brew install "$1"
        changed "installed package $1"
    fi
}

ensure_service() {
    if [[ "$(service_state "$1")" == "started" ]]; then
        ok "service $1 running"
    else
        brew services start "$1" >/dev/null
        changed "started service $1"
    fi
}

enable_running_aof() {
    local cli state
    cli="$(command -v redis-cli || echo "$prefix/bin/redis-cli")"
    [[ -x "$cli" ]] || return 0
    "$cli" -p "$redis_port" ping >/dev/null 2>&1 || return 0
    [[ "$("$cli" -p "$redis_port" CONFIG GET appendonly | sed -n 2p)" == "no" ]] || return 0
    "$cli" -p "$redis_port" CONFIG SET appendonly yes >/dev/null
    for _ in $(seq 1 120); do
        state="$("$cli" -p "$redis_port" INFO persistence | tr -d '\r')"
        if grep -q '^aof_enabled:1$' <<<"$state" && grep -q '^aof_rewrite_in_progress:0$' <<<"$state" \
            && grep -q '^aof_rewrite_scheduled:0$' <<<"$state" \
            && grep -q '^aof_last_bgrewrite_status:ok$' <<<"$state"; then
            changed "switched running redis to appendonly yes so its data survives the restart"
            return 0
        fi
        sleep 1
    done
    echo "Redis did not finish its AOF rewrite; not restarting it" >&2
    exit 1
}

install_redis_conf() {
    local rendered
    rendered="$(mktemp)"
    sed -e "s|@REDIS_PORT@|$redis_port|" -e "s|@REDIS_DIR@|$redis_dir|" \
        "$root/ops/redis/sidis.conf" >"$rendered"
    if [[ -f "$redis_conf" ]] && ! grep -q '^# managed by sidis' "$redis_conf" \
        && [[ ! -e "$redis_conf.stock" ]]; then
        cp "$redis_conf" "$redis_conf.stock"
        changed "kept the stock Redis config at $redis_conf.stock"
    fi
    if cmp -s "$rendered" "$redis_conf" 2>/dev/null; then
        ok "redis config $redis_conf"
    else
        mkdir -p "$(dirname "$redis_conf")"
        cp "$rendered" "$redis_conf"
        changed "wrote redis config $redis_conf"
        redis_conf_changed=1
    fi
    rm -f "$rendered"

    mkdir -p "$redis_dir"
    if [[ "$(stat -f %Lp "$redis_dir")" == "700" ]]; then
        ok "redis data directory mode 700"
    else
        chmod 700 "$redis_dir"
        changed "redis data directory mode set to 700"
    fi
}

echo "== packages"
if [[ "$skip_brew" == "1" ]]; then
    ok "brew skipped (SIDIS_SKIP_BREW=1)"
else
    for package in postgresql@17 pgvector redis; do ensure_package "$package"; done
fi

pg_bin="$prefix/opt/postgresql@17/bin"
[[ -d "$pg_bin" ]] && PATH="$pg_bin:$PATH"

echo "== redis"
enable_running_aof
install_redis_conf
if [[ "$skip_brew" != "1" ]]; then
    if [[ "$redis_conf_changed" == "1" && "$(service_state redis)" == "started" ]]; then
        brew services restart redis >/dev/null
        changed "restarted service redis to load the new config"
    else
        ensure_service redis
    fi
    ensure_service postgresql@17
fi

echo "== postgres"
for _ in $(seq 1 30); do pg_isready -q && break; sleep 1; done
pg_isready -q || { echo "Postgres is not accepting connections" >&2; exit 1; }
exists="$(psql -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname = '$db_name'")"
if [[ "$exists" == "1" ]]; then
    ok "database $db_name"
else
    createdb "$db_name"
    changed "created database $db_name"
fi

echo "== python"
if uv sync --locked --check >/dev/null 2>&1; then
    ok "uv environment"
else
    uv sync --locked
    changed "uv sync"
fi

echo "== migrations"
export DATABASE_URL="postgresql+psycopg:///$db_name"
if uv run --locked alembic current 2>/dev/null | grep -q '(head)'; then
    ok "alembic at head"
else
    uv run --locked alembic upgrade head
    changed "alembic upgrade head"
fi
uv run --locked sidis setup-checkpointer >/dev/null
ok "checkpointer tables"

echo "== env file"
if [[ -f "$env_file" ]]; then
    ok "env file exists"
else
    pepper="$(openssl rand -hex 32)"
    (
        umask 077
        while IFS= read -r line || [[ -n "$line" ]]; do
            case "$line" in
                LOG_PEPPER=*) printf 'LOG_PEPPER=%s\n' "$pepper" ;;
                DATABASE_URL=*) printf 'DATABASE_URL=%s\n' "$DATABASE_URL" ;;
                REDIS_URL=*) printf 'REDIS_URL=redis://127.0.0.1:%s/0\n' "$redis_port" ;;
                *) printf '%s\n' "$line" ;;
            esac
        done <"$root/.env.example" >"$env_file"
    )
    chmod 600 "$env_file"
    changed "created env file with a generated LOG_PEPPER"
fi
if grep -q '^TELEGRAM_BOT_TOKEN=$' "$env_file"; then
    echo "todo     set TELEGRAM_BOT_TOKEN in $env_file"
fi

echo "== launchd"
mkdir -p "$launchd_dir"
(umask 077; mkdir -p "$root/logs")
chmod 700 "$root/logs"
log_file="$root/logs/$label.log"
(umask 077; touch "$log_file")
chmod 600 "$log_file"
plist="$launchd_dir/$label.plist"
rendered="$(mktemp)"
"$root/scripts/render_plist.sh" "$label" "$rendered"
if cmp -s "$rendered" "$plist" 2>/dev/null; then
    ok "plist $plist"
else
    cp "$rendered" "$plist"
    changed "installed plist $plist (not loaded; scripts/deploy.sh loads it)"
fi
rm -f "$rendered"

if [[ "$changes" == "0" ]]; then
    echo "no changes"
else
    echo "$changes change(s)"
fi
