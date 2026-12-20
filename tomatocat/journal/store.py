"""电子手账数据层：加密正文 + 明文索引 + 贴纸 + 猫可见摘要。

目录结构（<workspace>/journal/）::

    config.json                 盐值、密码校验值、自动锁时长
    index.json                  每篇的日期/标题/心情/天气/标签等元数据（不含正文）
    entries/YYYY/MM/<id>.enc    AES-GCM 加密的正文（HTML + 贴纸布局）
    stickers/                   用户导入的贴纸图片
    shared/<id>.md              显式允许猫看时导出的明文摘要

正文只存在于 .enc 文件里，读取需要先在内存中持有解锁后的密钥；
``index.json`` 和 ``shared/`` 是仅有的明文落点，前者不含正文。
"""

from __future__ import annotations

import html as html_lib
import json
import re
import shutil
import threading
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .crypto import (
    JournalCryptoError,
    check_verifier,
    decrypt,
    derive_key,
    encrypt,
    make_verifier,
    new_salt,
)

DEFAULT_AUTOLOCK_MINUTES = 10
IMPORT_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_SHARED_CHARS = 4000

_CONFIG = "config.json"
_INDEX = "index.json"
_ENTRIES = "entries"
_STICKERS = "stickers"
_BACKGROUNDS = "backgrounds"
_SHARED = "shared"


