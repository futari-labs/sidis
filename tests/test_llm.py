import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import redis.asyncio as aioredis
import sentry_sdk
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import SendMessage
from aiohttp import web
from langfuse.langchain import CallbackHandler
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import async_sessionmaker

from sidis.admin.enrol import SYNTHETIC_TELEGRAM_IDS, enrol_synthetic
from sidis.db.seed import seed_synthetic_chunk
from sidis.db.session import Role
from sidis.gateway.identity import log_id
from sidis.llm import (
    CostCapExceeded,
    DailyCostLedger,
    FakeProvider,
    LLMClient,
    LLMOutputInvalid,
    LLMRequest,
    Message,
    ProviderReply,
    Scripted,
)
from sidis.observability import (
    REDACTED,
    ObservabilitySettings,
    init_observability,
    learner_scope,
    scrub,
    turn_metadata,
)
from tests.conftest import REDIS_PREFIX
from tests.graph.conftest import split_role_graph

ROOT = Path(__file__).resolve().parents[1]
PREFIX = f"{REDIS_PREFIX}llm:"
TELEGRAM_ID = SYNTHETIC_TELEGRAM_IDS.start + 4242
HMAC_OF_ID = log_id("test-pepper", TELEGRAM_ID)


class Answer(BaseModel):
    text: str
    score: int


ASK = [Message(role="user", content="explain pressure")]


def usd(value: str) -> Decimal:
    return Decimal(value)


def client_with(
    redis: aioredis.Redis, script: list[Scripted], cap: str, now: datetime | None = None
) -> tuple[LLMClient, FakeProvider]:
    provider = FakeProvider(script)
    clock = (lambda: now) if now else _utc_now
    ledger = DailyCostLedger(redis, PREFIX, usd(cap), clock)
    return LLMClient(provider, ledger), provider


def _utc_now() -> datetime:
    return datetime.now(UTC)


async def test_call_under_the_cap_returns_the_validated_model(
    redis_client: aioredis.Redis,
) -> None:
    client, provider = client_with(
        redis_client, [Scripted(reply=Answer(text="p = F/A", score=3), cost_usd=usd("0.40"))], "1"
    )
    answer = await client.complete(ASK, Answer)
    assert answer == Answer(text="p = F/A", score=3)
    assert provider.requests[0].output_schema["properties"].keys() == {"text", "score"}


async def test_call_that_would_cross_the_cap_is_blocked_before_it_runs(
    redis_client: aioredis.Redis,
) -> None:
    reply = Answer(text="x", score=1)
    client, provider = client_with(
        redis_client,
        [Scripted(reply=reply, cost_usd=usd("0.60")), Scripted(reply=reply, cost_usd=usd("0.50"))],
        "1",
    )
    await client.complete(ASK, Answer)
    with pytest.raises(CostCapExceeded) as blocked:
        await client.complete(ASK, Answer)
    assert blocked.value.spent == usd("0.6")
    assert len(provider.requests) == 1


async def test_call_that_lands_exactly_on_the_cap_is_allowed(
    redis_client: aioredis.Redis,
) -> None:
    reply = Answer(text="x", score=1)
    client, _ = client_with(
        redis_client,
        [Scripted(reply=reply, cost_usd=usd("0.5")), Scripted(reply=reply, cost_usd=usd("0.5"))],
        "1",
    )
    await client.complete(ASK, Answer)
    await client.complete(ASK, Answer)


async def test_spend_survives_a_restart(redis_client: aioredis.Redis) -> None:
    reply = Answer(text="x", score=1)
    first, _ = client_with(redis_client, [Scripted(reply=reply, cost_usd=usd("0.9"))], "1")
    await first.complete(ASK, Answer)
    restarted, provider = client_with(
        redis_client, [Scripted(reply=reply, cost_usd=usd("0.2"))], "1"
    )
    with pytest.raises(CostCapExceeded):
        await restarted.complete(ASK, Answer)
    assert provider.requests == []


async def test_actual_cost_above_the_estimate_blocks_the_next_call(
    redis_client: aioredis.Redis,
) -> None:
    reply = Answer(text="x", score=1)
    client, _ = client_with(
        redis_client,
        [
            Scripted(reply=reply, cost_usd=usd("0.9"), estimate_usd=usd("0.1")),
            Scripted(reply=reply, cost_usd=usd("0.2")),
        ],
        "1",
    )
    await client.complete(ASK, Answer)
    with pytest.raises(CostCapExceeded):
        await client.complete(ASK, Answer)


