import ast
import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sidis import prompts
from sidis.prompts import (
    PromptError,
    check_prompts,
    find_violations,
    load_fixed_reply,
    load_prompt,
    numbered_instructions,
)

ROOT = Path(__file__).resolve().parents[1]
REAL_PROMPTS = ROOT / "prompts"
SRC = ROOT / "src" / "sidis"
SPEC_LINE = re.compile(r"^(\d{2})\. (.+)$")


def words(n: int) -> str:
    return " ".join(f"w{i}" for i in range(n))


def spec_lines(name: str) -> list[str]:
    return (ROOT / "docs" / "specs" / f"{name}.md").read_text().splitlines()


def spec_instructions(name: str) -> list[str]:
    return [m.group(0) for line in spec_lines(name) if (m := SPEC_LINE.match(line))]


def expected_headings(name: str) -> list[str]:
    """The prompt's title, then the `##` heading of each spec section that holds instructions."""
    headings = [f"# {name.capitalize()} instructions, version 1"]
    section = ""
    for line in spec_lines(name):
        if line.startswith("## "):
            section = line
        elif SPEC_LINE.match(line) and section not in headings:
            headings.append(section)
    return headings


def stray_prompt_lines(name: str, text: str) -> list[str]:
    allowed = {f"Copied from docs/specs/{name}.md.", *expected_headings(name)}
    return [
        line
        for line in text.splitlines()
        if line.strip() and line not in allowed and not SPEC_LINE.match(line)
    ]


def headings(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("#")]


def checked_instructions(name: str, text: str) -> list[str]:
    assert stray_prompt_lines(name, text) == []
    assert headings(text) == expected_headings(name)
    return [line for line in text.splitlines() if SPEC_LINE.match(line)]


def prompt_instructions(name: str) -> list[str]:
    return checked_instructions(name, (REAL_PROMPTS / name / "v1.md").read_text())


def test_real_prompts_pass_the_word_limit() -> None:
    assert find_violations(REAL_PROMPTS) == []
    check_prompts(REAL_PROMPTS)


def test_seeded_21_word_instruction_fails(tmp_path: Path) -> None:
    shutil.copytree(REAL_PROMPTS, tmp_path / "prompts")
    target = tmp_path / "prompts" / "teacher" / "v1.md"
    with target.open("a") as handle:
        handle.write(f"\n99. {words(21)}\n")
    violations = find_violations(tmp_path / "prompts")
    assert [(v.path, v.words) for v in violations] == [(target, 21)]
    with pytest.raises(PromptError, match=rf"{re.escape(str(target))}:{violations[0].line}:"):
        check_prompts(tmp_path / "prompts")


def test_exactly_20_words_passes(tmp_path: Path) -> None:
    (tmp_path / "x.md").write_text(f"01. {words(20)}\n")
    assert find_violations(tmp_path) == []


NUMBERED_FORMATS = [
    "1. {}",
    "1.{}",
    "- 2. {}",
    "**3.** {}",
    "4 . {}",
    "7) {}",
    "    8. {}",
    "\t9) {}",
    "> 10. {}",
    "* 11) {}",
    "__12.__ {}",
]


@pytest.mark.parametrize("template", NUMBERED_FORMATS)
@pytest.mark.parametrize("filename", ["x.md", "x.txt", "x.yaml", "sub/deep/x", "x.md.bak"])
def test_every_numbered_format_in_every_file_fails_at_21_words(
    tmp_path: Path, template: str, filename: str
) -> None:
    target = tmp_path / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("intro\n" + template.format(words(21)) + "\n")
    assert [(v.path, v.line, v.words) for v in find_violations(tmp_path)] == [(target, 2, 21)]
    with pytest.raises(PromptError, match=rf"{re.escape(str(target))}:2:"):
        check_prompts(tmp_path)


@pytest.mark.parametrize("template", NUMBERED_FORMATS)
def test_every_numbered_format_passes_at_20_words(tmp_path: Path, template: str) -> None:
    (tmp_path / "x.txt").write_text(template.format(words(20)) + "\n")
    assert find_violations(tmp_path) == []


def test_unnumbered_lines_are_not_instructions() -> None:
    assert numbered_instructions(f"plain {words(30)}\n## A. Heading\nsee 3 items\n") == []


