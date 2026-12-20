import json

import pytest

from tomatocat.journal import JournalError, JournalStore


def _store(tmp_path):
    return JournalStore(tmp_path / "journal")


def test_initialize_and_unlock(tmp_path):
    store = _store(tmp_path)
    assert store.initialized is False
    assert store.unlocked is False

    store.initialize("miao123")
    assert store.initialized is True
    assert store.unlocked is True

    config = json.loads((tmp_path / "journal" / "config.json").read_text(encoding="utf-8"))
    assert config["salt"] and config["verifier"]
    assert "miao123" not in json.dumps(config)

    store.lock()
    assert store.unlocked is False
    with pytest.raises(JournalError, match="密码不正确"):
        store.unlock("wrong")
    store.unlock("miao123")
    assert store.unlocked is True


def test_initialize_requires_min_length(tmp_path):
    store = _store(tmp_path)
    with pytest.raises(JournalError, match="至少 4 位"):
        store.initialize("123")


def test_body_is_encrypted_and_index_has_no_body(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    entry = store.create_entry(
        date_text="2026-11-23", title="今天", html_text="<p>秘密内容</p>"
    )

    index_text = (tmp_path / "journal" / "index.json").read_text(encoding="utf-8")
    assert "秘密内容" not in index_text

    enc_path = tmp_path / "journal" / "entries" / "2026" / "11" / f"{entry['id']}.enc"
    assert enc_path.exists()
    assert "秘密内容".encode("utf-8") not in enc_path.read_bytes()

    loaded = store.get_entry(entry["id"])
    assert "秘密内容" in loaded["html"]


def test_tampered_body_is_detected(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    entry = store.create_entry(date_text="2026-11-23", html_text="<p>正文</p>")
    enc_path = tmp_path / "journal" / "entries" / "2026" / "11" / f"{entry['id']}.enc"

    blob = bytearray(enc_path.read_bytes())
    blob[-1] ^= 0xFF
    enc_path.write_bytes(bytes(blob))

    with pytest.raises(JournalError):
        store.get_entry(entry["id"])


def test_crud_and_dates(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")

    first = store.create_entry(date_text="2026-11-23", title="第一天", html_text="<p>a</p>")
    second = store.create_entry(date_text="2026-11-24", title="第二天", html_text="<p>b</p>")

    assert store.entry_count() == 2
    assert store.dates_with_entries() == ["2026-11-23", "2026-11-24"]
    assert [item["id"] for item in store.list_entries("2026-11-23")] == [first["id"]]

    updated = store.update_entry(
        first["id"], title="改过的标题", html_text="<p>改过</p>",
        tags="开心, 生活", mood="😊", weather="晴",
    )
    assert updated["title"] == "改过的标题"
    assert updated["tags"] == ["开心", "生活"]
    assert "改过" in store.get_entry(first["id"])["html"]

    # 改日期会把加密文件搬到新的年月目录
    store.update_entry(first["id"], date_text="2026-12-01")
    assert (tmp_path / "journal" / "entries" / "2026" / "12" / f"{first['id']}.enc").exists()
    assert not (tmp_path / "journal" / "entries" / "2026" / "11" / f"{first['id']}.enc").exists()

    assert store.delete_entry(second["id"]) is True
    assert store.delete_entry(second["id"]) is False
    assert store.entry_count() == 1


def test_sticker_layout_roundtrip(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    stickers = [
        {"src": "builtin:heart", "x": 40, "y": 60, "scale": 1.2, "rotation": 15},
        {"src": "image:abc.png", "x": 120.5, "y": 200, "scale": 0.8, "rotation": -10},
    ]
    entry = store.create_entry(date_text="2026-11-23", stickers=stickers)

    assert entry["has_stickers"] is True
    loaded = store.get_entry(entry["id"])
    assert loaded["stickers"][0] == {
        "src": "builtin:heart", "x": 40.0, "y": 60.0,
        "scale": 1.2, "rotation": 15.0,
    }
    assert loaded["stickers"][1]["src"] == "image:abc.png"


def test_allow_cat_exports_plaintext_summary(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    entry = store.create_entry(
        date_text="2026-11-23", title="给猫看", html_text="<p>今天很开心</p>",
        tags=["心情"],
    )
    shared = tmp_path / "journal" / "shared" / f"{entry['id']}.md"
    assert not shared.exists()

    updated = store.set_allow_cat(entry["id"], True)
    assert updated["allow_cat"] is True
    assert shared.exists()
    text = shared.read_text(encoding="utf-8")
    assert "给猫看" in text and "今天很开心" in text and "#心情" in text

    store.set_allow_cat(entry["id"], False)
    assert not shared.exists()


def test_change_password_reencrypts(tmp_path):
    store = _store(tmp_path)
    store.initialize("old1234")
    entry = store.create_entry(date_text="2026-11-23", html_text="<p>内容</p>")

    store.change_password("old1234", "new5678")
    store.lock()

    with pytest.raises(JournalError, match="密码不正确"):
        store.unlock("old1234")
    store.unlock("new5678")
    assert "内容" in store.get_entry(entry["id"])["html"]


def test_reset_clears_everything(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    store.create_entry(date_text="2026-11-23", html_text="<p>x</p>", allow_cat=True)

    store.reset_all()
    assert store.initialized is False
    assert store.unlocked is False
    assert store.entry_count() == 0
    assert not (tmp_path / "journal" / "index.json").exists()
    assert not (tmp_path / "journal" / "entries").exists()
    assert not (tmp_path / "journal" / "shared").exists()


def test_sticker_import_and_validation(tmp_path):
    store = _store(tmp_path)
    source = tmp_path / "cat.png"
    source.write_bytes(b"\x89PNG fake")

    name = store.import_sticker(source)
    assert store.sticker_path(name).exists()
    assert name in store.imported_stickers()

    gif = tmp_path / "cat.gif"
    gif.write_bytes(b"GIF89a fake")
    gif_name = store.import_sticker(gif)
    assert gif_name in store.imported_stickers()

    note = tmp_path / "note.txt"
    note.write_text("x", encoding="utf-8")
    with pytest.raises(JournalError, match="只支持"):
        store.import_sticker(note)


def test_background_import_and_reset(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    source = tmp_path / "paper.jpg"
    source.write_bytes(b"\xff\xd8 fake")

    name = store.import_background(source)
    assert store.background_path(name).exists()
    assert store.background_path(name).parent == tmp_path / "journal" / "backgrounds"

    note = tmp_path / "note.txt"
    note.write_text("x", encoding="utf-8")
    with pytest.raises(JournalError, match="只支持"):
        store.import_background(note)

    store.reset_all()
    assert not (tmp_path / "journal" / "backgrounds").exists()


def test_locked_store_cannot_read_body(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    entry = store.create_entry(date_text="2026-11-23", html_text="<p>x</p>")

    other = JournalStore(tmp_path / "journal")
    with pytest.raises(JournalError, match="锁定"):
        other.get_entry(entry["id"])
    with pytest.raises(JournalError, match="锁定"):
        other.create_entry(date_text="2026-11-23", html_text="<p>y</p>")
    # 元数据索引在锁定时仍可读，用于界面展示
    assert other.entry_count() == 1


def test_stats_streak_month_words_and_moods(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    for day in ("2026-11-20", "2026-11-21", "2026-11-22"):
        store.create_entry(date_text=day, mood="😊", html_text="<p>今天 开心</p>")

    stats = store.stats("2026-11-22")
    assert stats["total"] == 3
    assert stats["streak"] == 3
    assert stats["longest"] == 3
    assert stats["month_entries"] == 3
    assert stats["month_words"] == 12  # 去空白后「今天开心」×3
    assert stats["mood_counts"] == [("😊", 3)]


def test_stats_streak_when_today_not_written(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    store.create_entry(date_text="2026-11-21")
    store.create_entry(date_text="2026-11-22")

    # 23 号还没写，连续记录仍算到 22 号
    assert store.stats("2026-11-23")["streak"] == 2
    # 隔了一整天就断了
    assert store.stats("2026-11-24")["streak"] == 0


def test_stats_longest_and_locked_word_count(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    for day in ("2026-10-01", "2026-10-02", "2026-10-03", "2026-11-05"):
        store.create_entry(date_text=day, html_text="<p>a</p>")

    stats = store.stats("2026-11-05")
    assert stats["longest"] == 3
    assert stats["streak"] == 1
    assert stats["month_entries"] == 1
    assert stats["month_words"] == 1

    store.lock()
    locked = store.stats("2026-11-05")
    assert locked["month_entries"] == 1
    assert locked["month_words"] == 0


def test_word_count_ignores_embedded_css(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    html_text = (
        "<html><head><style>p { color: red; }</style></head>"
        "<body><p>你好</p></body></html>"
    )
    store.create_entry(date_text="2026-11-26", html_text=html_text)
    assert store.stats("2026-11-26")["month_words"] == 2


def test_on_this_day_returns_previous_years(tmp_path):
    store = _store(tmp_path)
    store.initialize("pw1234")
    old = store.create_entry(date_text="2025-11-26", title="去年今天")
    older = store.create_entry(date_text="2024-11-26", title="前年今天")
    store.create_entry(date_text="2026-11-26", title="今天")
    store.create_entry(date_text="2026-11-25", title="昨天")

    metas = store.on_this_day("2026-11-26")
    assert [item["id"] for item in metas] == [old["id"], older["id"]]
    assert store.on_this_day("2026-11-25") == []
