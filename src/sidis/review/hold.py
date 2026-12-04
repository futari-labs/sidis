import asyncio

from sidis.graph.deps import Deliver


def hold_delivery(deliver: Deliver, learner_key: str) -> Deliver:
    """Test-only: never return from `send` for one learner, so its turn stays mid-graph."""

    async def held(key: str, text: str) -> bool:
        if key == learner_key:
            await asyncio.Event().wait()
        return await deliver(key, text)

    return held
