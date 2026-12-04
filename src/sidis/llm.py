"""Provider-agnostic LLM client: structured output and a per-day cost cap.

No real provider adapter exists yet. The provider is an open decision in docs/brief.md.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis

MICROS_PER_USD = 1_000_000
LEDGER_TTL_SECONDS = 2 * 24 * 3600


class LLMSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    llm_daily_cost_cap_usd: Decimal = Decimal("5")


class Message(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: Literal["system", "user", "assistant"]
    content: str


class LLMRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    messages: tuple[Message, ...]
    output_schema: dict[str, Any]


class ProviderReply(BaseModel):
    """Raw JSON text from the provider and what the call cost."""

    content: str
    cost_usd: Decimal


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

    async def complete[T: BaseModel](self, messages: Sequence[Message], output: type[T]) -> T:
        request = LLMRequest(messages=tuple(messages), output_schema=output.model_json_schema())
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
