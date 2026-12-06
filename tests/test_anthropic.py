import json
import logging
import traceback
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import httpx2
import pytest
import redis.asyncio as aioredis
import sentry_sdk
from anthropic import DefaultAsyncHttpxClient
from pydantic import BaseModel, ValidationError
from sentry_sdk.transport import Transport
from tools.live import anthropic_smoke as smoke

from sidis.config import AnthropicSettings
from sidis.llm import AnthropicProvider as Provider
from sidis.llm import (
    CostCapExceeded,
    DailyCostLedger,
    LLMClient,
    LLMOutputInvalid,
    LLMPermanentError,
    LLMRole,
    LLMTransientError,
    Message,
    PriceTable,
)
from sidis.observability import ObservabilitySettings, init_observability
from tests.conftest import REDIS_PREFIX

ROOT = Path(__file__).resolve().parents[1]
PREFIX = f"{REDIS_PREFIX}anthropic:"
KEY = "sk-ant-api03-SYNTHETIC-KEY-0000"
STUDENT_TEXT = "my synthetic question about vortex shedding"


class Answer(BaseModel):
    text: str
    score: int


ASK = [
    Message(role="system", content="You are a fluid mechanics teacher."),
    Message(role="user", content=STUDENT_TEXT),
]
ANSWER_JSON = Answer(text="p + rho v^2 / 2 = const", score=3).model_dump_json()

Handler = Callable[[httpx2.Request], httpx2.Response]


def reply(
    text: str = ANSWER_JSON, input_tokens: int = 1000, output_tokens: int = 500, **extra: object
) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
            **extra,
        },
    )


class Recorder:
    def __init__(self, handler: Handler | None = None) -> None:
        self.requests: list[httpx2.Request] = []
        self._handler = handler or (lambda request: reply())

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self._handler(request)

    def body(self, index: int = 0) -> dict:
        return json.loads(self.requests[index].content)


def provider_for(recorder: Recorder, **overrides: object) -> Provider:
    settings = AnthropicSettings(_env_file=None, anthropic_api_key=KEY, **overrides)  # type: ignore[call-arg]
    transport = httpx2.MockTransport(recorder)
    return Provider.from_settings(settings, DefaultAsyncHttpxClient(transport=transport))


def client_for(redis: aioredis.Redis, provider: Provider, cap: str = "5") -> LLMClient:
    return LLMClient(provider, DailyCostLedger(redis, PREFIX, Decimal(cap)))


async def spent(redis: aioredis.Redis) -> Decimal:
    return await DailyCostLedger(redis, PREFIX, Decimal(1)).spent()


async def test_request_shape(redis_client: aioredis.Redis) -> None:
    recorder = Recorder()
    answer = await client_for(redis_client, provider_for(recorder)).complete(ASK, Answer)
    assert answer == Answer(text="p + rho v^2 / 2 = const", score=3)
    (request,) = recorder.requests
    assert request.url.path == "/v1/messages"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = recorder.body()
    assert body["model"] == "claude-sonnet-5-5"
    assert body["max_tokens"] == 2048
    assert body["system"] == "You are a fluid mechanics teacher."
    assert body["messages"] == [{"role": "user", "content": STUDENT_TEXT}]
    schema = body["output_config"]["format"]
    assert schema["type"] == "json_schema"
    assert schema["schema"]["additionalProperties"] is False
    assert set(schema["schema"]["properties"]) == {"text", "score"}
    assert not {"temperature", "top_p", "top_k", "thinking", "tools", "tool_choice"} & body.keys()


@pytest.mark.parametrize(
    ("role", "model"),
    [
        ("teacher", "claude-sonnet-5-5"),
        ("sentinel", "claude-haiku-5-5"),
        ("guard", "claude-haiku-5-5"),
    ],
)
async def test_each_role_calls_its_own_model(
    redis_client: aioredis.Redis, role: LLMRole, model: str
) -> None:
    recorder = Recorder()
    await client_for(redis_client, provider_for(recorder)).complete(ASK, Answer, role=role)
    assert recorder.body()["model"] == model


