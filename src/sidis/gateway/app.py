import logging

import redis.asyncio as aioredis
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer

from sidis.config import Settings, guard_test_only_settings
from sidis.db.engine import make_sessions
from sidis.db.session import Role, gateway_engine, tutor_engine, verify_role
from sidis.gateway.handlers import Gateway, make_deliver
from sidis.gateway.inbox import Inbox
from sidis.gateway.turns import TurnRunner
from sidis.gateway.workers import Workers
from sidis.graph.build import build_graph
from sidis.graph.checkpoint import open_checkpointer
from sidis.graph.commit import open_commit
from sidis.graph.deps import GraphDeps
from sidis.logsafe import install as install_logsafe
from sidis.observability import ObservabilitySettings, init_observability

log = logging.getLogger(__name__)


async def run(settings: Settings) -> None:
    guard_test_only_settings()
    install_logsafe()
    observability = init_observability(ObservabilitySettings())
    tutor = tutor_engine(settings.url_for(Role.TUTOR))
    gateway_db = gateway_engine(settings.url_for(Role.GATEWAY))
    sessions = make_sessions(gateway_db)
    redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    bot = Bot(
        settings.telegram_bot_token.get_secret_value(),
        session=AiohttpSession(api=TelegramAPIServer.from_base(settings.telegram_api_base)),
    )
    inbox = Inbox(redis, settings.redis_prefix)
    try:
        await verify_role(tutor, Role.TUTOR)
        await verify_role(gateway_db, Role.GATEWAY)
        async with (
            open_checkpointer(settings.url_for(Role.CHECKPOINT)) as checkpointer,
            open_commit(settings.url_for(Role.COMMIT)) as commit,
        ):
            graph = build_graph(
                GraphDeps(
                    tutor_sessions=make_sessions(tutor),
                    commit=commit,
                    probe_load_state_write=settings.test_load_state_write,
                    deliver=make_deliver(bot, sessions),
                    reply_max_chars=settings.reply_max_chars,
                    recursion_limit=settings.recursion_limit,
                ),
                checkpointer,
                observability.callbacks(),
            )
            runner = TurnRunner(graph, inbox)
            workers = Workers(inbox, runner.run, settings.max_concurrent_learners)
            gateway = Gateway(
                bot,
                sessions,
                inbox,
                workers.notify,
                settings.log_pepper.get_secret_value(),
                settings.test_gateway_handler_delay,
            )
            dispatcher = Dispatcher()
            dispatcher.include_router(gateway.router())
            await runner.recover_all()
            for learner_key in await inbox.learners():
                workers.notify(learner_key)
            log.info("startup complete")
            try:
                await dispatcher.start_polling(
                    bot,
                    handle_as_tasks=settings.test_gateway_handle_as_tasks,
                    polling_timeout=settings.polling_timeout,
                    allowed_updates=["message"],
                )
            finally:
                await workers.close()
    finally:
        observability.flush()
        await bot.session.close()
        await redis.aclose()
        await tutor.dispose()
        await gateway_db.dispose()