class JournalError(ValueError):
    """面向用户的手账错误，界面直接显示消息。"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _normalize_date(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return date.today().strftime("%Y-%m-%d")


def _normalize_tags(tags: Any) -> list[str]:
    if isinstance(tags, str):
        raw = re.split(r"[,，、\s]+", tags)
    elif isinstance(tags, (list, tuple, set)):
        raw = [str(item) for item in tags]
    else:
        raw = []
    result: list[str] = []
    for item in raw:
        name = str(item).strip().lstrip("#").strip()
        if name and name not in result:
            result.append(name)
        if len(result) >= 12:
            break
    return result


def _normalize_stickers(stickers: Any) -> list[dict[str, Any]]:
    if not isinstance(stickers, list):
        return []
    result: list[dict[str, Any]] = []
    for raw in stickers:
        if not isinstance(raw, dict):
            continue
        src = str(raw.get("src") or "").strip()
        if not src:
            continue
        try:
            x = float(raw.get("x") or 0)
            y = float(raw.get("y") or 0)
            scale = max(0.2, min(5.0, float(raw.get("scale") or 1)))
            rotation = float(raw.get("rotation") or 0)
        except (TypeError, ValueError):
            continue
        result.append(
            {"src": src, "x": round(x, 2), "y": round(y, 2),
             "scale": round(scale, 3), "rotation": round(rotation, 2)}
        )
    return result


_MAX_STROKES = 400
_MAX_POINTS_PER_STROKE = 4000


def _normalize_drawing(drawing: Any) -> list[dict[str, Any]]:
    """校验并裁剪涂鸦笔迹：颜色、粗细与折线点。"""
    if not isinstance(drawing, list):
        return []
    result: list[dict[str, Any]] = []
    for raw in drawing:
        if len(result) >= _MAX_STROKES:
            break
        if not isinstance(raw, dict):
            continue
        points_raw = raw.get("points")
        if not isinstance(points_raw, (list, tuple)):
            continue
        points: list[list[float]] = []
        for point in points_raw:
            if len(points) >= _MAX_POINTS_PER_STROKE:
                break
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue
            try:
                x = float(point[0])
                y = float(point[1])
            except (TypeError, ValueError):
                continue
            points.append([round(x, 2), round(y, 2)])
        if not points:
            continue
        color = str(raw.get("color") or "#3B3226").strip()
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            color = "#3B3226"
        try:
            width = float(raw.get("width") or 3.0)
        except (TypeError, ValueError):
            width = 3.0
        width = max(0.5, min(20.0, width))
        result.append(
            {"color": color.upper(), "width": round(width, 2), "points": points}
        )
    return result


def _html_to_text(html_text: str) -> str:
    # QTextDocument.toHtml() 会带 <style> 块，里面的 CSS 不是正文，先整段去掉
    text = re.sub(r"(?is)<(style|script)\b[^>]*>.*?</\1>", "", html_text or "")
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|h[1-6])\s*>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_lib.unescape(text)
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


class JournalStore:
    """手账的加密读写与索引管理，界面层只通过它访问数据。"""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self._lock = threading.RLock()
        self._key: bytes | None = None
        self._salt: bytes | None = None
        self._cfg: dict[str, Any] = {}
        self._load_config()

    # ── 路径 ─────────────────────────────────────────────

    @property
    def config_path(self) -> Path:
        return self.root / _CONFIG

    @property
    def index_path(self) -> Path:
        return self.root / _INDEX

    @property
    def entries_dir(self) -> Path:
        return self.root / _ENTRIES

    @property
    def stickers_dir(self) -> Path:
        return self.root / _STICKERS

    @property
    def backgrounds_dir(self) -> Path:
        return self.root / _BACKGROUNDS

    @property
    def shared_dir(self) -> Path:
        return self.root / _SHARED

    def entry_path(self, date_text: str, entry_id: str) -> Path:
        day = _normalize_date(date_text)
        return self.entries_dir / day[:4] / day[5:7] / f"{entry_id}.enc"

    def sticker_path(self, filename: str) -> Path:
        return self.stickers_dir / Path(filename).name

    def background_path(self, filename: str) -> Path:
        return self.backgrounds_dir / Path(filename).name

    def shared_path(self, entry_id: str) -> Path:
        return self.shared_dir / f"{entry_id}.md"

    # ── 配置与解锁 ───────────────────────────────────────

    def _load_config(self) -> None:
        raw = _read_json(self.config_path, None)
        self._cfg = raw if isinstance(raw, dict) else {}
        try:
            self._salt = bytes.fromhex(str(self._cfg.get("salt") or ""))
        except ValueError:
            self._salt = None

    def _save_config(self) -> None:
        self._cfg["version"] = 1
        _write_json(self.config_path, self._cfg)

    def reload_config(self) -> None:
        """重新读取磁盘配置：另一个窗口可能刚设置或修改过密码。"""
        with self._lock:
            old_salt = self._salt
            self._load_config()
            # 盐值变化说明密码已被更换，内存里的旧密钥不能再用于解密
            if old_salt is not None and self._salt != old_salt:
                self._key = None

    @property
    def initialized(self) -> bool:
        return bool(self._salt) and bool(self._cfg.get("verifier"))

    @property
    def unlocked(self) -> bool:
        return self._key is not None

    @property
    def autolock_minutes(self) -> int:
        try:
            return max(1, min(240, int(self._cfg.get("autolock_minutes")
                                        or DEFAULT_AUTOLOCK_MINUTES)))
        except (TypeError, ValueError):
            return DEFAULT_AUTOLOCK_MINUTES

    def set_autolock_minutes(self, minutes: int) -> int:
        try:
            value = max(1, min(240, int(minutes)))
        except (TypeError, ValueError):
            value = DEFAULT_AUTOLOCK_MINUTES
        self._cfg["autolock_minutes"] = value
        self._save_config()
        return value

    def initialize(self, password: str) -> None:
        """首次设置主密码：生成盐值与校验值，并保持解锁状态。"""
        if self.initialized:
            raise JournalError("手账已经设置过密码了")
        if len(password or "") < 4:
            raise JournalError("主密码至少 4 位")
        salt = new_salt()
        key = derive_key(password, salt)
        with self._lock:
            self._salt = salt
            self._key = key
            self._cfg = {
                "version": 1,
                "salt": salt.hex(),
                "verifier": make_verifier(key).hex(),
                "autolock_minutes": DEFAULT_AUTOLOCK_MINUTES,
            }
            self._save_config()

    def unlock(self, password: str) -> bool:
        if not self.initialized:
            raise JournalError("手账还没设置主密码")
        assert self._salt is not None
        try:
            key = derive_key(password, self._salt)
        except JournalCryptoError as exc:
            raise JournalError(str(exc)) from exc
        try:
            verifier = bytes.fromhex(str(self._cfg.get("verifier") or ""))
        except ValueError:
            verifier = b""
        if not check_verifier(key, verifier):
            raise JournalError("密码不正确")
        with self._lock:
            self._key = key
        return True

    def lock(self) -> None:
        with self._lock:
            self._key = None

    def change_password(self, old_password: str, new_password: str) -> None:
        """验证旧密码后用新密码重加密全部正文。"""
        if not self.initialized:
            raise JournalError("手账还没设置主密码")
        if len(new_password or "") < 4:
            raise JournalError("新密码至少 4 位")
        assert self._salt is not None
        old_key = derive_key(old_password, self._salt)
        try:
            verifier = bytes.fromhex(str(self._cfg.get("verifier") or ""))
        except ValueError:
            verifier = b""
        if not check_verifier(old_key, verifier):
            raise JournalError("原密码不正确")

        salt = new_salt()
        new_key = derive_key(new_password, salt)
        with self._lock:
            for meta in self._load_index():
                path = self.entry_path(meta["date"], meta["id"])
                if not path.exists():
                    continue
                body = decrypt(old_key, path.read_bytes())
                path.write_bytes(encrypt(new_key, body))
            self._salt = salt
            self._key = new_key
            self._cfg["salt"] = salt.hex()
            self._cfg["verifier"] = make_verifier(new_key).hex()
            self._save_config()

    def reset_all(self) -> None:
        """忘记密码的兜底：清空全部手账数据与密码配置。"""
        with self._lock:
            self._key = None
            self._salt = None
            self._cfg = {}
            shutil.rmtree(self.entries_dir, ignore_errors=True)
            shutil.rmtree(self.shared_dir, ignore_errors=True)
            shutil.rmtree(self.stickers_dir, ignore_errors=True)
            shutil.rmtree(self.backgrounds_dir, ignore_errors=True)
            self.index_path.unlink(missing_ok=True)
            self.config_path.unlink(missing_ok=True)

    def _require_unlocked(self) -> bytes:
        if self._key is None:
            raise JournalError("手账已锁定，请先解锁")
        return self._key

    # ── 索引 ─────────────────────────────────────────────

    def _load_index(self) -> list[dict[str, Any]]:
        raw = _read_json(self.index_path, [])
        if not isinstance(raw, list):
            return []
        result: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            entry_id = str(item.get("id") or "").strip()
            if not entry_id:
                continue
            result.append(
                {
                    "id": entry_id,
                    "date": _normalize_date(item.get("date")),
                    "title": str(item.get("title") or "").strip(),
                    "mood": str(item.get("mood") or "").strip(),
                    "weather": str(item.get("weather") or "").strip(),
                    "tags": _normalize_tags(item.get("tags")),
                    "has_stickers": bool(item.get("has_stickers")),
                    "allow_cat": bool(item.get("allow_cat")),
                    "created_at": str(item.get("created_at") or ""),
                    "updated_at": str(item.get("updated_at") or ""),
                }
            )
        result.sort(key=lambda e: (e["date"], e["created_at"]), reverse=True)
        return result

    def _save_index(self, entries: list[dict[str, Any]]) -> None:
        entries.sort(key=lambda e: (e["date"], e["created_at"]), reverse=True)
        with self._lock:
            _write_json(self.index_path, entries)

    # ── 正文读写 ─────────────────────────────────────────

    def _read_body(self, path: Path) -> dict[str, Any]:
        key = self._require_unlocked()
        try:
            raw = decrypt(key, path.read_bytes())
            body = json.loads(raw.decode("utf-8"))
        except JournalCryptoError as exc:
            raise JournalError(str(exc)) from exc
        except (OSError, ValueError) as exc:
            raise JournalError(f"正文读取失败：{exc}") from exc
        if not isinstance(body, dict):
            body = {}
        return {
            "html": str(body.get("html") or ""),
            "stickers": _normalize_stickers(body.get("stickers")),
            "drawing": _normalize_drawing(body.get("drawing")),
        }

    def _write_body(self, path: Path, body: dict[str, Any]) -> None:
        key = self._require_unlocked()
        payload = json.dumps(
            {"html": str(body.get("html") or ""),
             "stickers": _normalize_stickers(body.get("stickers")),
             "drawing": _normalize_drawing(body.get("drawing"))},
            ensure_ascii=False,
        ).encode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(encrypt(key, payload))
        tmp.replace(path)

    # ── 条目 CRUD ────────────────────────────────────────

    def create_entry(
        self,
        *,
        date_text: Any = None,
        title: str = "",
        mood: str = "",
        weather: str = "",
        tags: Any = None,
        html_text: str = "",
        stickers: Any = None,
        drawing: Any = None,
        allow_cat: bool = False,
    ) -> dict[str, Any]:
        self._require_unlocked()
        moment = _now()
        entry = {
            "id": uuid.uuid4().hex[:12],
            "date": _normalize_date(date_text),
            "title": (title or "").strip()[:80],
            "mood": (mood or "").strip()[:16],
            "weather": (weather or "").strip()[:32],
            "tags": _normalize_tags(tags),
            "has_stickers": bool(_normalize_stickers(stickers)),
            "allow_cat": bool(allow_cat),
            "created_at": moment,
            "updated_at": moment,
        }
        body = {
            "html": html_text or "",
            "stickers": _normalize_stickers(stickers),
            "drawing": _normalize_drawing(drawing),
        }
        self._write_body(self.entry_path(entry["date"], entry["id"]), body)
        index = self._load_index()
        index.append(entry)
        self._save_index(index)
        if entry["allow_cat"]:
            self.export_shared(entry["id"])
        return dict(entry)

    def get_entry(self, entry_id: str) -> dict[str, Any]:
        meta = self._find_meta(entry_id)
        path = self.entry_path(meta["date"], entry_id)
        if not path.exists():
            raise JournalError("这篇手账的正文不见了")
        body = self._read_body(path)
        return {**meta, **body}

    def update_entry(
        self,
        entry_id: str,
        *,
        date_text: Any = None,
        title: str | None = None,
        mood: str | None = None,
        weather: str | None = None,
        tags: Any = None,
        html_text: str | None = None,
        stickers: Any = None,
        drawing: Any = None,
        allow_cat: bool | None = None,
    ) -> dict[str, Any]:
        self._require_unlocked()
        index = self._load_index()
        meta = next((item for item in index if item["id"] == entry_id), None)
        if meta is None:
            raise JournalError("这篇手账不存在")

        old_path = self.entry_path(meta["date"], entry_id)
        try:
            body = self._read_body(old_path) if old_path.exists() else {
                "html": "", "stickers": [], "drawing": []
            }
        except JournalError:
            body = {"html": "", "stickers": [], "drawing": []}
        if html_text is not None:
            body["html"] = html_text
        if stickers is not None:
            body["stickers"] = _normalize_stickers(stickers)
        if drawing is not None:
            body["drawing"] = _normalize_drawing(drawing)

        if date_text:
            meta["date"] = _normalize_date(date_text)
        if title is not None:
            meta["title"] = title.strip()[:80]
        if mood is not None:
            meta["mood"] = mood.strip()[:16]
        if weather is not None:
            meta["weather"] = weather.strip()[:32]
        if tags is not None:
            meta["tags"] = _normalize_tags(tags)
        if allow_cat is not None:
            meta["allow_cat"] = bool(allow_cat)
        meta["has_stickers"] = bool(body["stickers"])
        meta["updated_at"] = _now()

        new_path = self.entry_path(meta["date"], entry_id)
        self._write_body(new_path, body)
        if new_path != old_path and old_path.exists():
            old_path.unlink(missing_ok=True)
        self._save_index(index)

        if meta["allow_cat"]:
            self.export_shared(entry_id)
        else:
            self.remove_shared(entry_id)
        return dict(meta)

    def set_allow_cat(self, entry_id: str, allow: bool) -> dict[str, Any]:
        return self.update_entry(entry_id, allow_cat=bool(allow))

    def delete_entry(self, entry_id: str) -> bool:
        index = self._load_index()
        meta = next((item for item in index if item["id"] == entry_id), None)
        if meta is None:
            return False
        with self._lock:
            self.entry_path(meta["date"], entry_id).unlink(missing_ok=True)
            remaining = [item for item in index if item["id"] != entry_id]
            self._save_index(remaining)
            self.remove_shared(entry_id)
        return True

    def list_entries(self, date_text: str = "", tag: str = "") -> list[dict[str, Any]]:
        entries = self._load_index()
        if date_text:
            day = _normalize_date(date_text)
            entries = [item for item in entries if item["date"] == day]
        if tag:
            name = tag.strip().lstrip("#")
            entries = [item for item in entries if name in item["tags"]]
        return entries

    def dates_with_entries(self) -> list[str]:
        return sorted({item["date"] for item in self._load_index()})

    def entry_count(self) -> int:
        return len(self._load_index())

    def all_tags(self) -> list[str]:
        tags: dict[str, int] = {}
        for item in self._load_index():
            for name in item["tags"]:
                tags[name] = tags.get(name, 0) + 1
        return [name for name, _ in sorted(tags.items(), key=lambda pair: -pair[1])]

    def on_this_day(self, day: Any = None) -> list[dict[str, Any]]:
        """往年同一个「月-日」写过的手账（不含今年），用于「那年今日」。"""
        text = _normalize_date(day or date.today())
        key = text[5:]
        return [
            item
            for item in self._load_index()
            if item["date"][5:] == key and item["date"] != text
        ]

    def stats(self, today: Any = None) -> dict[str, Any]:
        """连续记录天数、累计篇数、本月篇数/字数、本月心情分布。

        字数需要解密正文，锁定状态下只返回条数相关的统计。
        """
        current = date.fromisoformat(_normalize_date(today or date.today()))
        index = self._load_index()
        days = sorted({item["date"] for item in index})
        day_set = set(days)

        streak = 0
        cursor = current
        if cursor.isoformat() not in day_set:
            cursor -= timedelta(days=1)
        while cursor.isoformat() in day_set:
            streak += 1
            cursor -= timedelta(days=1)

        longest = run = 0
        previous: date | None = None
        for text in days:
            moment = date.fromisoformat(text)
            run = run + 1 if previous and (moment - previous).days == 1 else 1
            longest = max(longest, run)
            previous = moment

        month = current.strftime("%Y-%m")
        month_entries = [item for item in index if item["date"].startswith(month)]
        words = 0
        moods: dict[str, int] = {}
        for item in month_entries:
            if item["mood"]:
                moods[item["mood"]] = moods.get(item["mood"], 0) + 1
            if not self.unlocked:
                continue
            path = self.entry_path(item["date"], item["id"])
            if not path.exists():
                continue
            try:
                body = self._read_body(path)
            except JournalError:
                continue
            words += len(re.sub(r"\s+", "", _html_to_text(body["html"])))

        return {
            "total": len(index),
            "streak": streak,
            "longest": longest,
            "month_entries": len(month_entries),
            "month_words": words,
            "mood_counts": sorted(moods.items(), key=lambda pair: -pair[1]),
        }

    def _find_meta(self, entry_id: str) -> dict[str, Any]:
        meta = next((item for item in self._load_index() if item["id"] == entry_id), None)
        if meta is None:
            raise JournalError("这篇手账不存在")
        return meta

    # ── 贴纸 ─────────────────────────────────────────────

    def import_sticker(self, source: str | Path) -> str:
        """把用户选的图片复制到 stickers/，返回落盘文件名。"""
        path = Path(source)
        if not path.is_file():
            raise JournalError(f"图片不存在：{source}")
        if path.suffix.lower() not in IMPORT_EXTS:
            raise JournalError("只支持 PNG / JPG / JPEG / WEBP / GIF 图片")
        name = f"{uuid.uuid4().hex[:8]}_{path.name}"
        target = self.stickers_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        return name

    def imported_stickers(self) -> list[str]:
        if not self.stickers_dir.exists():
            return []
        return sorted(
            item.name
            for item in self.stickers_dir.iterdir()
            if item.is_file() and item.suffix.lower() in IMPORT_EXTS
        )

    # ── 自选背景图 ───────────────────────────────────────

    def import_background(self, source: str | Path) -> str:
        """把用户选的背景图复制到 backgrounds/，返回落盘文件名。"""
        path = Path(source)
        if not path.is_file():
            raise JournalError(f"图片不存在：{source}")
        if path.suffix.lower() not in IMPORT_EXTS:
            raise JournalError("只支持 PNG / JPG / JPEG / WEBP / GIF 图片")
        name = f"{uuid.uuid4().hex[:8]}_{path.name}"
        target = self.backgrounds_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        return name

    # ── 猫可见摘要 ───────────────────────────────────────

    def export_shared(self, entry_id: str) -> Path | None:
        """仅当 allow_cat 打开时，导出明文摘要；否则移除旧的摘要。"""
        entry = self.get_entry(entry_id)
        if not entry.get("allow_cat"):
            self.remove_shared(entry_id)
            return None
        path = self.shared_path(entry_id)
        text = self._shared_markdown(entry)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return path

    def remove_shared(self, entry_id: str) -> None:
        self.shared_path(entry_id).unlink(missing_ok=True)

    @staticmethod
    def _shared_markdown(entry: dict[str, Any]) -> str:
        title = entry.get("title") or "无标题手账"
        lines = [f"# {title}", "", f"- 日期：{entry['date']}"]
        if entry.get("mood"):
            lines.append(f"- 心情：{entry['mood']}")
        if entry.get("weather"):
            lines.append(f"- 天气：{entry['weather']}")
        if entry.get("tags"):
            lines.append("- 标签：" + " ".join(f"#{tag}" for tag in entry["tags"]))
        body = _html_to_text(entry.get("html", ""))[:MAX_SHARED_CHARS]
        if body:
            lines.extend(["", "---", "", body])
        return "\n".join(lines) + "\n"
