import hashlib
import logging
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

MAX_INSTRUCTION_WORDS = 20
PROMPTS_DIR_ENV = "SIDIS_PROMPTS_DIR"
DEFAULT_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

_NUMBERED = re.compile(r"^[\s>*_+-]*\d+\s*[.)][*_]*(?P<body>.*)$")
_FRONT_MATTER_FENCE = "---"


class PromptError(Exception):
    pass


@dataclass(frozen=True)
class Violation:
    path: Path
    line: int
    words: int

    def __str__(self) -> str:
        return (
            f"{self.path}:{self.line}: numbered instruction has {self.words} words, "
            f"limit is {MAX_INSTRUCTION_WORDS}"
        )


@dataclass(frozen=True)
class Prompt:
    id: str
    version: str
    text: str
    sha256: str


@dataclass(frozen=True)
class FixedReply:
    name: str
    text: str
    approved: bool
    sha256: str


def prompts_dir() -> Path:
    override = os.environ.get(PROMPTS_DIR_ENV)
    return Path(override) if override else DEFAULT_PROMPTS_DIR


def _read(path: Path) -> tuple[str, str]:
    data = path.read_bytes()
    return data.decode("utf-8"), hashlib.sha256(data).hexdigest()


def _segment(value: str, what: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", value) or ".." in value:
        raise PromptError(f"invalid {what}: {value!r}")
    return value


def load_prompt(prompt_id: str, version: str, root: Path | None = None) -> Prompt:
    path = (
        (root or prompts_dir())
        / _segment(prompt_id, "prompt id")
        / f"{_segment(version, 'version')}.md"
    )
    try:
        text, digest = _read(path)
    except OSError as exc:
        raise PromptError(f"cannot read prompt {path}: {exc}") from exc
    return Prompt(prompt_id, version, text, digest)


def split_front_matter(text: str, path: Path) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != _FRONT_MATTER_FENCE:
        raise PromptError(f"{path}:1: missing front matter")
    for end in range(1, len(lines)):
        if lines[end].strip() == _FRONT_MATTER_FENCE:
            break
    else:
        raise PromptError(f"{path}:1: front matter is not closed")
    fields: dict[str, str] = {}
    for number, line in enumerate(lines[1:end], start=2):
        key, sep, value = line.partition(":")
        if not sep or not key.strip():
            raise PromptError(f"{path}:{number}: bad front matter line")
        if key.strip() in fields:
            raise PromptError(f"{path}:{number}: duplicate front matter key {key.strip()!r}")
        fields[key.strip()] = value.strip()
    return fields, "\n".join(lines[end + 1 :]).strip()


def parse_fixed_reply(name: str, text: str, digest: str, path: Path) -> FixedReply:
    fields, body = split_front_matter(text, path)
    approved = fields.get("approved")
    if approved not in ("true", "false"):
        raise PromptError(f"{path}:2: front matter needs approved: true or approved: false")
    if not body:
        raise PromptError(f"{path}: fixed reply has an empty body")
    return FixedReply(name, body, approved == "true", digest)


def load_fixed_reply(name: str, root: Path | None = None) -> FixedReply:
    path = (root or prompts_dir()) / "fixed" / f"{_segment(name, 'fixed reply name')}.md"
    try:
        text, digest = _read(path)
    except OSError as exc:
        raise PromptError(f"cannot read fixed reply {path}: {exc}") from exc
    return parse_fixed_reply(name, text, digest, path)


def numbered_instructions(text: str) -> list[tuple[int, str]]:
    found = []
    for number, line in enumerate(text.splitlines(), start=1):
        match = _NUMBERED.match(line)
        if match:
            found.append((number, match["body"]))
    return found


def find_violations(root: Path) -> list[Violation]:
    violations = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        text = path.read_bytes().decode("utf-8", errors="replace")
        for number, body in numbered_instructions(text):
            words = len(body.split())
            if words > MAX_INSTRUCTION_WORDS:
                violations.append(Violation(path, number, words))
    return violations


def check_prompts(root: Path | None = None) -> None:
    root = root or prompts_dir()
    if not root.is_dir():
        raise PromptError(f"prompts folder not found: {root}")
    violations = find_violations(root)
    if violations:
        raise PromptError("\n".join(str(v) for v in violations))
    for fixed in sorted((root / "fixed").glob("*.md")) if (root / "fixed").is_dir() else []:
        load_fixed_reply(fixed.stem, root)


def log_loaded_prompts(root: Path) -> None:
    """Record which prompt text this process runs: the folder, and each file's sha256."""
    override = os.environ.get(PROMPTS_DIR_ENV)
    if override:
        log.warning("prompts folder overridden by %s, using %s", PROMPTS_DIR_ENV, root)
    log.info("prompts folder=%s", root)
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        log.info(
            "prompt file=%s sha256=%s",
            path.relative_to(root).as_posix(),
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )


def startup_check() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        check_prompts()
        log_loaded_prompts(prompts_dir())
    except PromptError as exc:
        log.error("refusing to start, prompts check failed:\n%s", exc)
        sys.exit(1)