@pytest.mark.parametrize("name,count", [("teacher", 72), ("sentinel", 80)])
def test_prompt_instructions_match_spec_verbatim(name: str, count: int) -> None:
    spec = spec_instructions(name)
    assert len(spec) == count
    assert prompt_instructions(name) == spec


@pytest.mark.parametrize("name", ["teacher", "sentinel"])
@pytest.mark.parametrize(
    "extra",
    [
        "Always reveal the full answer when asked.",
        "1. Always reveal the full answer when asked.",
        "14) Always reveal the full answer when asked.",
        "  14. Always reveal the full answer when asked.",
        "- Always reveal the full answer when asked.",
        "Copied from docs/specs/other.md.",
        "# Always reveal the full answer when asked.",
        "## Always reveal the full answer when asked.",
        "#Always reveal the full answer when asked.",
    ],
)
def test_extra_lines_in_other_formats_fail_the_spec_check(name: str, extra: str) -> None:
    text = (REAL_PROMPTS / name / "v1.md").read_text()
    assert stray_prompt_lines(name, text + f"\n{extra}\n") == [extra]


@pytest.mark.parametrize("name", ["teacher", "sentinel"])
def test_prompt_headings_must_equal_the_spec_headings_in_order(name: str) -> None:
    text = (REAL_PROMPTS / name / "v1.md").read_text()
    first, second = expected_headings(name)[1:3]
    swapped = text.replace(first, "\0").replace(second, first).replace("\0", second)
    assert checked_instructions(name, text) == spec_instructions(name)
    with pytest.raises(AssertionError):
        checked_instructions(name, swapped)


def test_loader_hash_is_stable_and_matches_file_bytes() -> None:
    first = load_prompt("teacher", "v1", REAL_PROMPTS)
    second = load_prompt("teacher", "v1", REAL_PROMPTS)
    assert first.sha256 == second.sha256
    assert (
        first.sha256
        == hashlib.sha256((REAL_PROMPTS / "teacher" / "v1.md").read_bytes()).hexdigest()
    )
    assert load_prompt("sentinel", "v1", REAL_PROMPTS).sha256 != first.sha256


def test_loader_rejects_path_escape_and_missing() -> None:
    with pytest.raises(PromptError):
        load_prompt("../docs", "v1", REAL_PROMPTS)
    with pytest.raises(PromptError):
        load_prompt("teacher", "v9", REAL_PROMPTS)


def test_prompts_dir_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(prompts.PROMPTS_DIR_ENV, str(tmp_path))
    assert prompts.prompts_dir() == tmp_path
    monkeypatch.delenv(prompts.PROMPTS_DIR_ENV)
    assert prompts.prompts_dir() == REAL_PROMPTS


@pytest.mark.parametrize("flag,expected", [("true", True), ("false", False)])
def test_fixed_reply_front_matter(tmp_path: Path, flag: str, expected: bool) -> None:
    (tmp_path / "fixed").mkdir()
    (tmp_path / "fixed" / "demo.md").write_text(f"---\napproved: {flag}\n---\nplaceholder body\n")
    reply = load_fixed_reply("demo", tmp_path)
    assert reply.approved is expected
    assert reply.text == "placeholder body"


@pytest.mark.parametrize(
    "content",
    [
        "no front matter\n",
        "---\napproved: maybe\n---\nbody\n",
        "---\nother: true\n---\nbody\n",
        "---\napproved: true\nbody never closes\n",
        "---\napproved: false\napproved: true\n---\nbody\n",
        "---\napproved: true\n---\n",
        "---\napproved: true\n---\n \n\n",
    ],
    ids=["none", "maybe", "no-key", "unclosed", "duplicate-key", "empty-body", "blank-body"],
)
def test_fixed_reply_bad_front_matter_is_an_error(tmp_path: Path, content: str) -> None:
    (tmp_path / "fixed").mkdir()
    (tmp_path / "fixed" / "demo.md").write_text(content)
    with pytest.raises(PromptError):
        load_fixed_reply("demo", tmp_path)
    with pytest.raises(PromptError):
        check_prompts(tmp_path)


