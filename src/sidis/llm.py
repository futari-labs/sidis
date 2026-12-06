"""Provider-agnostic LLM client: structured output and a per-day cost cap.

`AnthropicProvider` is the one real adapter. Nothing in the graph uses it yet.
"""

import json
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any, Literal, Protocol

import anthropic
import httpx2
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis

from sidis.config import AnthropicSettings

MICROS_PER_USD = 1_000_000
TOKENS_PER_MTOK = Decimal(1_000_000)
DEFAULT_PRICE_TABLE = Path(__file__).with_name("anthropic_prices.toml")
LEDGER_TTL_SECONDS = 2 * 24 * 3600


class LLMSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    llm_daily_cost_cap_usd: Decimal = Decimal("5")


class Message(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: Literal["system", "user", "assistant"]
    content: str


LLMRole = Literal["teacher", "sentinel", "guard"]


class LLMRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    messages: tuple[Message, ...]
    output_schema: dict[str, Any]
    role: LLMRole = "teacher"


class ProviderReply(BaseModel):
    """Raw JSON text from the provider and what the call cost."""

    content: str
    cost_usd: Decimal
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


class LLMProvider(Protocol):
    def estimate_cost(self, request: LLMRequest) -> Decimal:
        """Upper bound for the call. The cap blocks on this before the call is made."""
        ...

    async def complete(self, request: LLMRequest) -> ProviderReply: ...


class CostCapExceeded(Exception):
    def __init__(self, spent: Decimal, estimate: Decimal, cap: Decimal) -> None:
        super().__init__(f"daily LLM cost cap {cap} USD: spent {spent} + estimate {estimate}")
        self.spent, self.estimate, self.cap = spent, estimate, cap


class LLMOutputInvalid(Exception):
    pass


class LLMCallError(Exception):
    """A provider call failed. The message never carries request text or the key."""


class LLMTransientError(LLMCallError):
    """Network trouble, a timeout, a rate limit or a server error. A later try can work."""


class LLMPermanentError(LLMCallError):
    """The provider rejected the call. The same call will fail again."""


def _micros(usd: Decimal) -> int:
    return int((usd * MICROS_PER_USD).to_integral_value(rounding=ROUND_CEILING))


def _usd(micros: int) -> Decimal:
    return Decimal(micros) / MICROS_PER_USD


# KEYS[1] spend counter, ARGV[1] estimate, ARGV[2] cap, ARGV[3] ttl.
# Returns {1, new_total} when reserved, {0, current_total} when it would cross the cap.
_RESERVE = """
local current = tonumber(redis.call('GET', KEYS[1]) or '0')
if current + tonumber(ARGV[1]) > tonumber(ARGV[2]) then
  return {0, current}
end
local total = redis.call('INCRBY', KEYS[1], ARGV[1])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return {1, total}
"""


@dataclass(frozen=True)
class Reservation:
    key: str
    micros: int


class DailyCostLedger:
    """Spend per UTC day in Redis, so it survives a restart and is shared by processes."""

    def __init__(
        self,
        redis: Redis,
        prefix: str,
        cap_usd: Decimal,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._redis = redis
        self._prefix = prefix
        self._cap_micros = _micros(cap_usd)
        self._now = now

    def _key(self) -> str:
        return f"{self._prefix}llm:cost:{self._now().astimezone(UTC).date().isoformat()}"

    async def spent(self) -> Decimal:
        return _usd(int(await self._redis.get(self._key()) or 0))

    async def reserve(self, estimate: Decimal) -> Reservation:
        key, micros = self._key(), _micros(estimate)
        reserved, total = await self._redis.eval(  # type: ignore[misc]
            _RESERVE, 1, key, micros, self._cap_micros, LEDGER_TTL_SECONDS
        )
        if not reserved:
            raise CostCapExceeded(_usd(total), estimate, _usd(self._cap_micros))
        return Reservation(key, micros)

    async def settle(self, reservation: Reservation, actual: Decimal) -> None:
        await self._redis.incrby(reservation.key, _micros(actual) - reservation.micros)

    async def release(self, reservation: Reservation) -> None:
        await self._redis.decrby(reservation.key, reservation.micros)


class LLMClient:
    def __init__(self, provider: LLMProvider, ledger: DailyCostLedger) -> None:
        self._provider = provider
        self._ledger = ledger

    async def complete[T: BaseModel](
        self, messages: Sequence[Message], output: type[T], role: LLMRole = "teacher"
    ) -> T:
        request = LLMRequest(
            messages=tuple(messages), output_schema=output.model_json_schema(), role=role
        )
        reservation = await self._ledger.reserve(self._provider.estimate_cost(request))
        try:
            reply = await self._provider.complete(request)
        except BaseException:
            await self._ledger.release(reservation)
            raise
        await self._ledger.settle(reservation, reply.cost_usd)
        try:
            return output.model_validate_json(reply.content)
        except ValidationError as error:
            raise LLMOutputInvalid(f"reply does not match {output.__name__}") from error


class Scripted(BaseModel):
    reply: BaseModel | str
    cost_usd: Decimal
    estimate_usd: Decimal | None = None

    def content(self) -> str:
        if isinstance(self.reply, str):
            return self.reply
        return self.reply.model_dump_json()


class ScriptExhausted(Exception):
    pass


class FakeProvider:
    """Replays scripted replies in order and records every request."""

    def __init__(self, script: Sequence[Scripted]) -> None:
        self._script = list(script)
        self.requests: list[LLMRequest] = []

    def _next(self) -> Scripted:
        if not self._script:
            raise ScriptExhausted("the fake provider has no scripted replies left")
        return self._script[0]

    def estimate_cost(self, request: LLMRequest) -> Decimal:
        step = self._next()
        return step.cost_usd if step.estimate_usd is None else step.estimate_usd

    async def complete(self, request: LLMRequest) -> ProviderReply:
        step = self._next()
        self._script.pop(0)
        self.requests.append(request)
        return ProviderReply(content=step.content(), cost_usd=step.cost_usd)


class ModelPrice(BaseModel):
    model_config = ConfigDict(frozen=True)

    input: Decimal
    output: Decimal
    long_prompt_tokens: int | None = None
    long_input: Decimal | None = None
    long_output: Decimal | None = None


class PriceTable(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: str
    models: dict[str, ModelPrice] = Field(default_factory=dict)

    @classmethod
    def load(cls, path: Path = DEFAULT_PRICE_TABLE) -> "PriceTable":
        return cls.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))

    def cost(self, model: str, input_tokens: int, output_tokens: int) -> Decimal:
        price = self.models[model]
        long_prompt = (
            price.long_prompt_tokens is not None and input_tokens > price.long_prompt_tokens
        )
        per_input = price.long_input if long_prompt and price.long_input else price.input
        per_output = price.long_output if long_prompt and price.long_output else price.output
        return (per_input * input_tokens + per_output * output_tokens) / TOKENS_PER_MTOK


def _is_transient(error: anthropic.APIError) -> bool:
    if isinstance(error, anthropic.APIStatusError):
        return error.status_code in (408, 409, 429) or error.status_code >= 500
    return isinstance(error, anthropic.APIConnectionError)


def _call_error(error: anthropic.APIError) -> LLMCallError:
    """Name the failure by type, status and request id. The SDK text and request are dropped."""
    status = getattr(error, "status_code", None)
    request_id = getattr(error, "request_id", None)
    text = f"anthropic call failed: {type(error).__name__} status={status} request_id={request_id}"
    return LLMTransientError(text) if _is_transient(error) else LLMPermanentError(text)


class AnthropicProvider:
    """Calls the Anthropic Messages API. Each role has its own model. Cost comes from the usage."""

    def __init__(
        self,
        client: anthropic.AsyncAnthropic,
        models: Mapping[LLMRole, str],
        prices: PriceTable,
        max_output_tokens: int,
    ) -> None:
        missing = sorted({model for model in models.values() if model not in prices.models})
        if missing:
            raise ValueError(f"no price for model(s) {missing}: add them to the price table")
        self._client = client
        self._models = dict(models)
        self._prices = prices
        self._max_output_tokens = max_output_tokens

    def __repr__(self) -> str:
        return f"AnthropicProvider(models={self._models}, prices={self._prices.version})"

    @classmethod
    def from_settings(
        cls, settings: AnthropicSettings, http_client: httpx2.AsyncClient | None = None
    ) -> "AnthropicProvider":
        if settings.anthropic_api_key is None or not settings.anthropic_api_key.get_secret_value():
            raise ValueError("ANTHROPIC_API_KEY is not set in .env")
        client = anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key.get_secret_value(),
            timeout=settings.anthropic_timeout_seconds,
            max_retries=0,
            http_client=http_client,
        )
        models: dict[LLMRole, str] = {
            "teacher": settings.anthropic_teacher_model,
            "sentinel": settings.anthropic_guard_model,
            "guard": settings.anthropic_guard_model,
        }
        prices = PriceTable.load(settings.anthropic_price_table or DEFAULT_PRICE_TABLE)
        return cls(client, models, prices, settings.anthropic_max_output_tokens)

    def estimate_cost(self, request: LLMRequest) -> Decimal:
        """Bytes are at least tokens, and the output is the full allowance."""
        input_bytes = sum(len(m.content.encode()) for m in request.messages)
        input_bytes += len(json.dumps(request.output_schema).encode())
        return self._prices.cost(self._models[request.role], input_bytes, self._max_output_tokens)

    def _body(self, request: LLMRequest) -> dict[str, Any]:
        system = "\n\n".join(m.content for m in request.messages if m.role == "system")
        body: dict[str, Any] = {
            "model": self._models[request.role],
            "max_tokens": self._max_output_tokens,
            "messages": [
                {"role": m.role, "content": m.content}
                for m in request.messages
                if m.role != "system"
            ],
            "output_config": {
                "format": {
                    "type": "json_schema",
                    "schema": anthropic.transform_schema(request.output_schema),
                }
            },
        }
        if system:
            body["system"] = system
        return body

    async def complete(self, request: LLMRequest) -> ProviderReply:
        body = self._body(request)
        try:
            message = await self._client.messages.create(**body)
        except anthropic.APIError as error:
            failure = _call_error(error)
        else:
            usage = message.usage
            input_tokens = (
                usage.input_tokens
                + (usage.cache_creation_input_tokens or 0)
                + (usage.cache_read_input_tokens or 0)
            )
            return ProviderReply(
                content="".join(b.text for b in message.content if b.type == "text"),
                cost_usd=self._prices.cost(body["model"], input_tokens, usage.output_tokens),
                model=body["model"],
                input_tokens=input_tokens,
                output_tokens=usage.output_tokens,
            )
        raise failure
