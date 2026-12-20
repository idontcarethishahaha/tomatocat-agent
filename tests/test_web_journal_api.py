"""浏览器渠道的电子手账 API：加密解锁与增删改查。"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from tomatocat.channels.web import WebChannel  # noqa: E402
from tomatocat.journal import JournalStore  # noqa: E402


def _client(tmp_path: Path) -> TestClient:
    channel = WebChannel(port=0, upload_dir=tmp_path / "uploads")
    return TestClient(channel._app)


def test_journal_requires_unlock(tmp_path: Path) -> None:
    client = _client(tmp_path)

    status = client.get("/api/journal/status").json()
    assert status["initialized"] is False
    assert status["unlocked"] is False
    assert client.get("/api/journal").status_code == 401

    assert client.post("/api/journal/initialize", json={"password": "1"}).status_code == 400
    assert client.post("/api/journal/initialize", json={"password": "1234"}).status_code == 200
    assert client.get("/api/journal/status").json()["unlocked"] is True


def test_status_reloads_config_changed_elsewhere(tmp_path: Path) -> None:
    """浏览器渠道启动后，桌面端才首次设置密码，状态接口要能感知到。"""
    client = _client(tmp_path)
    assert client.get("/api/journal/status").json()["initialized"] is False

    JournalStore(tmp_path / "journal").initialize("1234")

    status = client.get("/api/journal/status").json()
    assert status["initialized"] is True
    assert status["unlocked"] is False
    assert client.post("/api/journal/unlock", json={"password": "1234"}).status_code == 200


def test_journal_crud_and_autolock(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.post("/api/journal/initialize", json={"password": "1234"})

    created = client.post(
        "/api/journal",
        json={
            "date": "2026-12-02",
            "title": "测试",
            "mood": "开心",
            "tags": "aa, bb",
            "html": "<p>你好</p>",
        },
    )
    assert created.status_code == 201
    entry_id = created.json()["entry"]["id"]

    listing = client.get("/api/journal?month=2026-12").json()
    assert listing["dates"] == ["2026-12-02"]
    assert listing["entries"][0]["title"] == "测试"

    detail = client.get(f"/api/journal/entry/{entry_id}").json()["entry"]
    assert detail["html"] == "<p>你好</p>"
    assert detail["tags"] == ["aa", "bb"]

    # 只改标题、不传 html：正文必须保持原样
    updated = client.put(f"/api/journal/entry/{entry_id}", json={"title": "改个名"})
    assert updated.status_code == 200
    assert updated.json()["entry"]["title"] == "改个名"
    assert client.get(f"/api/journal/entry/{entry_id}").json()["entry"]["html"] == "<p>你好</p>"

    assert client.post("/api/journal/lock").json()["locked"] is True
    assert client.get("/api/journal").status_code == 401
    assert client.post("/api/journal/unlock", json={"password": "bad"}).status_code == 400

    assert client.post("/api/journal/unlock", json={"password": "1234"}).status_code == 200
    assert client.delete(f"/api/journal/entry/{entry_id}").json()["ok"] is True
    assert client.get("/api/journal?month=2026-12").json()["dates"] == []
