from typing import Self

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from sidis.db.models import Verdict


class SentinelVerdict(BaseModel):
    """What the Sentinel returns for one draft. Anything else is rejected at the boundary.

    A REVISE names the rules it applied and why. ESCALATE and FALLBACK say why. An APPROVE
    carries no reason, so the reason column only ever explains a draft that did not pass.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    verdict: Verdict
    rule_ids: list[str]
    revision_reason: str | None = None

    @field_validator("rule_ids")
    @classmethod
    def _rule_ids_are_named(cls, rule_ids: list[str]) -> list[str]:
        if any(not rule_id.strip() for rule_id in rule_ids):
            raise ValueError("a rule id may not be blank")
        return rule_ids

    @model_validator(mode="after")
    def _verdict_matches_its_evidence(self) -> Self:
        if self.verdict is Verdict.APPROVE:
            if self.revision_reason is not None:
                raise ValueError("an APPROVE carries no revision_reason")
        elif not (self.revision_reason or "").strip():
            raise ValueError(f"a {self.verdict.value} needs a revision_reason")
        if self.verdict is Verdict.REVISE and not self.rule_ids:
            raise ValueError("a REVISE must name the rule ids it applied")
        return self
