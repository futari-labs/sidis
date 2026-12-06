import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Self

from aiogram.methods import GetMe
from aiogram.methods.base import Response
from aiogram.types import Message, Update
from aiohttp import web

BOT_ID = 1
BLOCKED_DESCRIPTION = "Forbidden: bot was blocked by the user"
BOT_USERNAME = "sidis_fake_bot"
DEFAULT_LIMIT = 100
MAX_LONG_POLL = 5.0


@dataclass
class Call:
    seq: int
    t: float
    method: str
    params: dict[str, str]
    update_ids: list[int] = field(default_factory=list)

    @property
    def offset(self) -> int | None:
        raw = self.params.get("offset")
        return int(raw) if raw else None

    @property
    def chat_id(self) -> int | None:
        raw = self.params.get("chat_id")
        return int(raw) if raw else None


def private_message_update(update_id: int, user_id: int, text: str) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": int(time.time()),
            "chat": {"id": user_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Synthetic"},
            "text": text,
        },
    }


class FakeTelegram:
    def __init__(self) -> None:
        self.retained: dict[int, dict[str, Any]] = {}
        self.calls: list[Call] = []
        self.handed_at: dict[int, float] = {}
        self.sent_at: list[tuple[int, float, str]] = []
        self.blocked_chats: set[int] = set()
        self.failing_chats: set[int] = set()
        self._next_update_id = 1
        self._wake = asyncio.Event()
        self._runner: web.AppRunner | None = None
        self.port = 0
        self.admin_token: str | None = None
        self.admin: Self | None = None

    def enable_admin(self, token: str) -> Self:
        """Serve a second bot on this port. Its updates and call log are separate."""
        self.admin_token = token
        self.admin = FakeTelegram()
        return self.admin

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self, port: int = 0) -> None:
        app = web.Application()
        app.router.add_post("/bot{token}/{method}", self._bot_api)
        app.router.add_post("/control/inject", self._control_inject)
        app.router.add_get("/control/calls", self._control_calls)
        self._runner = web.AppRunner(app, handler_cancellation=True)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    def inject(self, user_id: int, text: str, update_id: int | None = None) -> int:
        if update_id is None:
            update_id = self._next_update_id
        self.inject_raw(private_message_update(update_id, user_id, text))
        return update_id

    def inject_raw(self, update: dict[str, Any]) -> None:
        Update.model_validate(update)
        update_id = update["update_id"]
        self._next_update_id = max(self._next_update_id, update_id + 1)
        self.retained[update_id] = update
        self._wake.set()

    def block_chat(self, chat_id: int) -> None:
        """Answer sendMessage for this chat with Telegram's 403, as if the user blocked the bot."""
        self.blocked_chats.add(chat_id)

    def fail_chat(self, chat_id: int) -> None:
        """Answer sendMessage for this chat with a 502 until it leaves `failing_chats`."""
        self.failing_chats.add(chat_id)

    def calls_to(self, method: str) -> list[Call]:
        return [call for call in self.calls if call.method == method]

    def sent_messages(self) -> list[Call]:
        return self.calls_to("sendMessage")

    def sent_to(self, chat_id: int) -> list[Call]:
        return [call for call in self.sent_messages() if call.chat_id == chat_id]

    async def wait_until(self, predicate: Any, within: float = 10.0) -> bool:
        deadline = time.monotonic() + within
        while time.monotonic() < deadline:
            if predicate():
                return True
            await asyncio.sleep(0.02)
        return bool(predicate())

    def _record(self, method: str, params: dict[str, str]) -> Call:
        call = Call(seq=len(self.calls), t=time.monotonic(), method=method, params=params)
        self.calls.append(call)
        return call

    async def _bot_api(self, request: web.Request) -> web.Response:
        method = request.match_info["method"]
        params = {k: str(v) for k, v in (await request.post()).items()}
        if self.admin is not None and request.match_info["token"] == self.admin_token:
            return await self.admin._serve(method, params)
        return await self._serve(method, params)

    async def _serve(self, method: str, params: dict[str, str]) -> web.Response:
        call = self._record(method, params)
        if method == "getUpdates":
            return await self._get_updates(call)
        if method == "getMe":
            return self._ok(self._get_me())
        if method == "sendMessage":
            chat_id = int(params["chat_id"])
            if chat_id in self.blocked_chats:
                return self._forbidden()
            if chat_id in self.failing_chats:
                return self._bad_gateway()
            self.sent_at.append((chat_id, call.t, params["text"]))
            message = Message.model_validate(
                {
                    "message_id": len(self.sent_at),
                    "date": int(time.time()),
                    "chat": {"id": chat_id, "type": "private"},
                    "from": {"id": BOT_ID, "is_bot": True, "first_name": "sidis"},
                    "text": params["text"],
                }
            )
            return self._ok(message.model_dump(mode="json", exclude_none=True))
        return self._ok(True)

    async def _get_updates(self, call: Call) -> web.Response:
        offset = call.offset
        if offset is not None:
            for update_id in [u for u in self.retained if u < offset]:
                del self.retained[update_id]
        limit = int(call.params.get("limit", DEFAULT_LIMIT))
        timeout = min(float(call.params.get("timeout", 0)), MAX_LONG_POLL)
        deadline = time.monotonic() + timeout
        while not self.retained and time.monotonic() < deadline:
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), deadline - time.monotonic())
            except TimeoutError:
                break
        batch = [self.retained[u] for u in sorted(self.retained)][:limit]
        now = time.monotonic()
        for update in batch:
            self.handed_at.setdefault(update["update_id"], now)
            call.update_ids.append(update["update_id"])
        return self._ok(batch)

    @staticmethod
    def _get_me() -> dict[str, Any]:
        model = GetMe.__returning__
        fields: dict[str, Any] = {
            name: False for name, info in model.model_fields.items() if info.is_required()
        }
        fields.update(id=BOT_ID, is_bot=True, first_name="sidis", username=BOT_USERNAME)
        return model(**fields).model_dump(mode="json", exclude_none=True)

    @staticmethod
    def _forbidden() -> web.Response:
        body = Response[bool](ok=False, error_code=403, description=BLOCKED_DESCRIPTION)
        return web.json_response(body.model_dump(mode="json", exclude_none=True), status=403)

    @staticmethod
    def _bad_gateway() -> web.Response:
        body = Response[bool](ok=False, error_code=502, description="Bad Gateway")
        return web.json_response(body.model_dump(mode="json", exclude_none=True), status=502)

    @staticmethod
    def _ok(result: Any) -> web.Response:
        return web.json_response({"ok": True, "result": result})

    async def _control_inject(self, request: web.Request) -> web.Response:
        body = await request.json()
        update_id = self.inject(int(body["user_id"]), body["text"], body.get("update_id"))
        return web.json_response({"update_id": update_id})

    async def _control_calls(self, request: web.Request) -> web.Response:
        return web.json_response(
            [{"seq": c.seq, "t": c.t, "method": c.method, "params": c.params} for c in self.calls]
        )