async def test_a_new_utc_day_starts_with_no_spend(redis_client: aioredis.Redis) -> None:
    reply = Answer(text="x", score=1)
    day = datetime(2026, 12, 5, 23, 0, tzinfo=UTC)
    today, _ = client_with(redis_client, [Scripted(reply=reply, cost_usd=usd("1"))], "1", day)
    await today.complete(ASK, Answer)
    tomorrow, _ = client_with(
        redis_client, [Scripted(reply=reply, cost_usd=usd("1"))], "1", day + timedelta(hours=2)
    )
    await tomorrow.complete(ASK, Answer)


class ProviderDown(Exception):
    pass


class DownProvider:
    def estimate_cost(self, request: LLMRequest) -> Decimal:
        return usd("0.4")

    async def complete(self, request: LLMRequest) -> ProviderReply:
        raise ProviderDown


async def test_a_failed_provider_call_releases_its_reservation(
    redis_client: aioredis.Redis,
) -> None:
    ledger = DailyCostLedger(redis_client, PREFIX, usd("1"))
    earlier, _ = client_with(
        redis_client, [Scripted(reply=Answer(text="x", score=1), cost_usd=usd("0.3"))], "1"
    )
    await earlier.complete(ASK, Answer)
    before = await ledger.spent()
    assert before == usd("0.3")
    with pytest.raises(ProviderDown):
        await LLMClient(DownProvider(), ledger).complete(ASK, Answer)
    assert await ledger.spent() == before


async def test_reply_that_does_not_match_the_model_is_rejected_but_still_billed(
    redis_client: aioredis.Redis,
) -> None:
    client, _ = client_with(redis_client, [Scripted(reply='{"text": 3}', cost_usd=usd("0.3"))], "1")
    with pytest.raises(LLMOutputInvalid):
        await client.complete(ASK, Answer)
    assert await DailyCostLedger(redis_client, PREFIX, usd("1")).spent() == usd("0.3")


def test_scrub_redacts_telegram_keys_and_hmacs_and_keeps_the_learner_key() -> None:
    payload = {
        "learner_key": "lrn_abc",
        "telegram_user_id": TELEGRAM_ID,
        "chat": {"chat_id": TELEGRAM_ID},
        "text": f"hash {HMAC_OF_ID} and Re = 1000000",
    }
    assert scrub(payload) == {
        "learner_key": "lrn_abc",
        "telegram_user_id": REDACTED,
        "chat": {"chat_id": REDACTED},
        "text": f"hash {REDACTED} and Re = 1000000",
    }


class Capture:
    """A local stand-in for Langfuse and Sentry that keeps every request body it receives."""

    def __init__(self) -> None:
        self.bodies: list[tuple[str, bytes]] = []
        self._runner: web.AppRunner | None = None
        self.port = 0

    async def _record(self, request: web.Request) -> web.Response:
        body = await request.read()
        self.bodies.append((request.path, body))
        return web.json_response({})

    async def start(self) -> None:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._record)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    async def stop(self) -> None:
        assert self._runner is not None
        await self._runner.cleanup()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def all_bytes(self) -> bytes:
        return b"\n".join(body for _, body in self.bodies)

    def spans(self) -> list:
        spans = []
        for path, body in self.bodies:
            if path.endswith("/v1/traces"):
                request = ExportTraceServiceRequest.FromString(body)
                spans += [
                    span
                    for resource in request.resource_spans
                    for scope in resource.scope_spans
                    for span in scope.spans
                ]
        return spans


@pytest.fixture
async def capture() -> AsyncIterator[Capture]:
    server = Capture()
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
def clean_sentry() -> Iterator[None]:
    yield
    sentry_sdk.get_client().close()


def assert_free_of_ids(capture: Capture) -> None:
    data = capture.all_bytes()
    assert str(TELEGRAM_ID).encode() not in data
    assert HMAC_OF_ID.encode() not in data


@pytest.mark.usefixtures("clean_sentry")
async def test_sentry_event_carries_the_learner_key_and_no_telegram_id(capture: Capture) -> None:
    observability = init_observability(
        ObservabilitySettings(sentry_dsn=f"http://public@127.0.0.1:{capture.port}/1")
    )
    who = TELEGRAM_ID  # noqa: F841 (a local variable that must not be captured)
    with pytest.raises(RuntimeError), learner_scope("lrn_probe"):
        raise RuntimeError(f"send failed for chat {TELEGRAM_ID} hash {HMAC_OF_ID}")
    await asyncio.to_thread(observability.flush)
    data = capture.all_bytes()
    assert b"lrn_probe" in data
    assert b"send failed for chat" in data
    assert_free_of_ids(capture)


def retry_after() -> TelegramRetryAfter:
    return TelegramRetryAfter(
        method=SendMessage(chat_id=TELEGRAM_ID, text="hi"),
        message="Too Many Requests",
        retry_after=5,
    )


