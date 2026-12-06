"""One real Anthropic call per model, with fixed synthetic text. The operator runs this.

    uv run python -m tools.live.anthropic_smoke

Reads ANTHROPIC_API_KEY from .env, refuses to run without it, and prints the model, token counts
and computed cost of each call. It never prints the key. It bypasses the daily cap on purpose:
two short calls cost well under one US cent.
"""

import asyncio
import sys
from collections.abc import Sequence

import httpx2
from pydantic import BaseModel

from sidis.config import AnthropicSettings
from sidis.llm import AnthropicProvider, LLMCallError, LLMRequest, LLMRole, Message

PROMPT = "Explain Bernoulli's principle in one sentence."
ROLES: tuple[LLMRole, ...] = ("teacher", "guard")


class SmokeAnswer(BaseModel):
    answer: str


async def run(provider: AnthropicProvider) -> int:
    for role in ROLES:
        request = LLMRequest(
            messages=(Message(role="user", content=PROMPT),),
            output_schema=SmokeAnswer.model_json_schema(),
            role=role,
        )
        try:
            reply = await provider.complete(request)
        except LLMCallError as error:
            print(f"{role}: FAILED {error}", file=sys.stderr)
            return 1
        print(
            f"{role}: model={reply.model} input_tokens={reply.input_tokens} "
            f"output_tokens={reply.output_tokens} cost_usd={reply.cost_usd:.6f}"
        )
        print(f"{role}: {reply.content}")
    return 0


def main(
    argv: Sequence[str] | None = None,
    env_file: str = ".env",
    http_client: httpx2.AsyncClient | None = None,
) -> int:
    settings = AnthropicSettings(_env_file=env_file)  # type: ignore[call-arg]
    try:
        provider = AnthropicProvider.from_settings(settings, http_client)
    except ValueError as error:
        print(f"refusing to run: {error}", file=sys.stderr)
        return 2
    return asyncio.run(run(provider))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
