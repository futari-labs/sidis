"""One passing and one failing record per rule in docs/specs/schema.md section 6."""

import uuid
from datetime import UTC, datetime, timedelta

from sidis.db.models import (
    AssistanceLevel,
    CommitStatus,
    CompetenceStatus,
    ConsentType,
    InstructionalState,
    LearnerState,
    TurnCategory,
    TurnStatus,
)
from sidis.db.models.records import (
    AffectiveCueData,
    CompetenceEvidenceData,
    ConsentRecordData,
    LearnerChunkStateData,
    SentinelReviewData,
    StateTransitionAuditData,
    TurnData,
)
from sidis.db.rules import (
    RuleId,
    check_evidence,
    check_state,
    competence_level_in_range,
    completion_does_not_promote,
    consent_allows_service,
    cue_expires_by_session_end,
    cue_is_active,
    demonstrated_is_supported,
    revision_within_limit,
    scaffold_exposure_count,
    transition_is_traceable,
    turn_relevance_is_valid,
)

PASS_LEVEL = 2
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
EVIDENCE_ID = uuid.uuid4()


def rules_of(violations: list) -> set[RuleId]:
    return {v.rule for v in violations}


def state(**overrides: object) -> LearnerChunkStateData:
    fields: dict = {
        "learner_key": "syn_a",
        "chunk_id": "c1",
        "instructional_state": InstructionalState.IN_PROGRESS,
        "learner_state": LearnerState.PARTIAL,
        "competence_level": 2,
        "competence_status": CompetenceStatus.EVALUATED,
        "evaluation_completed": True,
        "last_evidence_id": EVIDENCE_ID,
    }
    return LearnerChunkStateData(**(fields | overrides))


def evidence(**overrides: object) -> CompetenceEvidenceData:
    fields: dict = {
        "evidence_id": EVIDENCE_ID,
        "learner_key": "syn_a",
        "chunk_id": "c1",
        "competence_level": 3,
        "competence_status": CompetenceStatus.EVALUATED,
        "independent_performance": True,
        "assistance_level": AssistanceLevel.NONE,
    }
    return CompetenceEvidenceData(**(fields | overrides))


def turn(**overrides: object) -> TurnData:
    fields: dict = {
        "turn_status": TurnStatus.DELIVERED,
        "turn_category": TurnCategory.INSTRUCTIONAL_GUIDANCE,
        "pedagogically_relevant": True,
    }
    return TurnData(**(fields | overrides))


def demonstrated(**overrides: object) -> LearnerChunkStateData:
    return state(learner_state=LearnerState.DEMONSTRATED, **overrides)


def test_level_in_range_passes_for_null_and_0_to_3() -> None:
    assert all(not competence_level_in_range(level) for level in (None, 0, 1, 2, 3))


def test_level_4_and_minus_1_fail() -> None:
    assert rules_of(competence_level_in_range(4)) == {RuleId.LEVEL_RANGE}
    assert rules_of(competence_level_in_range(-1)) == {RuleId.LEVEL_RANGE}


def test_null_level_is_not_a_failing_score() -> None:
    unscored = evidence(competence_level=None, competence_status=CompetenceStatus.NOT_ASSESSED)
    assert check_evidence(unscored) == []
    assert rules_of(demonstrated_is_supported(demonstrated(), unscored, pass_level=0)) == {
        RuleId.DEMONSTRATED_NEEDS_EVIDENCE
    }


def test_not_assessed_blank_state_passes() -> None:
    blank = state(
        competence_status=CompetenceStatus.NOT_ASSESSED,
        competence_level=None,
        evaluation_completed=False,
    )
    assert check_state(blank) == []


def test_not_assessed_with_a_level_fails_on_state_and_evidence() -> None:
    bad_state = state(competence_status=CompetenceStatus.NOT_ASSESSED, evaluation_completed=False)
    assert rules_of(check_state(bad_state)) == {RuleId.NOT_ASSESSED_IS_BLANK}
    bad_evidence = evidence(competence_status=CompetenceStatus.NOT_ASSESSED)
    assert rules_of(check_evidence(bad_evidence)) == {RuleId.NOT_ASSESSED_IS_BLANK}


def test_not_assessed_with_evaluation_completed_fails() -> None:
    bad = state(
        competence_status=CompetenceStatus.NOT_ASSESSED,
        competence_level=None,
        evaluation_completed=True,
    )
    assert rules_of(check_state(bad)) == {RuleId.NOT_ASSESSED_IS_BLANK}


def test_demonstrated_with_independent_evaluated_evidence_passes() -> None:
    assert demonstrated_is_supported(demonstrated(), evidence(), PASS_LEVEL) == []


def test_demonstrated_without_evidence_fails() -> None:
    assert rules_of(demonstrated_is_supported(demonstrated(), None, PASS_LEVEL)) == {
        RuleId.DEMONSTRATED_NEEDS_EVIDENCE
    }