async def trace_failed_send(
    capture: Capture,
    database_url: str,
    sessions: async_sessionmaker,
    role_sessions: Callable[[Role], async_sessionmaker],
    stock_handler: bool = False,
) -> Capture:
    observability = init_observability(
        ObservabilitySettings(
            langfuse_public_key=f"pk-test-{uuid4().hex}",
            langfuse_secret_key="sk-test",
            langfuse_host=capture.url,
        )
    )
    assert observability.langfuse is not None
    await seed_synthetic_chunk(sessions)
    learner = await enrol_synthetic(sessions, telegram_user_id=TELEGRAM_ID)

    async def deliver(learner_key: str, text: str) -> None:
        raise retry_after()

    callbacks = (
        [CallbackHandler(public_key=observability.langfuse_public_key)]
        if stock_handler
        else observability.callbacks()
    )
    async with split_role_graph(database_url, role_sessions, deliver, callbacks) as graph:
        with pytest.raises(TelegramRetryAfter):
            await graph.ainvoke(
                {"learner_key": learner.learner_key, "update_id": 1, "text": "hello"},
                {
                    "configurable": {"thread_id": learner.learner_key},
                    "metadata": turn_metadata(learner.learner_key, 1),
                },
                durability="sync",
            )
    await asyncio.to_thread(observability.flush)
    await asyncio.to_thread(observability.langfuse.shutdown)
    return capture


async def test_a_flood_control_error_leaves_no_chat_id_in_any_span(
    capture: Capture,
    database_url: str,
    sessions: async_sessionmaker,
    role_sessions: Callable[[Role], async_sessionmaker],
) -> None:
    await trace_failed_send(capture, database_url, sessions, role_sessions)
    errored = [span for span in capture.spans() if span.status.message]
    assert errored
    assert_free_of_ids(capture)


async def test_control_the_stock_handler_leaks_the_chat_id_in_span_status(
    capture: Capture,
    database_url: str,
    sessions: async_sessionmaker,
    role_sessions: Callable[[Role], async_sessionmaker],
) -> None:
    await trace_failed_send(capture, database_url, sessions, role_sessions, stock_handler=True)
    assert str(TELEGRAM_ID).encode() in capture.all_bytes()


async def test_spans_carry_node_names_and_not_graph_state(
    capture: Capture,
    database_url: str,
    sessions: async_sessionmaker,
    role_sessions: Callable[[Role], async_sessionmaker],
) -> None:
    await trace_failed_send(capture, database_url, sessions, role_sessions)
    data = capture.all_bytes()
    assert b"hello" not in data
    assert {"input_guard", "send"} <= {span.name for span in capture.spans()}


async def test_langfuse_trace_per_turn_is_tagged_with_the_learner_key(
    capture: Capture,
    database_url: str,
    sessions: async_sessionmaker,
    role_sessions: Callable[[Role], async_sessionmaker],
) -> None:
    observability = init_observability(
        ObservabilitySettings(
            langfuse_public_key=f"pk-test-{uuid4().hex}",
            langfuse_secret_key="sk-test",
            langfuse_host=capture.url,
        )
    )
    assert observability.langfuse is not None
    await seed_synthetic_chunk(sessions)
    learner = await enrol_synthetic(sessions, telegram_user_id=TELEGRAM_ID)

    async def deliver(learner_key: str, text: str) -> None:
        return None

    async with split_role_graph(
        database_url, role_sessions, deliver, observability.callbacks()
    ) as graph:
        for update_id in (1, 2):
            await graph.ainvoke(
                {"learner_key": learner.learner_key, "update_id": update_id, "text": "hello"},
                {
                    "configurable": {"thread_id": learner.learner_key},
                    "metadata": turn_metadata(learner.learner_key, update_id),
                },
                durability="sync",
            )
    await asyncio.to_thread(observability.flush)
    await asyncio.to_thread(observability.langfuse.shutdown)

    spans = capture.spans()
    traces = {span.trace_id for span in spans}
    assert len(traces) == 2
    for trace_id in traces:
        values = {
            attribute.value.string_value
            for span in spans
            if span.trace_id == trace_id
            for attribute in span.attributes
        }
        assert learner.learner_key in values
    assert_free_of_ids(capture)


def test_observability_stays_off_without_keys() -> None:
    observability = init_observability(ObservabilitySettings())
    assert observability.langfuse is None
    assert not observability.sentry_enabled
    assert observability.callbacks() == []


def test_env_example_leaves_the_hosted_keys_empty() -> None:
    values = dict(
        line.split("=", 1)
        for line in (ROOT / ".env.example").read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    for key in ("SENTRY_DSN", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        assert values[key] == ""


def test_debug_command_refuses_without_the_debug_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIDIS_DEBUG_COMMANDS", raising=False)
    from sidis.cli import main

    with pytest.raises(SystemExit, match="SIDIS_DEBUG_COMMANDS"):
        main(["debug-sentry"])
