import re
import unicodedata

_INLINE_SPACE = re.compile(r"[^\S\n]+")


def normalise(text: str) -> str:
    """NFKC, no invisible format characters, casefolded, runs of blanks collapsed, newlines kept."""
    folded = unicodedata.normalize("NFKC", text)
    folded = "".join(char for char in folded if unicodedata.category(char) != "Cf").casefold()
    return _INLINE_SPACE.sub(" ", folded)


def alphanumerics(normalised: str) -> str:
    """Only letters and digits, so no spacing, hyphen, escape or underscore can split a string."""
    return "".join(char for char in normalised if char.isalnum())