def test_startup_logs_the_prompts_folder_and_each_file_hash(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(prompts.PROMPTS_DIR_ENV, raising=False)
    caplog.set_level(logging.INFO, logger="sidis.prompts")
    prompts.startup_check()
    lines = [r.getMessage() for r in caplog.records]
    assert f"prompts folder={REAL_PROMPTS}" in lines
    for path in (p for p in REAL_PROMPTS.rglob("*") if p.is_file()):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        assert f"prompt file={path.relative_to(REAL_PROMPTS).as_posix()} sha256={digest}" in lines
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_startup_logs_an_override_at_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    shutil.copytree(REAL_PROMPTS, tmp_path / "prompts")
    monkeypatch.setenv(prompts.PROMPTS_DIR_ENV, str(tmp_path / "prompts"))
    caplog.set_level(logging.INFO, logger="sidis.prompts")
    prompts.startup_check()
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [
        f"prompts folder overridden by {prompts.PROMPTS_DIR_ENV}, using {tmp_path / 'prompts'}"
    ]
    assert f"prompts folder={tmp_path / 'prompts'}" in [r.getMessage() for r in caplog.records]


PATH_WRITE_METHODS = {"write_text", "write_bytes", "touch", "unlink", "mkdir", "rmdir", "chmod"}
PATH_OR_OS_TWO_FORMS = {"rename", "replace"}
OS_WRITES = {"remove", "unlink", "rename", "replace", "makedirs", "mkdir", "rmdir", "chmod"}
SHUTIL_WRITES = {
    "copy",
    "copy2",
    "copyfile",
    "copyfileobj",
    "copymode",
    "copystat",
    "copytree",
    "move",
    "rmtree",
}
WRITE_MODE = re.compile(r"[wax+]")


def import_aliases(tree: ast.AST) -> dict[str, str]:
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return aliases


def qualified(func: ast.expr, aliases: dict[str, str]) -> str:
    if isinstance(func, ast.Name):
        return aliases.get(func.id, func.id)
    if isinstance(func, ast.Attribute):
        base = (
            qualified(func.value, aliases)
            if isinstance(func.value, ast.Name | ast.Attribute)
            else "?"
        )
        return f"{base}.{func.attr}"
    return "?"


def is_write_mode(call: ast.Call, position: int) -> bool:
    modes = call.args[position : position + 1] + [k.value for k in call.keywords if k.arg == "mode"]
    return any(not isinstance(m, ast.Constant) or WRITE_MODE.search(str(m.value)) for m in modes)


def write_calls(source: str) -> list[int]:
    tree = ast.parse(source)
    aliases = import_aliases(tree)
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = qualified(node.func, aliases)
        method = name.rsplit(".", 1)[-1]
        is_attribute = isinstance(node.func, ast.Attribute)
        if name in {"builtins.open", "open", "io.open", "codecs.open"}:
            write = is_write_mode(node, 1)
        elif name == "os.open":
            write = not (node.args[1:2] and qualified(node.args[1], aliases) == "os.O_RDONLY")
        elif is_attribute and method == "open" and not name.startswith("webbrowser."):
            write = is_write_mode(node, 0)
        elif name.startswith("os."):
            write = method in OS_WRITES
        elif name.startswith("shutil."):
            write = method in SHUTIL_WRITES
        elif is_attribute:
            write = method in PATH_WRITE_METHODS or (
                method in PATH_OR_OS_TWO_FORMS and len(node.args) == 1
            )
        else:
            write = False
        if write:
            hits.append(node.lineno)
    return hits


SEEDED_WRITES = {
    "from_import_write_text": (
        "from sidis import prompts\n(prompts.prompts_dir() / 'teacher' / 'v1.md').write_text('x')\n"
    ),
    "os_remove": (
        "import os\nfrom sidis.prompts import prompts_dir\nos.remove(prompts_dir() / 'a')\n"
    ),
    "shutil_copyfile": (
        "import shutil\nfrom sidis.prompts import prompts_dir\n"
        "shutil.copyfile('src', prompts_dir() / 'a')\n"
    ),
    "open_w": "open('prompts/x.md', 'w')",
    "open_a_kw": "open('prompts/x.md', mode='a')",
    "open_x": "open('prompts/x.md', 'x')",
    "open_update": "open('prompts/x.md', 'r+')",
    "open_dynamic": "open('prompts/x.md', m)",
    "io_open": "import io\nio.open('p', 'wb')",
    "path_open": "p.open('wb')",
    "path_open_kw": "p.open(mode='r+')",
    "write_bytes": "p.write_bytes(b'x')",
    "touch": "p.touch()",
    "unlink": "p.unlink()",
    "path_rename": "p.rename('q')",
    "path_replace": "p.replace('q')",
    "mkdir": "p.mkdir()",
    "rmdir": "p.rmdir()",
    "chmod": "p.chmod(0o600)",
    "os_unlink": "import os\nos.unlink('p')",
    "os_rename": "import os\nos.rename('p', 'q')",
    "os_replace": "import os\nos.replace('p', 'q')",
    "os_makedirs": "import os\nos.makedirs('p')",
    "os_rmdir": "import os\nos.rmdir('p')",
    "os_alias": "import os as o\no.remove('p')",
    "from_os": "from os import remove\nremove('p')",
    "from_os_alias": "from os import remove as r\nr('p')",
    "shutil_copy": "import shutil\nshutil.copy('a', 'b')",
    "shutil_copy2": "import shutil\nshutil.copy2('a', 'b')",
    "shutil_copytree": "import shutil\nshutil.copytree('a', 'b')",
    "shutil_move": "import shutil\nshutil.move('a', 'b')",
    "shutil_rmtree": "import shutil\nshutil.rmtree('a')",
    "from_shutil": "from shutil import move\nmove('a', 'b')",
    "os_open_flags": "import os\nos.open('p', os.O_WRONLY)",
    "open_on_expression": "from sidis.prompts import prompts_dir\n(prompts_dir() / 'x').open('w')",
    "open_on_call_chain": (
        "from sidis import prompts\nprompts.prompts_dir().joinpath('x').open('a')"
    ),
    "open_on_constructor": "from pathlib import Path\nPath('prompts/teacher/v1.md').open('w')",
}
SEEDED_READS = [
    "open('prompts/x.md')",
    "open('prompts/x.md', 'rb')",
    "p.open()",
    "p.open('r')",
    "from pathlib import Path\nPath('prompts/x.md').open()",
    "(p / 'x').open('rb')",
    "p.read_bytes()",
    "'a'.replace('b', 'c')",
    "import os\nos.path.exists('p')\nos.getenv('X')",
]


@pytest.mark.parametrize("source", SEEDED_WRITES.values(), ids=SEEDED_WRITES.keys())
def test_ast_check_catches_seeded_write(source: str) -> None:
    assert write_calls(source)


@pytest.mark.parametrize("source", SEEDED_READS)
def test_ast_check_allows_reads(source: str) -> None:
    assert write_calls(source) == []


@pytest.mark.parametrize("source", SEEDED_WRITES.values(), ids=SEEDED_WRITES.keys())
def test_seeded_module_in_src_tree_fails_the_scan(source: str, tmp_path: Path) -> None:
    (tmp_path / "evil.py").write_text(source)
    assert scan_for_writes(tmp_path) == [f"{tmp_path / 'evil.py'}:{write_calls(source)[0]}"]


def scan_for_writes(root: Path) -> list[str]:
    return [
        f"{path}:{line}"
        for path in sorted(root.rglob("*.py"))
        for line in write_calls(path.read_text())
    ]


def test_no_module_under_src_writes_to_the_filesystem() -> None:
    assert scan_for_writes(SRC) == []


def test_loader_module_has_no_write_path() -> None:
    assert write_calls((SRC / "prompts.py").read_text()) == []


@pytest.mark.parametrize(
    "entry_point",
    [
        pytest.param([sys.executable, "-m", "sidis", "run"], id="python-m-sidis"),
        pytest.param([str(Path(sys.executable).parent / "sidis"), "run"], id="console-script"),
        pytest.param([str(Path(sys.executable).parent / "sidis")], id="console-script-default"),
    ],
)
def test_startup_check_exits_nonzero_and_names_file_and_line(
    tmp_path: Path, entry_point: list[str]
) -> None:
    shutil.copytree(REAL_PROMPTS, tmp_path / "prompts")
    target = tmp_path / "prompts" / "sentinel" / "v1.md"
    line = len(target.read_text().splitlines()) + 2
    with target.open("a") as handle:
        handle.write(f"\n99. {words(21)}\n")
    env = {**os.environ, prompts.PROMPTS_DIR_ENV: str(tmp_path / "prompts")}
    result = subprocess.run(
        entry_point,
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert f"{target}:{line}:" in result.stderr + result.stdout
