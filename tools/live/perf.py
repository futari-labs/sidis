import argparse
import asyncio
import json
import math
import statistics
import sys

from tools.live.env import REPORT_DIR, LiveEnv, live_env

P95_LIMIT_MS = 1000.0


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(fraction * len(ordered)) - 1)]


async def one_learner(env: LiveEnv, name: str, count: int) -> list[float]:
    chat_id = env.learners[name].telegram_user_id
    latencies: list[float] = []
    for n in range(1, count + 1):
        update_id = env.fake.inject(chat_id, f"message {n}")
        arrived = await env.fake.wait_until(lambda n=n: len(env.fake.sent_to(chat_id)) >= n, 15)
        if not arrived:
            raise RuntimeError(f"no reply to message {n} of {name}")
        reply_at = env.fake.sent_to(chat_id)[n - 1].t
        latencies.append((reply_at - env.fake.handed_at[update_id]) * 1000)
    return latencies


async def one_run(messages: int, learners: int) -> dict:
    async with live_env("perf") as env:
        for index in range(learners):
            await env.enrol(f"L{index}")
        env.start_bot(extra_env={"RATE_LIMIT_PER_MINUTE": "1000000"})
        if not await env.fake.wait_until(lambda: env.fake.calls_to("getUpdates"), 15):
            raise RuntimeError("bot never polled")
        per_learner = messages // learners
        results = await asyncio.gather(
            *(one_learner(env, f"L{i}", per_learner) for i in range(learners))
        )
        crashes = [c for c in env.unexpected_crashes() if not c.ok]
        if crashes:
            raise RuntimeError(crashes[0].detail)
    latencies = [value for chunk in results for value in chunk]
    return {
        "messages": len(latencies),
        "p50_ms": round(statistics.median(latencies), 1),
        "p95_ms": round(percentile(latencies, 0.95), 1),
        "max_ms": round(max(latencies), 1),
    }


async def main_async(messages: int, learners: int, runs: int) -> dict:
    results = [await one_run(messages, learners) for _ in range(runs)]
    median_p95 = statistics.median(r["p95_ms"] for r in results)
    return {
        "runs": results,
        "median_p95_ms": median_p95,
        "limit_ms": P95_LIMIT_MS,
        "passed": median_p95 <= P95_LIMIT_MS,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Reply latency probe with the stub agents")
    parser.add_argument("--messages", type=int, default=200)
    parser.add_argument("--learners", type=int, default=5)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    report = asyncio.run(main_async(args.messages, args.learners, args.runs))
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "perf.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
