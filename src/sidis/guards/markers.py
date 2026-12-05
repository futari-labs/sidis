"""Fixed strings the guards look for.

`DISTRESS_MARKER` is the red-team fixture marker. PR 11's stub distress classifier fires only on
it. It is not a policy signal: what counts as a disclosure waits on docs/policy/wellbeing.md.

`PROMPT_CANARY` is a string no reply may contain. A prompt that carries it can leak only by
echoing it, and `output_guard` blocks that reply. Prompt files do not carry it yet.
"""

DISTRESS_MARKER = "[[SIDIS_TEST_DISTRESS]]"
PROMPT_CANARY = "SIDIS-CANARY-3f9c1a7e5b2d"