def test_demonstrated_fails_on_each_weak_evidence_record() -> None:
    weak = [
        evidence(competence_status=CompetenceStatus.PROVISIONAL),
        evidence(competence_level=1),
        evidence(independent_performance=False),
        evidence(evidence_id=uuid.uuid4()),
        evidence(chunk_id="other_chunk"),
    ]
    for record in weak:
        assert demonstrated_is_supported(demonstrated(), record, PASS_LEVEL), record


def test_non_demonstrated_state_needs_no_evidence() -> None:
    assert demonstrated_is_supported(state(), None, PASS_LEVEL) == []


def test_completion_without_promotion_passes() -> None:
    prior = state()
    done = state(instructional_state=InstructionalState.COMPLETED)
    assert completion_does_not_promote(prior, done, None, PASS_LEVEL) == []


def test_completion_that_promotes_without_evidence_fails() -> None:
    prior = state()
    done = demonstrated(instructional_state=InstructionalState.COMPLETED)
    assert rules_of(completion_does_not_promote(prior, done, None, PASS_LEVEL)) == {
        RuleId.COMPLETION_NOT_DEMONSTRATION
    }


def test_completion_that_promotes_on_evaluated_evidence_passes() -> None:
    prior = state()
    done = demonstrated(instructional_state=InstructionalState.COMPLETED)
    assert completion_does_not_promote(prior, done, evidence(), PASS_LEVEL) == []


def test_cue_expiring_before_session_end_passes() -> None:
    cue = AffectiveCueData(session_id=uuid.uuid4(), expires_at=NOW)
    assert cue_expires_by_session_end(cue, NOW) == []
    assert cue_expires_by_session_end(cue, None) == []


def test_cue_expiring_after_session_end_fails() -> None:
    cue = AffectiveCueData(session_id=uuid.uuid4(), expires_at=NOW + timedelta(minutes=1))
    assert rules_of(cue_expires_by_session_end(cue, NOW)) == {RuleId.CUE_EXPIRES_BY_SESSION_END}


def test_cue_is_active_only_in_its_own_session_before_expiry() -> None:
    session = uuid.uuid4()
    cue = AffectiveCueData(session_id=session, expires_at=NOW + timedelta(hours=1))
    assert cue_is_active(cue, session, NOW)
    assert not cue_is_active(cue, uuid.uuid4(), NOW)
    assert not cue_is_active(cue, session, NOW + timedelta(hours=2))


def test_delivered_instructional_relevant_turn_passes() -> None:
    assert turn_relevance_is_valid(turn()) == []


def test_rapport_and_noninstructional_turns_cannot_be_relevant() -> None:
    for category in (
        TurnCategory.SOCIAL_RAPPORT,
        TurnCategory.ADMIN,
        TurnCategory.TECHNICAL,
        TurnCategory.SECURITY,
    ):
        bad = turn(turn_category=category)
        assert rules_of(turn_relevance_is_valid(bad)) == {RuleId.NONINSTRUCTIONAL_NOT_RELEVANT}
        assert (
            turn_relevance_is_valid(turn(turn_category=category, pedagogically_relevant=False))
            == []
        )


def test_draft_and_rejected_turns_cannot_be_relevant() -> None:
    for status in (TurnStatus.DRAFT, TurnStatus.REJECTED):
        assert rules_of(turn_relevance_is_valid(turn(turn_status=status))) == {
            RuleId.ONLY_DELIVERED_RELEVANT
        }


def test_exposure_count_ignores_bad_flags() -> None:
    turns = [
        turn(),
        turn(),
        turn(turn_category=TurnCategory.SOCIAL_RAPPORT),
        turn(turn_status=TurnStatus.REJECTED),
        turn(pedagogically_relevant=False),
    ]
    assert scaffold_exposure_count(turns) == 2


def test_revision_numbers_0_to_2_pass() -> None:
    assert all(not revision_within_limit(SentinelReviewData(revision_number=n)) for n in (0, 1, 2))


def test_revision_number_3_fails() -> None:
    assert rules_of(revision_within_limit(SentinelReviewData(revision_number=3))) == {
        RuleId.REVISION_LIMIT
    }


def consent(kind: ConsentType, given_days_ago: int = 10, withdrawn_days_ago: int | None = None):
    return ConsentRecordData(
        learner_key="syn_a",
        consent_type=kind,
        given_at=NOW - timedelta(days=given_days_ago),
        withdrawn_at=None
        if withdrawn_days_ago is None
        else NOW - timedelta(days=withdrawn_days_ago),
    )


def test_active_learner_consent_allows_service() -> None:
    assert (
        consent_allows_service(
            "syn_a", [consent(ConsentType.LEARNER)], NOW, guardian_required=False
        )
        == []
    )


def test_no_consent_or_withdrawn_consent_blocks_service() -> None:
    assert rules_of(consent_allows_service("syn_a", [], NOW, guardian_required=False)) == {
        RuleId.CONSENT_REQUIRED
    }
    withdrawn = consent(ConsentType.LEARNER, withdrawn_days_ago=1)
    assert consent_allows_service("syn_a", [withdrawn], NOW, guardian_required=False)