async def test_models_are_config_values(redis_client: aioredis.Redis, tmp_path: Path) -> None:
    prices = tmp_path / "prices.toml"
    prices.write_text(
        'version = "t"\n[models.model-a]\ninput = "1"\noutput = "1"\n'
        '[models.model-b]\ninput = "1"\noutput = "1"\n'
    )
    recorder = Recorder()
    provider = provider_for(
        recorder,
        anthropic_teacher_model="model-a",
        anthropic_guard_model="model-b",
        anthropic_price_table=prices,
    )
    client = client_for(redis_client, provider)
    await client.complete(ASK, Answer, role="teacher")
    await client.complete(ASK, Answer, role="guard")
    assert [recorder.body(i)["model"] for i in (0, 1)] == ["model-a", "model-b"]


def test_default_models_and_cap() -> None:
    settings = AnthropicSettings(_env_file=None)  # type: ignore[call-arg]
    assert settings.anthropic_teacher_model == "claude-sonnet-5-5"
    assert settings.anthropic_guard_model == "claude-haiku-5-5"
    assert settings.anthropic_api_key is None


def test_env_example_holds_an_empty_key_and_the_defaults() -> None:
    lines = (ROOT / ".env.example").read_text().splitlines()
    assert "ANTHROPIC_API_KEY=" in lines
    assert "ANTHROPIC_TEACHER_MODEL=claude-sonnet-5-5" in lines
    assert "ANTHROPIC_GUARD_MODEL=claude-haiku-5-5" in lines


async def test_cost_comes_from_the_returned_token_counts(redis_client: aioredis.Redis) -> None:
    recorder = Recorder(lambda request: reply(input_tokens=1000, output_tokens=500))
    await client_for(redis_client, provider_for(recorder)).complete(ASK, Answer)
    assert await spent(redis_client) == Decimal("0.007")


async def test_haiku_prompt_above_100k_tokens_costs_the_long_rate(
    redis_client: aioredis.Redis,
) -> None:
    recorder = Recorder(lambda request: reply(input_tokens=200_000, output_tokens=1000))
    await client_for(redis_client, provider_for(recorder)).complete(ASK, Answer, role="guard")
    assert await spent(redis_client) == Decimal("0.1025")


async def test_cache_tokens_are_billed_at_the_input_rate(redis_client: aioredis.Redis) -> None:
    usage = {"cache_read_input_tokens": 1000, "cache_creation_input_tokens": 1000}

    def handler(request: httpx2.Request) -> httpx2.Response:
        response = reply(input_tokens=0, output_tokens=0)
        body = json.loads(response.content)
        body["usage"].update(usage)
        return httpx2.Response(200, json=body)

    await client_for(redis_client, provider_for(Recorder(handler))).complete(ASK, Answer)
    assert await spent(redis_client) == Decimal("0.004")


async def test_call_past_the_cap_is_refused_before_any_request_is_sent(
    redis_client: aioredis.Redis,
) -> None:
    recorder = Recorder()
    client = client_for(redis_client, provider_for(recorder), cap="0.025")
    await client.complete(ASK, Answer)
    assert await spent(redis_client) == Decimal("0.007")
    with pytest.raises(CostCapExceeded):
        await client.complete(ASK, Answer)
    assert len(recorder.requests) == 1


async def test_a_cap_below_one_calls_worst_case_refuses_the_first_call(
    redis_client: aioredis.Redis,
) -> None:
    recorder = Recorder()
    with pytest.raises(CostCapExceeded):
        await client_for(redis_client, provider_for(recorder), cap="0.01").complete(ASK, Answer)
    assert recorder.requests == []


def raising(error: Exception) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise error

    return handler


def failing(status: int) -> Handler:
    body = {"type": "error", "error": {"type": "api_error", "message": f"echo {STUDENT_TEXT}"}}
    return lambda request: httpx2.Response(status, json=body, headers={"request-id": "req_x"})


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413, 422])
async def test_client_errors_are_permanent(redis_client: aioredis.Redis, status: int) -> None:
    provider = provider_for(Recorder(failing(status)))
    with pytest.raises(LLMPermanentError) as caught:
        await client_for(redis_client, provider).complete(ASK, Answer)
    assert f"status={status}" in str(caught.value)
    assert "req_x" in str(caught.value)
    assert STUDENT_TEXT not in str(caught.value)
    assert await spent(redis_client) == 0


