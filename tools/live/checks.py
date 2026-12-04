import re

from tools.fake_telegram.server import Call
from tools.live.blobs import checkpoint_blob_leaks
from tools.live.env import Check, LiveEnv

NODE_LINE = re.compile(r"node=(\w+) learner=(\S+) update_id=(\d+)")
FINAL_NODES = ["output_guard", "send", "commit"]


def node_runs(log_text: str, learner_key: str | None = None) -> dict[int, list[str]]:
    runs: dict[int, list[str]] = {}
    for node, learner, update_id in NODE_LINE.findall(log_text):
        if learner_key is None or learner == learner_key:
            runs.setdefault(int(update_id), []).append(node)
    return runs


def turn_counts(env: LiveEnv, learner_key: str) -> dict[tuple[str, str], int]:
    rows = env.query(
        "SELECT t.role::text, t.turn_status::text, count(*) FROM conversation_turn t "
        "JOIN session s USING (session_id) WHERE s.learner_key = %s GROUP BY 1, 2",
        (learner_key,),
    )
    return {(role, status): count for role, status, count in rows}


def review_rows(env: LiveEnv, learner_key: str) -> list[tuple[int, str]]:
    rows = env.query(
        "SELECT r.revision_number, r.verdict::text FROM sentinel_review r "
        "JOIN conversation_turn t ON t.turn_id = r.proposed_turn_id "
        "JOIN session s USING (session_id) WHERE s.learner_key = %s "
        "ORDER BY r.reviewed_at, r.revision_number",
        (learner_key,),
    )
    return [(revision, verdict) for revision, verdict in rows]


def session_count(env: LiveEnv, learner_key: str) -> int:
    return env.query("SELECT count(*) FROM session WHERE learner_key = %s", (learner_key,))[0][0]


TURNS_OF_LEARNER = (
    "SELECT count(*) FROM conversation_turn t JOIN session s USING (session_id) "
    "WHERE s.learner_key = %s AND "
)


def row_count(env: LiveEnv, table: str, learner_key: str) -> int:
    queries = {
        "learner_turns": TURNS_OF_LEARNER + "t.role = 'LEARNER'",
        "teacher_turns": TURNS_OF_LEARNER + "t.role = 'TEACHER' AND t.turn_status = 'DELIVERED'",
        "reviews": "SELECT count(*) FROM sentinel_review r JOIN conversation_turn t "
        "ON t.turn_id = r.proposed_turn_id JOIN session s USING (session_id) "
        "WHERE s.learner_key = %s",
    }
    return env.query(queries[table], (learner_key,))[0][0]


def tables_outside_identity(env: LiveEnv) -> list[tuple[str, str]]:
    rows = env.query(
        "SELECT schemaname, tablename FROM pg_tables "
        "WHERE schemaname NOT IN ('identity', 'pg_catalog', 'information_schema')"
    )
    return [(schema, table) for schema, table in rows]


async def telegram_id_leaks(
    env: LiveEnv, telegram_ids: list[int], redis_text: str | None = None
) -> list[str]:
    """Scan logs, Redis, tables and decoded checkpoint blobs.

    Pass `redis_text` taken while an inbox entry was present to cover inbox values.
    """
    leaks: list[str] = []
    log_text = env.log_text()
    if redis_text is None:
        redis_text = await env.redis_dump()
    for tg_id in map(str, telegram_ids):
        if tg_id in log_text:
            leaks.append(f"{tg_id} in bot log")
        if tg_id in redis_text:
            leaks.append(f"{tg_id} in redis")
        for schema, table in tables_outside_identity(env):
            hits = env.query(
                f'SELECT count(*) FROM "{schema}"."{table}" t WHERE t::text LIKE %s',
                (f"%{tg_id}%",),
            )[0][0]
            if hits:
                leaks.append(f"{tg_id} in {schema}.{table}")
    leaks.extend(checkpoint_blob_leaks(lambda sql: env.query(sql), telegram_ids))
    return leaks


def typing_precedes_each_send(calls: list[Call], chat_id: int) -> bool:
    typing = 0
    sends = 0
    for call in calls:
        if call.chat_id != chat_id:
            continue
        if call.method == "sendChatAction":
            typing += 1
        elif call.method == "sendMessage":
            sends += 1
            if typing < sends:
                return False
    return True


def check(name: str, ok: bool, detail: str = "") -> Check:
    return Check(name, ok, detail)
