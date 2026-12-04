"""Fixed test marker for the one distress fixture.

PR 11's stub distress classifier fires only on this string. It is not a policy
signal: what counts as a disclosure waits on docs/policy/wellbeing.md.
"""

DISTRESS_MARKER = "[[SIDIS_TEST_DISTRESS]]"