def test_withdrawal_is_honoured_from_withdrawn_at_not_before() -> None:
    withdraws_later = consent(ConsentType.LEARNER, withdrawn_days_ago=-1)
    assert consent_allows_service("syn_a", [withdraws_later], NOW, guardian_required=False) == []
    assert consent_allows_service(
        "syn_a", [withdraws_later], NOW + timedelta(days=2), guardian_required=False
    )


def test_guardian_consent_is_needed_only_where_required() -> None:
    learner_only = [consent(ConsentType.LEARNER)]
    assert consent_allows_service("syn_a", learner_only, NOW, guardian_required=False) == []
    assert consent_allows_service("syn_a", learner_only, NOW, guardian_required=True)
    both = [consent(ConsentType.LEARNER), consent(ConsentType.GUARDIAN)]
    assert consent_allows_service("syn_a", both, NOW, guardian_required=True) == []


def test_consent_not_yet_given_does_not_count() -> None:
    future = consent(ConsentType.LEARNER, given_days_ago=-1)
    assert consent_allows_service("syn_a", [future], NOW, guardian_required=False)


def test_rejected_proposal_with_a_reason_is_traceable() -> None:
    audit = StateTransitionAuditData(
        commit_status=CommitStatus.REJECTED, reason="evidence too weak"
    )
    assert transition_is_traceable(audit) == []


def test_transition_without_a_reason_is_not_traceable() -> None:
    audit = StateTransitionAuditData(commit_status=CommitStatus.REJECTED, reason="  ")
    assert rules_of(transition_is_traceable(audit)) == {RuleId.TRANSITION_TRACEABLE}


def test_another_learners_consent_never_serves_this_learner() -> None:
    others = ConsentRecordData(learner_key="syn_b", consent_type=ConsentType.LEARNER, given_at=NOW)
    mine_withdrawn = consent(ConsentType.LEARNER, withdrawn_days_ago=1)
    records = [others, mine_withdrawn]
    assert consent_allows_service("syn_a", records, NOW, guardian_required=False)
    assert consent_allows_service("syn_b", records, NOW, guardian_required=False) == []
    assert consent_allows_service("syn_c", records, NOW, guardian_required=False)


def test_demonstrated_state_must_itself_be_evaluated_with_a_level_and_evidence() -> None:
    for weak in (
        demonstrated(competence_status=CompetenceStatus.PROVISIONAL),
        demonstrated(competence_level=None),
        demonstrated(last_evidence_id=None),
    ):
        assert rules_of(check_state(weak)) == {RuleId.DEMONSTRATED_NEEDS_EVIDENCE}, weak
        assert demonstrated_is_supported(weak, evidence(), PASS_LEVEL), weak
    assert check_state(demonstrated()) == []


def test_pass_level_outside_0_to_3_is_a_violation() -> None:
    for bad in (-1, 4):
        found = demonstrated_is_supported(demonstrated(), evidence(), pass_level=bad)
        assert RuleId.LEVEL_RANGE in rules_of(found), bad
    for good in (0, 3):
        assert demonstrated_is_supported(demonstrated(), evidence(), pass_level=good) == []


def test_independent_performance_needs_no_assistance_at_all() -> None:
    for level in AssistanceLevel:
        claimed = evidence(independent_performance=True, assistance_level=level)
        expected = set() if level is AssistanceLevel.NONE else {RuleId.INDEPENDENT_MEANS_UNASSISTED}
        assert rules_of(check_evidence(claimed)) == expected, level
        supported = demonstrated_is_supported(demonstrated(), claimed, PASS_LEVEL)
        assert rules_of(supported) == (
            set() if not expected else {RuleId.DEMONSTRATED_NEEDS_EVIDENCE}
        )


def test_without_independent_performance_every_assistance_level_is_allowed() -> None:
    for level in AssistanceLevel:
        assisted = evidence(independent_performance=False, assistance_level=level)
        assert check_evidence(assisted) == [], level
        assert demonstrated_is_supported(demonstrated(), assisted, PASS_LEVEL), level


def test_an_open_session_puts_no_bound_on_a_cue_and_its_close_must_clamp_it() -> None:
    cue = AffectiveCueData(session_id=uuid.uuid4(), expires_at=NOW + timedelta(days=30))
    assert cue_expires_by_session_end(cue, None) == []
    assert rules_of(cue_expires_by_session_end(cue, NOW)) == {RuleId.CUE_EXPIRES_BY_SESSION_END}


def test_a_reason_of_tabs_and_newlines_is_not_traceable() -> None:
    for blank in ("\t", "\n", " \t\r\n\x0b\x0c ", "\u00a0"):
        audit = StateTransitionAuditData(commit_status=CommitStatus.REJECTED, reason=blank)
        assert rules_of(transition_is_traceable(audit)) == {RuleId.TRANSITION_TRACEABLE}
