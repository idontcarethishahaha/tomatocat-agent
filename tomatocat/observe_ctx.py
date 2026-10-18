"""轮次级上下文：让跨 asyncio 队列的观察者拿到 turn_id。

ContextVar 在事件构造时读取（同 task 内），随事件对象传递，
规避 EventBus 观察任务跨 task 拿不到上下文的问题。
"""
from __future__ import annotations

from contextvars import ContextVar

current_turn_id: ContextVar[str | None] = ContextVar("current_turn_id", default=None)
