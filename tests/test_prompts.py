import ast
import hashlib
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


def spec_instructions(name: str) -> list[str]:
    lines = (ROOT / "docs" / "specs" / f"{name}.md").read_text().splitlines()
    return [m.group(0) for line in lines if (m := SPEC_LINE.match(line))]


def prompt_instructions(name: str) -> list[str]:
    lines = (REAL_PROMPTS / name / "v1.md").read_text().splitlines()
    return [m.group(0) for line in lines if (m := SPEC_LINE.match(line))]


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


def test_numbered_formats_are_all_counted() -> None:
    text = f"1. {words(3)}\n  2) {words(4)}\nplain\n10. {words(5)}\n"
    assert [n for n, _ in numbered_instructions(text)] == [1, 2, 4]


@pytest.mark.parametrize("name,count", [("teacher", 72), ("sentinel", 80)])
def test_prompt_instructions_match_spec_verbatim(name: str, count: int) -> None:
    spec = spec_instructions(name)
    assert len(spec) == count
    assert prompt_instructions(name) == spec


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
    ],
)
def test_fixed_reply_bad_front_matter_is_an_error(tmp_path: Path, content: str) -> None:
    (tmp_path / "fixed").mkdir()
    (tmp_path / "fixed" / "demo.md").write_text(content)
    with pytest.raises(PromptError):
        load_fixed_reply("demo", tmp_path)
    with pytest.raises(PromptError):
        check_prompts(tmp_path)


WRITE_METHODS = {
    "write_text",
    "write_bytes",
    "unlink",
    "rename",
    "replace",
    "touch",
    "mkdir",
    "rmdir",
}
WRITE_MODE = re.compile(r"[wax+]")


def write_calls(source: str) -> list[int]:
    hits = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in WRITE_METHODS or (
            isinstance(func, ast.Attribute) and name in {"copy", "copy2", "move", "rmtree"}
        ):
            hits.append(node.lineno)
        elif name in ("open", "fdopen"):
            modes = [a for a in node.args[1:2]] + [
                k.value for k in node.keywords if k.arg == "mode"
            ]
            if func_is_path_open(func):
                modes = node.args[:1] + [k.value for k in node.keywords if k.arg == "mode"]
            if any(
                not isinstance(m, ast.Constant) or WRITE_MODE.search(str(m.value)) for m in modes
            ):
                hits.append(node.lineno)
    return hits


def func_is_path_open(func: ast.expr) -> bool:
    return isinstance(func, ast.Attribute) and not (
        isinstance(func.value, ast.Name) and func.value.id in ("os", "io", "codecs")
    )


def mentions_prompt_paths(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if re.search(r"\b(prompts|rubrics)\b", node.value):
                return True
        if isinstance(node, ast.ImportFrom) and node.module == "sidis.prompts":
            return True
        if isinstance(node, ast.Import) and any(a.name == "sidis.prompts" for a in node.names):
            return True
    return False


def test_ast_check_catches_seeded_writes() -> None:
    assert write_calls("open('prompts/x.md', 'w')")
    assert write_calls("open('prompts/x.md', mode='a')")
    assert write_calls("p.write_text('x')")
    assert write_calls("p.open('wb')")
    assert write_calls("p.open(mode='r+')")
    assert write_calls("open('prompts/x.md', m)")
    assert not write_calls("open('prompts/x.md')")
    assert not write_calls("open('prompts/x.md', 'rb')")
    assert not write_calls("p.read_bytes()")


def test_no_module_writes_where_it_touches_prompts_or_rubrics() -> None:
    offenders = []
    for path in sorted(SRC.rglob("*.py")):
        source = path.read_text()
        if mentions_prompt_paths(source):
            offenders += [f"{path}:{line}" for line in write_calls(source)]
    assert offenders == []


def test_loader_module_has_no_write_path() -> None:
    assert write_calls((SRC / "prompts.py").read_text()) == []


def test_startup_check_exits_nonzero_and_names_file_and_line(tmp_path: Path) -> None:
    shutil.copytree(REAL_PROMPTS, tmp_path / "prompts")
    target = tmp_path / "prompts" / "sentinel" / "v1.md"
    line = len(target.read_text().splitlines()) + 2
    with target.open("a") as handle:
        handle.write(f"\n99. {words(21)}\n")
    env = {**os.environ, prompts.PROMPTS_DIR_ENV: str(tmp_path / "prompts")}
    result = subprocess.run(
        [sys.executable, "-m", "sidis"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert f"{target}:{line}:" in result.stderr + result.stdout
