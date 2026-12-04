import pytest

from sidis.gateway.inbox import InboxEntry
from sidis.gateway.recovery import Complete, Resume, Start, ThreadView, recover

HEAD = InboxEntry(update_id=5, text="hi", received_at="2026-01-01T00:00:00+00:00")


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (ThreadView(update_id=5, next=("sentinel",)), Resume()),
        (ThreadView(update_id=5, next=("commit",)), Resume()),
        (ThreadView(update_id=5, next=()), Complete()),
        (ThreadView(update_id=4, next=()), Start()),
        (ThreadView(update_id=4, next=("send",)), Start()),
        (ThreadView(update_id=None, next=()), Start()),
        (None, Start()),
    ],
    ids=[
        "resume-mid",
        "resume-commit",
        "complete",
        "earlier-update",
        "earlier-unfinished",
        "empty-state",
        "missing-state",
    ],
)
def test_recover_decision_table(state: ThreadView | None, expected: object) -> None:
    assert recover(HEAD, state) == expected
