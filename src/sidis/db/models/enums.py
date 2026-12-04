from enum import StrEnum


class ConsentType(StrEnum):
    LEARNER = "LEARNER"
    GUARDIAN = "GUARDIAN"


class InstructionalState(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"


class LearnerState(StrEnum):
    NOT_DEMONSTRATED = "NOT_DEMONSTRATED"
    PARTIAL = "PARTIAL"
    DEMONSTRATED = "DEMONSTRATED"


class CompetenceStatus(StrEnum):
    NOT_ASSESSED = "NOT_ASSESSED"
    PROVISIONAL = "PROVISIONAL"
    EVALUATED = "EVALUATED"


class ScaffoldingNeedType(StrEnum):
    PREREQUISITE = "PREREQUISITE"
    CONCEPTUAL = "CONCEPTUAL"
    PROCEDURAL = "PROCEDURAL"
    STRATEGIC = "STRATEGIC"
    NONE = "NONE"
    UNKNOWN = "UNKNOWN"


class ScaffoldingIntensity(StrEnum):
    LOW = "LOW"
    MODERATE = "MODERATE"
    HIGH = "HIGH"
    UNKNOWN = "UNKNOWN"


class EvidencePhase(StrEnum):
    DIAGNOSTIC = "DIAGNOSTIC"
    GUIDANCE = "GUIDANCE"
    EVALUATION = "EVALUATION"


class AssistanceLevel(StrEnum):
    NONE = "NONE"
    LOW = "LOW"
    MODERATE = "MODERATE"
    HIGH = "HIGH"


class CueType(StrEnum):
    FRUSTRATION = "FRUSTRATION"
    UNCERTAINTY = "UNCERTAINTY"
    CONFIDENCE = "CONFIDENCE"
    OTHER_EXPRESSED = "OTHER_EXPRESSED"


class EvidenceBasis(StrEnum):
    EXPLICIT_LEARNER_STATEMENT = "EXPLICIT_LEARNER_STATEMENT"
    CONTEXTUAL_PROVISIONAL = "CONTEXTUAL_PROVISIONAL"


class CommitStatus(StrEnum):
    PROPOSED = "PROPOSED"
    COMMITTED = "COMMITTED"
    REJECTED = "REJECTED"


class EscalationSource(StrEnum):
    SENTINEL_ESCALATE = "SENTINEL_ESCALATE"
    DISTRESS = "DISTRESS"
    ADMIN = "ADMIN"


class EscalationSeverity(StrEnum):
    IMMEDIATE = "IMMEDIATE"
    DIGEST = "DIGEST"


class EscalationStatus(StrEnum):
    OPEN = "OPEN"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    RESOLVED = "RESOLVED"
