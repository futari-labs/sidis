from sidis.db.keys import LearnerKind


def tester_may_be_served(
    learner_key: str, telegram_user_id: int, admin_telegram_ids: frozenset[int]
) -> bool:
    """A tester is served only while its ID is in the ADMIN_TELEGRAM_IDS loaded at startup."""
    if not learner_key.startswith(LearnerKind.TESTER.value):
        return True
    return telegram_user_id in admin_telegram_ids
