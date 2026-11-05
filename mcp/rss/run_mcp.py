import hashlib
import json
import os
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("rss")

# 打包版脚本位于只读的安装目录，状态文件改由 MCP_STATE_DIR 指向工作区
_STATE_DIR_ENV = os.environ.get("MCP_STATE_DIR")
_STATE_DIR = Path(_STATE_DIR_ENV) if _STATE_DIR_ENV else Path(__file__).parent
_STATE_DIR.mkdir(parents=True, exist_ok=True)
ACK_FILE = _STATE_DIR / "ack_state.json"
LAST_FETCH_FILE = _STATE_DIR / "last_fetch.json"

# 直连队列：系统若配了 HTTP_PROXY 而代理没开，urllib 会直接连接被拒
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

POLL_HOURS = int(os.environ.get("RSS_POLL_HOURS", "1"))
# 单轮进入判定的候选条数：抓取全量，但只把评分最高的前几条交给模型逐条判定
MAX_EVENTS = int(os.environ.get("RSS_MAX_EVENTS", "5"))
KEYWORDS = os.environ.get("RSS_KEYWORDS", "AI,人工智能,大模型,机器学习,深度学习,LLM,Agent,自动化")


def _load_acks() -> dict[str, float]:
    try:
        return json.loads(ACK_FILE.read_text(encoding="utf-8")) if ACK_FILE.exists() else {}
    except Exception:
        return {}


def _save_acks(acks: dict[str, float]) -> None:
    ACK_FILE.write_text(json.dumps(acks, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_last_fetch() -> dict:
    try:
        return json.loads(LAST_FETCH_FILE.read_text(encoding="utf-8")) if LAST_FETCH_FILE.exists() else {}
    except Exception:
        return {}


def _save_last_fetch(data: dict) -> None:
    LAST_FETCH_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _parse_feeds() -> list[dict]:
    """从环境变量解析 RSS 源配置，格式：名称|地址|分类（每行一个）"""
    raw = os.environ.get("RSS_FEEDS", "")
    if not raw:
        return []
    feeds = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|")
        if len(parts) >= 2:
            name = parts[0].strip()
            url = parts[1].strip()
            cats = [c.strip() for c in parts[2].split(",")] if len(parts) > 2 else []
            feeds.append({"name": name, "url": url, "categories": cats})
        elif parts[0].startswith("http"):
            feeds.append({"name": parts[0], "url": parts[0], "categories": []})
    return feeds


def _fetch_feed(feed: dict) -> list[dict]:
    try:
        req = urllib.request.Request(
            feed["url"],
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; tomatocat-agent/1.0)",
                "Accept": "application/rss+xml, application/xml, text/xml",
            },
        )
        with _DIRECT_OPENER.open(req, timeout=15) as resp:
            data = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return []

    try:
        root = ET.fromstring(data)
    except Exception:
        return []

    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("{")[1].rsplit("}", 1)[0] + "/"

    articles = []
    for item in root.findall(f".//{ns}item"):
        try:
            title_el = item.find(f"{ns}title") if item.find(f"{ns}title") is not None else item.find("title")
            link_el = item.find(f"{ns}link") if item.find(f"{ns}link") is not None else item.find("link")
            desc_el = item.find(f"{ns}description") if item.find(f"{ns}description") is not None else item.find("description")
            pub_el = item.find(f"{ns}pubDate") if item.find(f"{ns}pubDate") is not None else item.find("pubDate")
            cat_el = item.find(f"{ns}category") if item.find(f"{ns}category") is not None else item.find("category")

            title = (title_el.text or "").strip() if title_el is not None else ""
            link = (link_el.text or "").strip() if link_el is not None else ""
            desc = (desc_el.text or "").strip() if desc_el is not None else ""
            pub = (pub_el.text or "")[:16] if pub_el is not None else ""
            cat = (cat_el.text or "").strip() if cat_el is not None else ""

            if not title or not link:
                continue

            articles.append({
                "title": title,
                "link": link,
                "description": desc[:300],
                "published": pub,
                "category": cat,
                "source": feed["name"],
                "source_categories": feed.get("categories", []),
            })
        except Exception:
            continue

    return articles


def _event_id(link: str) -> str:
    # 不用内置 hash()：字符串哈希每个进程都会变，重启后会导致同一条内容重复推送
    return "rss_" + hashlib.md5(link.encode("utf-8")).hexdigest()[:16]


def _score_article(article: dict) -> float:
    score = 0.0
    title_lower = article["title"].lower()
    desc_lower = article["description"].lower()

    for kw in KEYWORDS.split(","):
        kw = kw.strip().lower()
        if not kw:
            continue
        if kw in title_lower:
            score += 3.0
        elif kw in desc_lower:
            score += 1.0

    return score


def _format_article_content(article: dict) -> str:
    desc = article["description"] or "无描述"
    return (
        f"标题：{article['title']}\n"
        f"来源：{article['source']}\n"
        f"发布时间：{article['published'] or '未知'}\n"
        f"摘要：{desc[:150]}\n"
        f"链接：{article['link']}"
    )


def _fetch_all(existing: list[dict]) -> list[dict]:
    feeds = _parse_feeds()
    if not feeds:
        return list(existing)
    fetched: list[dict] = []
    for feed in feeds:
        fetched.extend(_fetch_feed(feed))
    return fetched


@mcp.tool()
def get_proactive_events() -> str:
    acks = _load_acks()
    now = time.time()

    last_fetch = _load_last_fetch()
    last_time = last_fetch.get("timestamp", 0)
    cached = last_fetch.get("articles", [])

    if now - last_time < POLL_HOURS * 3600 and cached:
        articles = cached
    else:
        fetched = _fetch_all(cached)
        if fetched:
            _save_last_fetch({"timestamp": now, "articles": fetched})
            articles = fetched
        else:
            articles = cached

    if not articles:
        return json.dumps([], ensure_ascii=False)

    scored = []
    for article in articles:
        event_id = _event_id(article["link"])
        if event_id in acks and now < acks[event_id]:
            continue
        scored.append((_score_article(article), article, event_id))

    scored.sort(key=lambda x: x[0], reverse=True)

    events = []
    for score, article, event_id in scored[:MAX_EVENTS]:
        events.append({
            "kind": "content",
            "event_id": event_id,
            "source_type": "rss",
            "source_name": article["source"],
            "title": f"[{article['source']}] {article['title'][:50]}",
            "content": _format_article_content(article),
            "severity": "normal",
            "score": round(score, 1),
        })

    return json.dumps(events, ensure_ascii=False)


@mcp.tool()
def acknowledge_events(event_ids: list[str], ttl_hours: int = 0) -> str:
    acks = _load_acks()
    until = time.time() + ttl_hours * 3600 if ttl_hours > 0 else float("inf")
    for eid in event_ids:
        acks[eid] = until
    _save_acks(acks)
    return json.dumps({"ok": True, "acked": len(event_ids)})


@mcp.tool()
def get_context() -> str:
    last_fetch = _load_last_fetch()
    articles = last_fetch.get("articles", [])
    if not articles:
        articles = _fetch_all([])
        if articles:
            _save_last_fetch({"timestamp": time.time(), "articles": articles})

    if not articles:
        return json.dumps({"available": False}, ensure_ascii=False)

    return json.dumps({
        "available": True,
        "latest_articles_count": len(articles),
        "latest_titles": [a["title"] for a in articles[:5]],
    }, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run(transport="stdio")
