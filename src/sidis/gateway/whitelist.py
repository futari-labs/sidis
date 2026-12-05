from sidis.gateway.testers import tester_may_be_served


def may_serve(learner_key: str, telegram_user_id: int, admin_telegram_ids: frozenset[int]) -> bool:
    """Whether a sender with an active identity mapping may be served."""
    return tester_may_be_served(learner_key, telegram_user_id, admin_telegram_ids)
