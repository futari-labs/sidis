import logging
import os
from typing import Literal, get_args

CrashPoint = Literal[
    "before_receipt",
    "after_receipt",
    "mid_graph",
    "during_send",
    "after_send",
    "after_commit_tx",
    "before_inbox_ack",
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
