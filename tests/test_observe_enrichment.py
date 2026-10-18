"""可观测升级的单测：usage 提取、事件加厚、DB 迁移、脱敏。"""
from types import SimpleNamespace

from tomatocat.agent.llm import _extract_usage


def test_extract_usage_full():
    usage = SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=20,
        prompt_tokens_details=SimpleNamespace(cached_tokens=64),
    )
    assert _extract_usage(usage) == (100, 20, 64)


def test_extract_usage_without_details():
    usage = SimpleNamespace(prompt_tokens=50, completion_tokens=10)
    assert _extract_usage(usage) == (50, 10, 0)


def test_extract_usage_none():
    assert _extract_usage(None) == (0, 0, 0)
