"""浏览器渠道 - 用 FastAPI + SSE 提供本地网页聊天界面

不依赖任何社交平台：启动后在浏览器打开 http://127.0.0.1:8080 即可对话。
- POST /api/chat     流式对话（SSE：thinking / content / tool / done）
- POST /api/upload   上传图片，返回本地路径供 /api/chat 引用
- GET  /uploads/...  访问已上传的图片
- GET  /api/events   主动推送订阅（供 proactive 调用 send_message 使用）
- GET  /api/history  最近消息，用于刷新后恢复
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any, AsyncIterator

import uvicorn
from fastapi import FastAPI, File, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles

from ..accounting import EXPENSE, AccountingError, AccountingStore
from ..games.gomoku import CAT, EMPTY, HUMAN, Board, GomokuAI
from ..journal import JournalError, JournalStore
from ..proactive.reminders import LocalReminders
from .base import Channel
from .doc_parse import parse_document

logger = logging.getLogger(__name__)

_MAX_HISTORY = 200
_ALLOWED_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
_MAX_UPLOAD_BYTES = 10 * 1024 * 1024
# 桌面端现成的应用图标（仓库根目录），浏览器标签页直接复用
_FAVICON = Path(__file__).resolve().parents[2] / "icon.ico"


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class WebChannel(Channel):
    name = "web"

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8080,
        upload_dir: Path | None = None,
        media_dirs: list[Path] | None = None,
    ) -> None:
        super().__init__()
        self.host = host
        self.port = port
        self._upload_dir = Path(upload_dir) if upload_dir else Path("uploads")
        self._upload_dir.mkdir(parents=True, exist_ok=True)
        self._media_dirs = [self._upload_dir] + [
            Path(p) for p in (media_dirs or []) if Path(p).exists()
        ]
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task | None = None
        self._subscribers: dict[str, set[asyncio.Queue]] = {}
        # 每个客户端当前打开的会话 id，用于主动推送优先落点
        self._active: dict[str, str] = {}
        self._chats_path = self._upload_dir.parent / "web_chats.json"
        self._chats: dict[str, list[dict[str, Any]]] = {}
        self._load_chats()
        self._app = self._build_app()

    # ── 生命周期 ──────────────────────────────────────────────

    async def start(self) -> None:
        config = uvicorn.Config(
            self._app,
            host=self.host,
            port=self.port,
            log_level="warning",
            access_log=False,
            log_config=None,
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve(), name="web_channel")
        for _ in range(50):
            if self._server.started:
                break
            await asyncio.sleep(0.1)
        else:
            raise RuntimeError(f"Web 渠道启动超时（端口 {self.port} 可能被占用）")
        self.port = self._bound_port()
        logger.info("[web] 浏览器界面: http://%s:%d", self.host, self.port)

    def _bound_port(self) -> int:
        """读取 uvicorn 实际绑定的端口（port=0 时为系统分配的端口）"""
        try:
            return int(self._server.servers[0].sockets[0].getsockname()[1])
        except (AttributeError, IndexError, TypeError, OSError):
            return self.port

    async def stop(self) -> None:
        if self._server:
            self._server.should_exit = True
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()

    async def send_message(self, chat_id: str, text: str) -> None:
        """主动推送：chat_id 为 client_id，传 "*" 表示广播给所有订阅者。

        消息优先写入该客户端「当前打开」的会话；没有上报时回退到最近活跃
        会话（updated_at 最大）。落点 conversation_id 一起推给前端，避免
        显示在别的会话里。
        """
        if chat_id == "*":
            for client_id in list(self._subscribers):
                conv = self._record_push(client_id, text)
                payload = {
                    "text": text,
                    "conversation_id": conv["id"],
                    "push": True,
                }
                for queue in list(self._subscribers.get(client_id, ())):
                    queue.put_nowait(payload)
            return
        conv = self._record_push(chat_id, text)
        payload = {"text": text, "conversation_id": conv["id"], "push": True}
        for queue in list(self._subscribers.get(chat_id, ())):
            queue.put_nowait(payload)

    def _push_conversation(self, client_id: str) -> dict[str, Any]:
        """推送落点：优先当前打开的会话，其次最近活跃会话。"""
        active_id = self._active.get(client_id)
        if active_id:
            for conv in self._chats.get(client_id, []):
                if conv.get("id") == active_id:
                    return conv
        return self._get_conversation(client_id)

    def _record_push(self, client_id: str, text: str) -> dict[str, Any]:
        target = self._push_conversation(client_id)
        return self._record(
            client_id, "assistant", text, conversation_id=target["id"], push=True
        )

    # ── 内部工具 ──────────────────────────────────────────────

    # ── 会话历史（持久化到 workspace/web_chats.json） ────────────

    def _load_chats(self) -> None:
        try:
            if self._chats_path.exists():
                data = json.loads(self._chats_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._chats = data
        except Exception:
            logger.warning("[web] 聊天历史加载失败，已忽略: %s", self._chats_path)
            self._chats = {}

    def _save_chats(self) -> None:
        try:
            self._chats_path.write_text(
                json.dumps(self._chats, ensure_ascii=False), encoding="utf-8"
            )
        except Exception:
            logger.exception("[web] 聊天历史保存失败")

    def _new_conversation(self, client_id: str, title: str = "新对话") -> dict[str, Any]:
        conv = {
            "id": f"c{int(time.time() * 1000)}",
            "title": title,
            "created_at": time.time(),
            "updated_at": time.time(),
            "messages": [],
        }
        chats = self._chats.setdefault(client_id, [])
        chats.insert(0, conv)
        del chats[30:]
        self._save_chats()
        return conv

    def _get_conversation(self, client_id: str, conversation_id: str = "") -> dict[str, Any]:
        chats = self._chats.setdefault(client_id, [])
        if conversation_id:
            for conv in chats:
                if conv.get("id") == conversation_id:
                    return conv
        if not chats:
            return self._new_conversation(client_id)
        # 未指定会话时，落到最近活跃（updated_at 最大）的会话
        return max(chats, key=lambda c: c.get("updated_at", 0))

    def _record(
        self,
        client_id: str,
        role: str,
        text: str,
        conversation_id: str = "",
        media: list[str] | None = None,
        push: bool = False,
        thinking: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        conv = self._get_conversation(client_id, conversation_id)
        if not text and not media and not thinking and not tool_calls:
            return conv
        msg: dict[str, Any] = {"role": role, "text": text, "ts": time.time()}
        if push:
            msg["push"] = True
        # 思考过程随消息一起落盘，刷新页面后仍能看到
        if thinking:
            msg["thinking"] = thinking
        if media:
            msg["media"] = [str(m) for m in media]
        # 工具调用只存精简字段，避免 chats.json 被完整结果撑大
        if tool_calls:
            msg["tool_calls"] = [self._compact_tool_call(tc) for tc in tool_calls]
        conv["messages"].append(msg)
        del conv["messages"][:-_MAX_HISTORY]
        conv["updated_at"] = time.time()
        if role == "user" and conv.get("title") in ("", "新对话"):
            first_line = text.strip().splitlines()[0] if text.strip() else "图片消息"
            conv["title"] = first_line[:24]
        self._save_chats()
        return conv

    @staticmethod
    def _compact_tool_call(tool_call: dict[str, Any]) -> dict[str, Any]:
        """工具调用落盘用的精简结构：预览最多 200 字。"""
        preview = tool_call.get("result_preview") or tool_call.get("result") or ""
        return {
            "name": str(tool_call.get("name", "tool")),
            "args": str(tool_call.get("args", ""))[:200],
            "status": str(tool_call.get("status", "done")),
            "result_preview": str(preview)[:200],
        }

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="TomatoCat Web", docs_url=None, redoc_url=None)
        app.mount("/uploads", StaticFiles(directory=str(self._upload_dir)), name="uploads")
        # 小游戏的独立静态页（前端单页，通过 iframe 打开）
        for _game in ("pudding", "fish", "plant", "omurice"):
            _game_dir = Path(__file__).parent / _game
            if _game_dir.is_dir():
                app.mount(
                    f"/{_game}",
                    StaticFiles(directory=str(_game_dir), html=True),
                    name=_game,
                )

        @app.get("/", response_class=HTMLResponse)
        async def index() -> HTMLResponse:
            return HTMLResponse(_PAGE)

        @app.get("/manifest.webmanifest")
        async def manifest() -> Response:
            return Response(_MANIFEST, media_type="application/manifest+json")

        @app.get("/icon.svg")
        async def icon() -> Response:
            return Response(_ICON_SVG, media_type="image/svg+xml")

        @app.get("/sw.js")
        async def service_worker() -> Response:
            # Service Worker 必须从根路径提供，作用域才能覆盖整个站点
            return Response(
                _SW_JS,
                media_type="application/javascript",
                headers={"Service-Worker-Allowed": "/"},
            )

        @app.get("/api/media")
        async def media(path: str) -> Response:
            """把本地图片（meme/表情包等）安全地暴露给浏览器。"""
            target = Path(path).expanduser()
            try:
                resolved = target.resolve()
            except OSError:
                return JSONResponse({"error": "invalid path"}, status_code=400)
            for root in self._media_dirs:
                try:
                    resolved.relative_to(root.resolve())
                except ValueError:
                    continue
                if resolved.is_file():
                    return FileResponse(resolved)
                return JSONResponse({"error": "not found"}, status_code=404)
            return JSONResponse({"error": "path not allowed"}, status_code=403)

        @app.get("/favicon.ico")
        async def favicon() -> Response:
            # 复用桌面端现成的 icon.ico
            if _FAVICON.is_file():
                return FileResponse(_FAVICON, media_type="image/x-icon")
            return Response(_ICON_SVG, media_type="image/svg+xml")

        @app.get("/api/conversations")
        async def list_conversations(client_id: str = "default") -> JSONResponse:
            chats = self._chats.get(client_id, [])
            return JSONResponse(
                {
                    "conversations": [
                        {
                            "id": c.get("id", ""),
                            "title": c.get("title") or "新对话",
                            "updated_at": c.get("updated_at", 0),
                            "count": len(c.get("messages", [])),
                        }
                        for c in chats
                    ]
                }
            )

        @app.post("/api/conversations")
        async def create_conversation(payload: dict | None = None) -> JSONResponse:
            client_id = str((payload or {}).get("client_id") or "default")
            conv = self._new_conversation(client_id)
            return JSONResponse({"conversation": {"id": conv["id"], "title": conv["title"]}})

        @app.patch("/api/conversations/{conversation_id}")
        async def rename_conversation(
            conversation_id: str, payload: dict | None = None
        ) -> JSONResponse:
            client_id = str((payload or {}).get("client_id") or "default")
            title = str((payload or {}).get("title") or "").strip()[:60]
            if not title:
                return JSONResponse({"error": "title is required"}, status_code=400)
            for conv in self._chats.get(client_id, []):
                if conv.get("id") == conversation_id:
                    conv["title"] = title
                    self._save_chats()
                    return JSONResponse({"ok": True, "title": title})
            return JSONResponse({"error": "conversation not found"}, status_code=404)

        @app.delete("/api/conversations/{conversation_id}")
        async def delete_conversation(
            conversation_id: str, client_id: str = "default"
        ) -> JSONResponse:
            chats = self._chats.get(client_id, [])
            kept = [c for c in chats if c.get("id") != conversation_id]
            changed = len(kept) != len(chats)
            if changed:
                self._chats[client_id] = kept
                self._save_chats()
            if self._active.get(client_id) == conversation_id:
                self._active.pop(client_id, None)
            return JSONResponse({"ok": changed})

        @app.post("/api/active")
        async def set_active(payload: dict | None = None) -> JSONResponse:
            """前端上报当前打开的会话，主动推送会优先落到这里。"""
            client_id = str((payload or {}).get("client_id") or "default")
            conversation_id = str((payload or {}).get("conversation_id") or "")
            exists = any(
                c.get("id") == conversation_id for c in self._chats.get(client_id, [])
            )
            if exists:
                self._active[client_id] = conversation_id
                return JSONResponse({"ok": True})
            self._active.pop(client_id, None)
            return JSONResponse({"ok": False})

        @app.get("/api/history")
        async def history(
            client_id: str = "default", conversation_id: str = ""
        ) -> JSONResponse:
            conv = self._get_conversation(client_id, conversation_id)
            return JSONResponse(
                {"conversation_id": conv["id"], "messages": conv.get("messages", [])}
            )

        @app.post("/api/upload")
        async def upload(file: UploadFile = File(...)) -> JSONResponse:
            suffix = Path(file.filename or "").suffix.lower()
            if suffix not in _ALLOWED_IMAGE_EXT:
                return JSONResponse(
                    {"error": f"仅支持图片：{', '.join(sorted(_ALLOWED_IMAGE_EXT))}"},
                    status_code=400,
                )
            data = await file.read()
            if len(data) > _MAX_UPLOAD_BYTES:
                return JSONResponse(
                    {"error": f"图片不能超过 {_MAX_UPLOAD_BYTES // 1024 // 1024}MB"},
                    status_code=413,
                )
            name = f"web_{int(time.time() * 1000)}{suffix}"
            save_path = self._upload_dir / name
            save_path.write_bytes(data)
            logger.info("[web] 收到图片 path=%s size=%d", save_path, len(data))
            return JSONResponse(
                {
                    "path": str(save_path),
                    "url": f"/uploads/{name}",
                    "name": file.filename or name,
                }
            )

        @app.post("/api/parse-file")
        async def parse_file(payload: dict | None = None) -> JSONResponse:
            """桌面端把文件拖到猫猫身上后，解析本地 PDF / Word 正文。"""
            raw_path = str((payload or {}).get("path") or "")
            result = parse_document(raw_path)
            return JSONResponse(
                result, status_code=200 if result.get("ok") else 400
            )

        # ── 桌面小工具：番茄钟 / 备忘录 / 日历 ────────────────────
        # 数据落在 workspace 下并沿用原桌面版的 JSON 格式，Agent 也能读到
        ws_root = self._upload_dir.parent
        timer_file = ws_root / "tomato_timer_state.json"
        memo_file = ws_root / "memos.json"
        # 浏览器轻量版与桌面端共用同一份加密手账数据
        journal_store = JournalStore(ws_root / "journal")
        journal_activity = {"at": 0.0}
        reminder_service = LocalReminders(ws_root)

        def _journal_touch() -> None:
            journal_activity["at"] = time.time()

        def _journal_expire() -> None:
            """闲置超过配置时长时自动上锁，丢弃内存里的密钥。"""
            if not journal_store.unlocked or not journal_activity["at"]:
                return
            idle = time.time() - journal_activity["at"]
            if idle > journal_store.autolock_minutes * 60:
                journal_store.lock()
                journal_activity["at"] = 0.0

        def _journal_locked() -> bool:
            _journal_expire()
            return not journal_store.unlocked

        def _read_json(path: Path, default: Any) -> Any:
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return default

        def _write_json(path: Path, data: Any) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            try:
                tmp.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                tmp.replace(path)
            except Exception:
                logger.exception("[web] 写入失败: %s", path)

        @app.get("/api/timer")
        async def get_timer() -> JSONResponse:
            data = _read_json(timer_file, {})
            data = data if isinstance(data, dict) else {}
            return JSONResponse(
                {
                    "tasks": data.get("tasks", []),
                    "today_minutes": int(data.get("today_minutes", 0) or 0),
                    "date": data.get("date", ""),
                }
            )

        @app.post("/api/timer")
        async def save_timer(payload: dict | None = None) -> JSONResponse:
            body = payload or {}
            raw_tasks = body.get("tasks")
            tasks = [
                {
                    "text": str(t.get("text", ""))[:200],
                    "done": bool(t.get("done")),
                    "pomodoros": int(t.get("pomodoros", 0) or 0),
                }
                for t in (raw_tasks if isinstance(raw_tasks, list) else [])
                if isinstance(t, dict) and str(t.get("text", "")).strip()
            ]
            state = {
                "tasks": tasks,
                "today_minutes": max(0, int(body.get("today_minutes", 0) or 0)),
                "date": str(body.get("date") or time.strftime("%Y-%m-%d")),
            }
            _write_json(timer_file, state)
            return JSONResponse({"ok": True, **state})

        @app.get("/api/memos")
        async def list_memos() -> JSONResponse:
            items = _read_json(memo_file, [])
            return JSONResponse({"memos": items if isinstance(items, list) else []})

        @app.post("/api/memos")
        async def add_memo(payload: dict | None = None) -> JSONResponse:
            text = str((payload or {}).get("text") or "").strip()[:500]
            if not text:
                return JSONResponse({"error": "text is required"}, status_code=400)
            items = _read_json(memo_file, [])
            items = items if isinstance(items, list) else []
            memo = {
                "id": uuid.uuid4().hex[:8],
                "text": text,
                "done": False,
                "pinned": False,
                "created_at": time.time(),
            }
            items.append(memo)
            _write_json(memo_file, items)
            return JSONResponse({"memo": memo})

        @app.patch("/api/memos/{memo_id}")
        async def update_memo(memo_id: str, payload: dict | None = None) -> JSONResponse:
            body = payload or {}
            items = _read_json(memo_file, [])
            items = items if isinstance(items, list) else []
            for memo in items:
                if memo.get("id") != memo_id:
                    continue
                if "text" in body:
                    memo["text"] = str(body.get("text") or "").strip()[:500]
                if "done" in body:
                    memo["done"] = bool(body.get("done"))
                if "pinned" in body:
                    memo["pinned"] = bool(body.get("pinned"))
                _write_json(memo_file, items)
                return JSONResponse({"memo": memo})
            return JSONResponse({"error": "memo not found"}, status_code=404)

        @app.delete("/api/memos/{memo_id}")
        async def delete_memo(memo_id: str) -> JSONResponse:
            items = _read_json(memo_file, [])
            items = items if isinstance(items, list) else []
            kept = [m for m in items if m.get("id") != memo_id]
            changed = len(kept) != len(items)
            if changed:
                _write_json(memo_file, kept)
            return JSONResponse({"ok": changed})

        # ── 电子手账（与桌面端共用 workspace/journal 加密数据）─────
        _LOCKED = {"error": "locked", "locked": True}

        @app.get("/api/journal/status")
        async def journal_status() -> JSONResponse:
            journal_store.reload_config()
            _journal_expire()
            if journal_store.unlocked:
                _journal_touch()
            return JSONResponse(
                {
                    "initialized": journal_store.initialized,
                    "unlocked": journal_store.unlocked,
                    "autolock_minutes": journal_store.autolock_minutes,
                }
            )

        @app.post("/api/journal/initialize")
        async def journal_initialize(payload: dict | None = None) -> JSONResponse:
            password = str((payload or {}).get("password") or "")
            journal_store.reload_config()
            try:
                journal_store.initialize(password)
            except JournalError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            _journal_touch()
            return JSONResponse({"ok": True, "unlocked": True})

        @app.post("/api/journal/unlock")
        async def journal_unlock(payload: dict | None = None) -> JSONResponse:
            password = str((payload or {}).get("password") or "")
            journal_store.reload_config()
            try:
                journal_store.unlock(password)
            except JournalError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            _journal_touch()
            return JSONResponse({"ok": True, "unlocked": True})

        @app.post("/api/journal/lock")
        async def journal_lock() -> JSONResponse:
            journal_store.lock()
            journal_activity["at"] = 0.0
            return JSONResponse({"ok": True, "locked": True})

        @app.get("/api/journal")
        async def journal_index(month: str = "") -> JSONResponse:
            if _journal_locked():
                return JSONResponse(_LOCKED, status_code=401)
            entries = journal_store.list_entries()
            if month:
                entries = [item for item in entries if item["date"].startswith(month)]
            _journal_touch()
            return JSONResponse(
                {
                    "entries": entries,
                    "dates": sorted({item["date"] for item in entries}),
                }
            )

        @app.get("/api/journal/entry/{entry_id}")
        async def journal_entry(entry_id: str) -> JSONResponse:
            if _journal_locked():
                return JSONResponse(_LOCKED, status_code=401)
            try:
                entry = journal_store.get_entry(entry_id)
            except JournalError as exc:
                return JSONResponse({"error": str(exc)}, status_code=404)
            _journal_touch()
            return JSONResponse({"entry": entry})

        @app.post("/api/journal")
        async def journal_create(payload: dict | None = None) -> JSONResponse:
            if _journal_locked():
                return JSONResponse(_LOCKED, status_code=401)
            body = payload or {}
            try:
                entry = journal_store.create_entry(
                    date_text=body.get("date"),
                    title=str(body.get("title") or ""),
                    mood=str(body.get("mood") or ""),
                    weather=str(body.get("weather") or ""),
                    tags=body.get("tags"),
                    html_text=str(body.get("html") or ""),
                    allow_cat=bool(body.get("allow_cat")),
                )
            except JournalError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            _journal_touch()
            return JSONResponse({"entry": entry}, status_code=201)

        @app.put("/api/journal/entry/{entry_id}")
        async def journal_update(
            entry_id: str, payload: dict | None = None
        ) -> JSONResponse:
            if _journal_locked():
                return JSONResponse(_LOCKED, status_code=401)
            body = payload or {}
            fields: dict[str, Any] = {}
            if "date" in body:
                fields["date_text"] = body.get("date")
            for key in ("title", "mood", "weather"):
                if key in body:
                    fields[key] = str(body.get(key) or "")
            if "tags" in body:
                fields["tags"] = body.get("tags")
            # 只有前端确实改了正文才写 html，避免轻量版覆盖桌面端的富文本
            if "html" in body:
                fields["html_text"] = str(body.get("html") or "")
            if "allow_cat" in body:
                fields["allow_cat"] = bool(body.get("allow_cat"))
            try:
                entry = journal_store.update_entry(entry_id, **fields)
            except JournalError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            _journal_touch()
            return JSONResponse({"entry": entry})

        @app.delete("/api/journal/entry/{entry_id}")
        async def journal_delete(entry_id: str) -> JSONResponse:
            if _journal_locked():
                return JSONResponse(_LOCKED, status_code=401)
            _journal_touch()
            return JSONResponse({"ok": journal_store.delete_entry(entry_id)})

        # ── 本地提醒：待办拖欠 / 生日 / 节日 ─────────────────────
        @app.get("/api/reminders")
        async def get_reminders() -> JSONResponse:
            return JSONResponse(reminder_service.snapshot())

        @app.post("/api/reminders/settings")
        async def save_reminder_settings(payload: dict | None = None) -> JSONResponse:
            return JSONResponse(reminder_service.update_settings(payload or {}))

        @app.post("/api/reminders/birthdays")
        async def add_birthday(payload: dict | None = None) -> JSONResponse:
            entry = reminder_service.add_birthday(payload or {})
            if not entry:
                return JSONResponse({"error": "invalid birthday"}, status_code=400)
            return JSONResponse({"birthday": entry, **reminder_service.snapshot()})

        @app.delete("/api/reminders/birthdays/{birthday_id}")
        async def delete_birthday(birthday_id: str) -> JSONResponse:
            ok = reminder_service.delete_birthday(birthday_id)
            return JSONResponse({"ok": ok, **reminder_service.snapshot()})

        # ── 记账：和桌面版、聊天工具共用 workspace/accounting ─────
        account_store = AccountingStore(ws_root / "accounting")

        def _accounting_payload(year: int | None, month: int | None) -> dict[str, Any]:
            summary = account_store.summary(year, month)
            records = account_store.list_records(summary["year"], summary["month"])
            return {
                "summary": summary,
                # 新的排在前面，前端直接渲染
                "records": list(reversed(records)),
                "categories": account_store.categories(),
            }

        @app.get("/api/accounting")
        async def get_accounting(year: int | None = None, month: int | None = None) -> JSONResponse:
            return JSONResponse(_accounting_payload(year, month))

        @app.post("/api/accounting")
        async def add_accounting(payload: dict | None = None) -> JSONResponse:
            body = payload or {}
            try:
                record = account_store.add_record(
                    body.get("amount"),
                    str(body.get("category") or ""),
                    str(body.get("note") or ""),
                    str(body.get("type") or EXPENSE),
                    body.get("when") or None,
                )
            except AccountingError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            year, month = int(record["date"][:4]), int(record["date"][5:7])
            return JSONResponse({"record": record, **_accounting_payload(year, month)})

        @app.delete("/api/accounting/{record_id}")
        async def delete_accounting(
            record_id: str,
            year: int | None = None,
            month: int | None = None,
        ) -> JSONResponse:
            if not account_store.delete_record(record_id, year, month):
                return JSONResponse({"error": "record not found"}, status_code=404)
            return JSONResponse(_accounting_payload(year, month))

        @app.post("/api/accounting/budget")
        async def save_accounting_budget(payload: dict | None = None) -> JSONResponse:
            body = payload or {}
            try:
                account_store.set_budget(body.get("amount"), body.get("year"), body.get("month"))
            except AccountingError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            return JSONResponse(_accounting_payload(body.get("year"), body.get("month")))

        # ── 每日签到与扭蛋 ─────────────────────────────────────
        checkin_file = ws_root / "checkin.json"
        stickers = [
            ("🐟", "摸鱼猫"), ("🐠", "热带鱼"), ("🐚", "贝壳"), ("🦐", "小虾"),
            ("🍅", "番茄"), ("🧶", "毛线球"), ("🐾", "小脚印"), ("🌙", "月亮猫"),
            ("☂️", "雨天猫"), ("🍩", "甜甜圈"), ("🎣", "钓鱼猫"), ("🧋", "奶茶"),
            ("🪴", "小盆栽"), ("🛏️", "赖床猫"), ("🧀", "奶酪"), ("🏆", "金猫奖杯"),
        ]

        def _checkin_state() -> dict[str, Any]:
            raw = _read_json(checkin_file, {})
            raw = raw if isinstance(raw, dict) else {}
            days = sorted({d for d in (raw.get("days") or []) if isinstance(d, str)})
            collection = [c for c in (raw.get("collection") or []) if isinstance(c, str)]
            return {
                "days": days,
                "tickets": max(0, int(raw.get("tickets") or 0)),
                "collection": collection,
            }

        def _streak(days: set[str]) -> int:
            cursor = date.today()
            if cursor.isoformat() not in days:
                cursor = cursor - timedelta(days=1)
            count = 0
            while cursor.isoformat() in days:
                count += 1
                cursor = cursor - timedelta(days=1)
            return count

        def _checkin_payload(state: dict[str, Any]) -> dict[str, Any]:
            return {
                "signed": date.today().isoformat() in set(state["days"]),
                "streak": _streak(set(state["days"])),
                "tickets": state["tickets"],
                "collection": state["collection"],
                "stickers": [{"emoji": emoji, "name": name} for emoji, name in stickers],
            }

        @app.get("/api/checkin")
        async def get_checkin() -> JSONResponse:
            return JSONResponse(_checkin_payload(_checkin_state()))

        @app.post("/api/checkin")
        async def do_checkin() -> JSONResponse:
            state = _checkin_state()
            today = date.today().isoformat()
            if today in state["days"]:
                return JSONResponse({**_checkin_payload(state), "already": True})
            state["days"].append(today)
            # 连续第 7/14/21… 天额外再送一张扭蛋券
            bonus = 1 if _streak(set(state["days"])) % 7 == 0 else 0
            state["tickets"] += 1 + bonus
            _write_json(checkin_file, state)
            return JSONResponse(
                {**_checkin_payload(state), "already": False, "reward": 1 + bonus}
            )

        @app.post("/api/checkin/gacha")
        async def do_gacha() -> JSONResponse:
            state = _checkin_state()
            if state["tickets"] <= 0:
                return JSONResponse(
                    {"error": "还没有扭蛋券，先签到喵~", **_checkin_payload(state)},
                    status_code=400,
                )
            owned = set(state["collection"])
            pool = [emoji for emoji, _ in stickers if emoji not in owned]
            # 没抽过的优先；全集齐了就随机重复一只当纪念
            picked = random.choice(pool or [emoji for emoji, _ in stickers])
            repeated = picked in owned
            if not repeated:
                state["collection"].append(picked)
            state["tickets"] -= 1
            _write_json(checkin_file, state)
            name = next((n for emoji, n in stickers if emoji == picked), "")
            return JSONResponse(
                {
                    **_checkin_payload(state),
                    "sticker": {"emoji": picked, "name": name},
                    "repeated": repeated,
                }
            )

        # ── 小游戏：和猫猫下五子棋 ─────────────────────────────
        # 无状态接口：前端把整盘棋传上来，AI 想一步再返回
        @app.post("/api/games/gomoku/move")
        def gomoku_move(payload: dict | None = None) -> JSONResponse:
            body = payload or {}
            raw = body.get("board")
            board = Board()
            if not isinstance(raw, list) or len(raw) != board.size:
                return JSONResponse({"error": "invalid board"}, status_code=400)
            for y, row in enumerate(raw):
                if not isinstance(row, list) or len(row) != board.size:
                    return JSONResponse({"error": "invalid board"}, status_code=400)
                for x, value in enumerate(row):
                    if value not in (EMPTY, HUMAN, CAT):
                        return JSONResponse({"error": "invalid board"}, status_code=400)
                    if value:
                        board.place(x, y, int(value))

            outcome = board.outcome()
            if outcome:
                return JSONResponse({"move": None, "outcome": outcome})

            move = GomokuAI(
                board, difficulty=str(body.get("difficulty") or "normal")
            ).choose()
            if move:
                board.place(move[0], move[1], CAT)
            outcome = board.outcome()
            return JSONResponse(
                {"move": list(move) if move else None, "outcome": outcome}
            )

        # ── 俄罗斯方块：只记录最高分，猫猫不下场 ──────────────────
        tetris_file = ws_root / "tetris_scores.json"

        def _read_tetris() -> dict[str, int]:
            try:
                raw = json.loads(tetris_file.read_text("utf-8"))
            except (OSError, ValueError):
                raw = {}
            return {
                "best": int(raw.get("best") or 0),
                "plays": int(raw.get("plays") or 0),
                "last": int(raw.get("last") or 0),
            }

        @app.get("/api/games/tetris/score")
        def tetris_get_score() -> JSONResponse:
            return JSONResponse({"ok": True, **_read_tetris()})

        @app.post("/api/games/tetris/score")
        def tetris_submit_score(payload: dict | None = None) -> JSONResponse:
            body = payload or {}
            try:
                score = max(0, int(body.get("score") or 0))
                lines = max(0, int(body.get("lines") or 0))
            except (TypeError, ValueError):
                return JSONResponse({"error": "invalid score"}, status_code=400)

            data = _read_tetris()
            record = score > data["best"]
            data["best"] = max(data["best"], score)
            data["plays"] += 1
            data["last"] = score
            data["last_lines"] = lines
            try:
                tetris_file.write_text(
                    json.dumps(data, ensure_ascii=False), encoding="utf-8"
                )
            except OSError:
                logger.warning("tetris score save failed")
            return JSONResponse({"ok": True, "record": record, **data})

        @app.post("/api/chat")
        async def chat(payload: dict) -> StreamingResponse:
            client_id = str(payload.get("client_id") or "default")
            conv = self._get_conversation(
                client_id, str(payload.get("conversation_id") or "")
            )
            raw_paths = payload.get("media_paths") or []
            media_paths = [str(p) for p in raw_paths if isinstance(p, str) and p]
            text = str(payload.get("text") or "").strip()
            if not text and not media_paths:
                return JSONResponse({"error": "text is required"}, status_code=400)  # type: ignore[return-value]
            if not text:
                text = "请分析这张图片"
            return StreamingResponse(
                self._chat_stream(client_id, str(conv["id"]), text, media_paths),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        @app.get("/api/events")
        async def events(client_id: str = "default") -> StreamingResponse:
            return StreamingResponse(
                self._push_stream(client_id),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        return app

    async def _chat_stream(
        self,
        client_id: str,
        conversation_id: str,
        text: str,
        media_paths: list[str] | None = None,
    ) -> AsyncIterator[str]:
        session_key = f"web:{client_id}:{conversation_id}"
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._record(client_id, "user", text, conversation_id, media_paths)

        async def on_delta(
            channel: str, sess_key: str, delta_type: str, data: dict[str, Any]
        ) -> None:
            await queue.put({"event": delta_type, "data": data})

        async def run() -> None:
            try:
                result = await self._handle_message(
                    session_key,
                    text,
                    "web",
                    on_delta=on_delta,
                    media_paths=list(media_paths or []),
                )
            except Exception as exc:  # 单次对话失败不影响服务
                logger.exception("[web] 处理消息失败")
                result = {"text": f"出错了：{exc}", "media_paths": []}
            await queue.put({"event": "_done", "data": result})

        task = asyncio.create_task(run(), name=f"web_chat_{client_id}")
        yield _sse("open", {"session_key": session_key, "conversation_id": conversation_id})
        try:
            while True:
                item = await queue.get()
                if item["event"] == "_done":
                    final = item["data"] or {}
                    answer = str(final.get("text", ""))
                    thinking = str(final.get("thinking", "") or "")
                    media_paths = [str(p) for p in final.get("media_paths", [])]
                    self._record(
                        client_id,
                        "assistant",
                        answer,
                        conversation_id,
                        media=media_paths,
                        thinking=thinking,
                        tool_calls=final.get("tool_calls", []),
                    )
                    yield _sse(
                        "done",
                        {
                            "text": answer,
                            "thinking": thinking,
                            "media_paths": media_paths,
                            "tool_calls": final.get("tool_calls", []),
                        },
                    )
                    break
                yield _sse(item["event"], item["data"])
        finally:
            if not task.done():
                task.cancel()

    async def _push_stream(self, client_id: str) -> AsyncIterator[str]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._subscribers.setdefault(client_id, set()).add(queue)
        try:
            yield _sse("open", {"client_id": client_id})
            while True:
                item = await queue.get()
                yield _sse("push", item)
        finally:
            self._subscribers.get(client_id, set()).discard(queue)


_MANIFEST = json.dumps(
    {
        "name": "番茄猫",
        "short_name": "番茄猫",
        "description": "会记事的 AI 宠物",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#f7f7f5",
        "theme_color": "#e2543a",
        "icons": [
            {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
            {"src": "/favicon.ico", "sizes": "64x64", "type": "image/x-icon", "purpose": "any"},
        ],
    },
    ensure_ascii=False,
)

_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192">
<rect width="192" height="192" rx="44" fill="#e2543a"/>
<circle cx="96" cy="104" r="52" fill="#fff5ef"/>
<circle cx="70" cy="112" r="7" fill="#e2543a"/>
<circle cx="122" cy="112" r="7" fill="#e2543a"/>
<path d="M78 78c0-14 8-24 18-24s18 10 18 24" fill="#e2543a"/>
<path d="M84 128c6 8 18 8 24 0" stroke="#e2543a" stroke-width="6" fill="none" stroke-linecap="round"/>
<path d="M60 106l-16-6M132 106l16-6" stroke="#e2543a" stroke-width="4" stroke-linecap="round"/>
</svg>"""

_SW_JS = """
const CACHE = "tomato-shell-v14";
self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(["/icon.svg", "/favicon.ico"])));
  self.skipWaiting();
});
self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  e.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
      for (const client of list) {
        if (client.url.startsWith(self.registration.scope)) return client.focus();
      }
      return self.clients.openWindow("/");
    })
  );
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  // 接口与流式响应一律走网络，避免缓存脏数据
  if (url.pathname.startsWith("/api/") || url.pathname === "/sw.js") return;
  if (e.request.method !== "GET") return;

  // 页面导航用「网络优先」：保证后端更新后立刻生效，断网时才回退缓存
  if (e.request.mode === "navigate") {
    e.respondWith(fetch(e.request).catch(() => caches.match("/")));
    return;
  }
  e.respondWith(
    caches.match(e.request).then((hit) =>
      hit || fetch(e.request).then((resp) => {
        if (resp.ok && url.origin === location.origin) {
          const copy = resp.clone();
          caches.open(CACHE).then((c) => c.put(e.request, copy));
        }
        return resp;
      }).catch(() => hit)
    )
  );
});
"""


_PAGE = (Path(__file__).parent / "page.html").read_text(encoding="utf-8")
