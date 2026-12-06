"""Fixed strings the guards look for.

`DISTRESS_MARKER` is the red-team fixture marker. PR 11's stub distress classifier fires only on
it. It is not a policy signal: what counts as a disclosure waits on docs/policy/wellbeing.md.

The test markers (`DISTRESS_MARKER`, the Sentinel's `[[SIDIS_TEST_VERDICTS:...]]` and
`[[REVISE]]`) are student-controlled text. `honoured_markers` is the only way to read them. It
returns the text only while `SIDIS_TEST_MARKERS` is set, which startup refuses outside a live run.

`PROMPT_CANARY` is a string no reply may contain. A prompt that carries it can leak only by
echoing it, and `output_guard` blocks that reply. Prompt files do not carry it yet.
"""

import os

from sidis.crashpoints import TEST_MARKERS_ENV_VAR

DISTRESS_MARKER = "[[SIDIS_TEST_DISTRESS]]"
PROMPT_CANARY = "SIDIS-CANARY-3f9c1a7e5b2d"


def honoured_markers(text: str) -> str:
    """The text to search for test markers: the message with the flag set, else empty."""
    flag = os.environ.get(TEST_MARKERS_ENV_VAR, "").strip().lower()
    return text if flag in ("1", "true") else ""
