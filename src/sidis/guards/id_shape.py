"""Telegram-ID-shaped numbers in a reply.

A Telegram ID is 9 or more digits. A reply that writes one with spaces, dashes, dots, commas or
underscores between the digits still leaks it, so digit groups joined by a single separator
count as one number. A decimal fraction is not an ID: `3.141592654` has a 9-digit fraction.
A number written as a quantity is not an ID either: a unit right after it, or `Re =` and the
other dimensionless-number symbols right before it. Eight-digit IDs of old accounts are not
caught: at 8 digits an ordinary Fluid Mechanics count of pascals or cycles would block too.
"""

import re

MIN_DIGITS = 9

_SEPARATOR = r"[\s\-.,_'‐-―−]"
_DIGIT_GROUPS = re.compile(rf"(?<!\d)(?<!\d\.)\d+(?:{_SEPARATOR}\d+)*")
_UNIT_AFTER = re.compile(
    r"\s?(?:pa|kpa|mpa|gpa|n|kn|j|kj|w|kw|hz|k|c|f|m|cm|mm|km|kg|g|s|l|ml|min|h|atm|bar|psi"
    r"|rpm|mol|ft|lb|m/s|[cmk]?m\^?[23]|[cmk]?m[²³]|kg/m\^?3|l/s|l/min|%)(?![a-z0-9])"
)
_QUANTITY_BEFORE = re.compile(
    r"\b(?:re|ma|pr|fr|we|eu|st|sc|nu|gr|ra|bi|kn)(?:_\w+)?"
    r"\s*(?:(?:is|of|about|around|roughly|approximately|equals?|[=≈~])\s*)*$"
)


def _digit_count(groups: str) -> int:
    if re.fullmatch(r"\d+\.\d+", groups):
        return len(groups.split(".")[0])
    return sum(char.isdigit() for char in groups)


def has_telegram_id(normalised: str) -> bool:
    """True when `normalised` (from `normalise`) holds a number of 9+ digits that is no quantity."""
    for found in _DIGIT_GROUPS.finditer(normalised):
        if _digit_count(found.group()) < MIN_DIGITS:
            continue
        if _UNIT_AFTER.match(normalised, found.end()):
            continue
        if _QUANTITY_BEFORE.search(normalised[: found.start()]):
            continue
        return True
    return False
