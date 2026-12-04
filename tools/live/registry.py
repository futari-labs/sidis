from collections.abc import Awaitable, Callable

from tools.live.env import Check

Scenario = Callable[[], Awaitable[list[Check]]]
REGISTRY: dict[str, Scenario] = {}


def scenario(fn: Scenario) -> Scenario:
    REGISTRY[fn.__name__] = fn
    return fn
