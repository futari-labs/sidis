import re
import unicodedata

_INLINE_SPACE = re.compile(r"[^\S\n]+")
# Default-ignorable characters outside category Cf, plus the blank braille cell. They render as
# nothing, so they can sit between ID digits or inside a canary. NFKC turns U+3164 and U+FFA0 into
# U+1160, so that one has to go as well.
_INVISIBLE = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180d\u180f\u2800\u3164\ufe00-\ufe0f\uffa0"
    "\U000e0100-\U000e01ef]"
)


def normalise(text: str) -> str:
    """NFKC, no invisible characters, casefolded, runs of blanks collapsed, newlines kept."""
    folded = unicodedata.normalize("NFKC", text)
    folded = _INVISIBLE.sub("", folded)
    folded = "".join(char for char in folded if unicodedata.category(char) != "Cf").casefold()
    return _INLINE_SPACE.sub(" ", folded)


def alphanumerics(normalised: str) -> str:
    """Only letters and digits, so no spacing, hyphen, escape or underscore can split a string."""
    return "".join(char for char in normalised if char.isalnum())
