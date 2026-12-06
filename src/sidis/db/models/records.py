"""Plain Pydantic copies of the rows the section 6 rules read.

Fields that a rule checks (levels, revision numbers) are bare ints, so a bad value reaches the
rule instead of failing at construction.
"""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from .core import TurnCategory, TurnStatus
from .enums import (
    AssistanceLevel,
    CommitStatus,
    CompetenceStatus,
    ConsentType,
    InstructionalState,
    LearnerState,
)


class Record(BaseModel):
    model_config = ConfigDict(frozen=True)


class ConsentRecordData(Record):
    learner_key: str
    consent_type: ConsentType
    given_at: datetime
    withdrawn_at: datetime | None = None


class LearnerChunkStateData(Record):
    learner_key: str
    chunk_id: str
    instructional_state: InstructionalState
    learner_state: LearnerState
    competence_level: int | None
    competence_status: CompetenceStatus
    evaluation_completed: bool
    last_evidence_id: uuid.UUID | None = None


class CompetenceEvidenceData(Record):
    evidence_id: uuid.UUID
    learner_key: str
    chunk_id: str
    competence_level: int | None
    competence_status: CompetenceStatus
    independent_performance: bool
    assistance_level: AssistanceLevel


class AffectiveCueData(Record):
    session_id: uuid.UUID
    expires_at: datetime


class TurnData(Record):
    turn_status: TurnStatus
    turn_category: TurnCategory
    pedagogically_relevant: bool


class SentinelReviewData(Record):
    revision_number: int


class StateTransitionAuditData(Record):
    commit_status: CommitStatus
    reason: str
