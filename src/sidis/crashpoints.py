import asyncio
import logging
import os
from typing import Literal, get_args

CrashPoint = Literal[
    "before_receipt",
    "after_receipt",
    "after_input_checkpoint",
    "mid_graph",
    "after_alert_human",
    "after_escalate",
    "during_send",
    "after_send",
    "after_commit_tx",
    "before_inbox_ack",
    "after_abandon_undelivered",
]

CRASH_POINTS: tuple[str, ...] = get_args(CrashPoint)
ENV_VAR = "SIDIS_CRASH_AT"

log = logging.getLogger(__name__)


def crashpoint(point: CrashPoint, update_id: int | None = None) -> None:
    spec = os.environ.get(ENV_VAR)
    if not spec:
        return
    name, _, target = spec.partition(":")
    if name not in CRASH_POINTS:
        raise ValueError(f"{ENV_VAR} names an unknown crash point")
    if name != point:
        return
    if target and update_id != int(target):
        return
    log.critical("crashpoint %s hit for update_id=%s", point, update_id)
    os._exit(137)


FAULT_ENV_VAR = "SIDIS_FAIL_RECEIPT_AT"


def receipt_fault(update_id: int) -> None:
    """Test-only: raise inside the receipt step for the named update_id. Off unless set."""
    target = os.environ.get(FAULT_ENV_VAR)
    if target and update_id == int(target):
        raise RuntimeError("injected receipt fault")


FAIL_TURN_ENV_VAR = "SIDIS_FAIL_TURN_AT"
DEFAULT_FAIL_NODE = "teacher"


def turn_fault(update_id: int, attempt: int, node: str) -> None:
    """Test-only: fail a turn as `node` starts, spec "<update_id>:<count>[:<node>]".

    The first <count> attempts fail at the named node (default teacher). Each retry resumes
    from the checkpoint, so every failed attempt fails at that same node.
    """
    spec = os.environ.get(FAIL_TURN_ENV_VAR)
    if not spec:
        return
    target, count, *rest = spec.split(":")
    fail_node = rest[0] if rest else DEFAULT_FAIL_NODE
    if update_id == int(target) and attempt <= int(count) and node == fail_node:
        raise RuntimeError("injected turn fault")


HOLD_SEND_ENV_VAR = "TEST_HOLD_BEFORE_SEND"


async def hold_before_send() -> None:
    """Test-only: wait this many seconds before `send` delivers. Off unless set."""
    seconds = os.environ.get(HOLD_SEND_ENV_VAR)
    if seconds:
        await asyncio.sleep(float(seconds))


LIVE_RUN_ENV_VAR = "SIDIS_LIVE_RUN"
TEST_MARKERS_ENV_VAR = "SIDIS_TEST_MARKERS"
TEST_ONLY_SETTINGS: tuple[str, ...] = (
    ENV_VAR,
    FAULT_ENV_VAR,
    FAIL_TURN_ENV_VAR,
    HOLD_SEND_ENV_VAR,
    TEST_MARKERS_ENV_VAR,
    "TEST_GATEWAY_HANDLE_AS_TASKS",
    "TEST_GATEWAY_HANDLER_DELAY",
    "TEST_LOAD_STATE_WRITE",
    "TEST_HOLD_DELIVERY_FOR",
)
