import logging

import redis.asyncio as aioredis
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer

from sidis.config import Settings, guard_test_only_settings
from sidis.db.engine import make_engine, make_sessions
from sidis.gateway.handlers import Gateway, make_deliver
from sidis.gateway.inbox import Inbox
from sidis.gateway.recovery import make_typing
from sidis.gateway.turns import TurnRunner
from sidis.gateway.workers import Workers
from sidis.graph.build import build_graph
from sidis.graph.checkpoint import open_checkpointer
from sidis.graph.deps import GraphDeps
from sidis.logsafe import install as install_logsafe
from sidis.observability import ObservabilitySettings, init_observability

log = logging.getLogger(__name__)


async def run(settings: Settings) -> None:
    guard_test_only_settings()
    install_logsafe()
    observability = init_observability(ObservabilitySettings())
    engine = make_engine(settings.database_url)
    sessions = make_sessions(engine)
    redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    bot = Bot(
        settings.telegram_bot_token.get_secret_value(),
        session=AiohttpSession(api=TelegramAPIServer.from_base(settings.telegram_api_base)),
    )
    inbox = Inbox(redis, settings.redis_prefix)
    try:
        async with open_checkpointer(settings.database_url) as checkpointer:
            graph = build_graph(
                GraphDeps(
                    sessions=sessions,
                    deliver=make_deliver(bot, sessions),
                    reply_max_chars=settings.reply_max_chars,
                    recursion_limit=settings.recursion_limit,
                ),
                checkpointer,
                observability.callbacks(),
            )
            runner = TurnRunner(
                graph,
                inbox,
                make_typing(bot, sessions),
                1 + len(settings.turn_retry_backoff_seconds),
            )
            workers = Workers(
                inbox,
                runner.run,
                settings.max_concurrent_learners,
                settings.turn_retry_backoff_seconds,
                settings.worker_error_backoff_seconds,
            )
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
        await engine.dispose()