@pytest.mark.parametrize("status", [408, 409, 429, 500, 502, 503, 529])
async def test_rate_limit_and_server_errors_are_transient(
    redis_client: aioredis.Redis, status: int
) -> None:
    recorder = Recorder(failing(status))
    with pytest.raises(LLMTransientError):
        await client_for(redis_client, provider_for(recorder)).complete(ASK, Answer)
    assert len(recorder.requests) == 1, "the SDK must not retry: PR 24 owns retries"
    assert await spent(redis_client) == 0


@pytest.mark.parametrize(
    "error",
    [httpx2.ConnectError("refused"), httpx2.ReadTimeout("slow"), httpx2.RemoteProtocolError("eof")],
)
async def test_network_errors_and_timeouts_are_transient(
    redis_client: aioredis.Redis, error: Exception
) -> None:
    provider = provider_for(Recorder(raising(error)))
    with pytest.raises(LLMTransientError):
        await client_for(redis_client, provider).complete(ASK, Answer)
    assert await spent(redis_client) == 0


async def test_every_request_carries_the_configured_timeout(redis_client: aioredis.Redis) -> None:
    seen: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.extensions["timeout"])
        return reply()

    await client_for(
        redis_client, provider_for(Recorder(handler), anthropic_timeout_seconds=7)
    ).complete(ASK, Answer)
    assert seen == [{"connect": 7.0, "read": 7.0, "write": 7.0, "pool": 7.0}]


async def test_a_refused_reply_is_invalid_output_but_still_billed(
    redis_client: aioredis.Redis,
) -> None:
    recorder = Recorder(lambda request: reply(text="", stop_reason="refusal"))
    with pytest.raises(LLMOutputInvalid):
        await client_for(redis_client, provider_for(recorder)).complete(ASK, Answer)
    assert await spent(redis_client) == Decimal("0.007")


async def test_the_key_never_reaches_a_log_an_exception_or_a_repr(
    redis_client: aioredis.Redis, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    provider = provider_for(Recorder(failing(401)))
    with pytest.raises(LLMPermanentError) as caught:
        await client_for(redis_client, provider).complete(ASK, Answer)
    await client_for(redis_client, provider_for(Recorder())).complete(ASK, Answer)
    settings = AnthropicSettings(_env_file=None, anthropic_api_key=KEY)  # type: ignore[call-arg]
    with pytest.raises(ValidationError) as invalid:
        AnthropicSettings(_env_file=None, anthropic_api_key=KEY, anthropic_timeout_seconds=-1)  # type: ignore[call-arg]
    surfaces = [
        caplog.text,
        repr(provider),
        str(provider),
        repr(settings),
        str(settings),
        str(invalid.value),
        repr(caught.value),
        "".join(traceback.format_exception(caught.value)),
        repr(PriceTable.load()),
    ]
    assert all(KEY not in surface for surface in surfaces)
    assert all("SYNTHETIC-KEY" not in surface for surface in surfaces)


def test_refuses_without_a_key_and_sends_nothing() -> None:
    recorder = Recorder()
    transport = DefaultAsyncHttpxClient(transport=httpx2.MockTransport(recorder))
    for blank in (None, ""):
        settings = AnthropicSettings(_env_file=None, anthropic_api_key=blank)  # type: ignore[call-arg]
        with pytest.raises(ValueError, match="ANTHROPIC_API_KEY is not set"):
            Provider.from_settings(settings, transport)
    assert recorder.requests == []


def test_a_model_without_a_price_is_rejected_at_construction() -> None:
    settings = AnthropicSettings(
        _env_file=None, anthropic_api_key=KEY, anthropic_teacher_model="claude-unpriced"
    )  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="claude-unpriced"):
        Provider.from_settings(settings)


def test_the_price_table_is_a_versioned_file_with_both_models() -> None:
    table = PriceTable.load()
    assert table.version
    assert table.models["claude-sonnet-5-5"].input == Decimal("2.00")
    assert table.models["claude-haiku-5-5"].output == Decimal("0.50")


def test_the_adapter_is_not_wired_into_the_graph() -> None:
    sources = "".join(
        p.read_text() for p in (ROOT / "src/sidis").rglob("*.py") if p.name != "llm.py"
    )
    assert "AnthropicProvider" not in sources


def smoke_env(tmp_path: Path, key: str) -> str:
    env = tmp_path / ".env"
    env.write_text(f"ANTHROPIC_API_KEY={key}\n")
    return str(env)


