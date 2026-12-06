import uuid
from enum import StrEnum

SIDIS_NS = uuid.UUID("5d1d15a0-6f0b-4d0e-9d5e-51d15a0c0de5")


class LearnerKind(StrEnum):
    SYNTHETIC = "syn_"
    TESTER = "tst_"


def learner_kind(learner_key: str) -> LearnerKind:
    for kind in LearnerKind:
        if learner_key.startswith(kind.value) and len(learner_key) > len(kind.value):
            return kind
    raise ValueError("learner_key has no known kind prefix")


def turn_id(learner_key: str, update_id: int, role: str, revision: int) -> uuid.UUID:
    return uuid.uuid5(SIDIS_NS, f"{learner_key}:{update_id}:{role}:{revision}")


def review_id(learner_key: str, update_id: int, revision: int) -> uuid.UUID:
    return uuid.uuid5(SIDIS_NS, f"{learner_key}:{update_id}:review:{revision}")


def session_id(learner_key: str, update_id: int) -> uuid.UUID:
    return uuid.uuid5(SIDIS_NS, f"{learner_key}:{update_id}:session")


def escalation_id(learner_key: str, update_id: int, source: str) -> uuid.UUID:
    return uuid.uuid5(SIDIS_NS, f"{learner_key}:{update_id}:escalation:{source}")
