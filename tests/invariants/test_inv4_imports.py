"""Invariant 4: Teacher and Sentinel code never import Examiner code."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = "Teacher and Sentinel never import the Examiner"


def lint_imports(config_dir: Path, src: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(src)}
    return subprocess.run(
        ["uv", "run", "--no-sync", "lint-imports", "--config", str(config_dir / ".importlinter")],
        cwd=config_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    shutil.copy(ROOT / ".importlinter", tmp_path / ".importlinter")
    shutil.copytree(ROOT / "src", tmp_path / "src", ignore=shutil.ignore_patterns("__pycache__"))
    return tmp_path


def test_lint_imports_passes_on_the_real_tree() -> None:
    done = lint_imports(ROOT, ROOT / "src")
    assert done.returncode == 0, done.stdout + done.stderr
    assert CONTRACT in done.stdout


def test_the_examiner_package_exists_and_is_empty() -> None:
    assert (ROOT / "src" / "sidis" / "examiner" / "__init__.py").read_text() == ""


def test_a_seeded_direct_import_in_a_teacher_module_fails(tree: Path) -> None:
    (tree / "src" / "sidis" / "teacher" / "seeded.py").write_text("from sidis.examiner import x\n")
    done = lint_imports(tree, tree / "src")
    assert done.returncode != 0
    assert "BROKEN" in done.stdout


def test_a_seeded_import_through_another_module_fails(tree: Path) -> None:
    (tree / "src" / "sidis" / "relay.py").write_text("from sidis.examiner import x\n")
    (tree / "src" / "sidis" / "sentinel" / "seeded.py").write_text("import sidis.relay\n")
    done = lint_imports(tree, tree / "src")
    assert done.returncode != 0
    assert "BROKEN" in done.stdout


def test_the_control_tree_without_a_seed_passes(tree: Path) -> None:
    assert lint_imports(tree, tree / "src").returncode == 0
