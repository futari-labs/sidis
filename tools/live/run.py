import argparse
import asyncio
import importlib
import json
import pkgutil
import sys
import time
import traceback
from pathlib import Path

from tools.live import scenarios
from tools.live.env import RECORDED_CALLS, REPORT_DIR
from tools.live.registry import REGISTRY


def load_scenarios() -> None:
    for module in pkgutil.iter_modules(scenarios.__path__):
        importlib.import_module(f"{scenarios.__name__}.{module.name}")


def write_report(report: dict, report_dir: Path) -> None:
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / f"{report['scenario']}.json").write_text(json.dumps(report, indent=2))


async def run_scenario(name: str, report_dir: Path = REPORT_DIR) -> dict:
    report: dict = {"scenario": name, "passed": False, "checks": [], "error": None}
    RECORDED_CALLS.clear()
    started = time.monotonic()
    try:
        checks = await REGISTRY[name]()
        report["checks"] = [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in checks]
        report["passed"] = bool(checks) and all(c.ok for c in checks)
    except BaseException:
        report["error"] = traceback.format_exc()
    report["seconds"] = round(time.monotonic() - started, 2)
    report["calls"] = list(RECORDED_CALLS)
    write_report(report, report_dir)
    return report


def main() -> int:
    load_scenarios()
    parser = argparse.ArgumentParser(description="Run a live scenario against a real bot")
    parser.add_argument("scenario", choices=sorted(REGISTRY) or None)
    report = asyncio.run(run_scenario(parser.parse_args().scenario))
    for check in report["checks"]:
        print(
            ("PASS " if check["ok"] else "FAIL ")
            + check["name"]
            + (f"  [{check['detail']}]" if check["detail"] and not check["ok"] else "")
        )
    if report["error"]:
        print(report["error"], file=sys.stderr)
    print(f"{report['scenario']}: {'PASS' if report['passed'] else 'FAIL'} in {report['seconds']}s")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