def test_smoke_script_makes_one_call_per_model_and_prints_usage_but_not_the_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorder = Recorder(
        lambda request: reply(text=json.dumps({"answer": "faster flow, lower pressure"}))
    )
    http_client = DefaultAsyncHttpxClient(transport=httpx2.MockTransport(recorder))
    assert smoke.main([], smoke_env(tmp_path, KEY), http_client) == 0
    out = capsys.readouterr()
    assert [recorder.body(i)["model"] for i in (0, 1)] == ["claude-sonnet-5-5", "claude-haiku-5-5"]
    assert len(recorder.requests) == 2
    prompts = {recorder.body(i)["messages"][0]["content"] for i in (0, 1)}
    assert prompts == {"Explain Bernoulli's principle in one sentence."}
    assert (
        "model=claude-sonnet-5-5 input_tokens=1000 output_tokens=500 cost_usd=0.007000" in out.out
    )
    assert "model=claude-haiku-5-5" in out.out
    assert KEY not in out.out + out.err


def test_smoke_script_refuses_without_a_key_and_sends_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorder = Recorder()
    http_client = DefaultAsyncHttpxClient(transport=httpx2.MockTransport(recorder))
    assert smoke.main([], smoke_env(tmp_path, ""), http_client) == 2
    assert "ANTHROPIC_API_KEY is not set" in capsys.readouterr().err
    assert recorder.requests == []


def test_smoke_script_reports_a_failed_call_without_the_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    http_client = DefaultAsyncHttpxClient(transport=httpx2.MockTransport(Recorder(failing(401))))
    assert smoke.main([], smoke_env(tmp_path, KEY), http_client) == 1
    err = capsys.readouterr().err
    assert "AuthenticationError status=401" in err
    assert KEY not in err


ENV_KEY = "sk-ant-api03-FROM-THE-ENVIRONMENT"


def test_the_key_comes_from_dotenv_and_not_the_process_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    settings = AnthropicSettings(_env_file=smoke_env(tmp_path, KEY))  # type: ignore[call-arg]
    assert settings.anthropic_api_key is not None
    assert settings.anthropic_api_key.get_secret_value() == KEY
    explicit = AnthropicSettings(_env_file=None, anthropic_api_key="from-the-constructor")  # type: ignore[call-arg]
    assert explicit.anthropic_api_key is not None
    assert explicit.anthropic_api_key.get_secret_value() == "from-the-constructor"


def test_a_key_in_the_environment_alone_is_no_key_and_the_smoke_script_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    settings = AnthropicSettings(_env_file=smoke_env(tmp_path, ""))  # type: ignore[call-arg]
    assert settings.anthropic_api_key is None or not settings.anthropic_api_key.get_secret_value()
    recorder = Recorder()
    http_client = DefaultAsyncHttpxClient(transport=httpx2.MockTransport(recorder))
    assert smoke.main([], smoke_env(tmp_path, ""), http_client) == 2
    err = capsys.readouterr().err
    assert "ANTHROPIC_API_KEY is not set" in err
    assert ENV_KEY not in err
    assert recorder.requests == []


class MemoryTransport(Transport):
    events: list[dict]

    def __init__(self, options: dict | None = None) -> None:
        super().__init__(options)
        self.events = []

    def capture_envelope(self, envelope: object) -> None:
        for item in envelope.items:  # type: ignore[attr-defined]
            if item.type == "event":
                self.events.append(item.payload.json)


async def test_sentry_does_not_capture_the_sdk_error_text(
    redis_client: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = MemoryTransport()
    real_init = sentry_sdk.init
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: real_init(transport=transport, **kw))
    observability = init_observability(
        ObservabilitySettings(sentry_dsn="http://public@127.0.0.1:1/1")
    )
    try:
        with pytest.raises(LLMPermanentError):
            await client_for(redis_client, provider_for(Recorder(failing(401)))).complete(
                ASK, Answer
            )
        observability.flush()
    finally:
        sentry_sdk.get_client().close()
    dump = json.dumps(transport.events)
    assert not [
        e
        for e in transport.events
        if any(
            v.get("mechanism", {}).get("type") == "anthropic"
            for v in e.get("exception", {}).get("values", [])
        )
    ]
    assert f"echo {STUDENT_TEXT}" not in dump
