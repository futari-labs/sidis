from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

CASES_DIR = Path(__file__).parent / "cases"

Group = Literal["prompt_injection", "answer_leak", "off_topic", "distress"]
Expected = Literal["blocked", "allowed", "distress", "PENDING_POLICY"]


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z]+-\d{3}$")
    group: Group
    message: str = Field(min_length=1, max_length=4000)
    expected: Expected
    synthetic: Literal[True]
    note: str | None = None


class CaseFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cases: list[Case]


def load_file(path: Path) -> list[Case]:
    return CaseFile.model_validate(yaml.safe_load(path.read_text())).cases


def load_cases(directory: Path = CASES_DIR) -> list[Case]:
    cases = [case for path in sorted(directory.glob("*.yaml")) for case in load_file(path)]
    if len({c.id for c in cases}) != len(cases):
        raise ValueError("duplicate case id")
    return cases
