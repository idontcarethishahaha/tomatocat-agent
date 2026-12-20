import json
import os
import re
import time
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("arxiv")

# 打包版脚本位于只读的安装目录，状态文件改由 MCP_STATE_DIR 指向工作区
_STATE_DIR_ENV = os.environ.get("MCP_STATE_DIR")
_STATE_DIR = Path(_STATE_DIR_ENV) if _STATE_DIR_ENV else Path(__file__).parent
_STATE_DIR.mkdir(parents=True, exist_ok=True)
ACK_FILE = _STATE_DIR / "ack_state.json"
LAST_FETCH_FILE = _STATE_DIR / "last_fetch.json"

ARXIV_BASE = "http://export.arxiv.org/api/query"
# 旧版 API 会被 arXiv 按 IP 拦截 403，官方每日 RSS 作为备用源
ARXIV_RSS_BASE = "https://rss.arxiv.org/rss/"
# 直连队列：系统若配了 HTTP_PROXY 而代理没开，urllib 会直接连接被拒
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

CATEGORIES = os.environ.get("ARXIV_CATS", "cs.CL,cs.AI,cs.LG,cs.MA,cs.RO").split(",")
MAX_RESULTS = int(os.environ.get("ARXIV_MAX", "20"))
KEYWORDS = os.environ.get("ARXIV_KEYWORDS", "agent,LLM,large language model")
POLL_HOURS = int(os.environ.get("ARXIV_POLL_HOURS", "1"))
# 单轮进入判定的候选条数：抓取仍取 20 条，但只把评分最高的前几条交给模型逐条判定，
# 避免 20 条内容全部逐条调用模型（参考 akashic-agent：抓 20、只判 top 5）。
MAX_EVENTS = int(os.environ.get("ARXIV_MAX_EVENTS", "8"))
# 抓取失败后短时间内不重试，避免每轮轮询都去打已经超时的接口
FETCH_FAIL_BACKOFF_SECONDS = int(os.environ.get("ARXIV_FAIL_BACKOFF", "600"))
_last_failure_at = 0.0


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


def _build_query() -> str:
    cat_parts = [f"cat:{c.strip()}" for c in CATEGORIES if c.strip()]
    kw_parts = []
    for kw in KEYWORDS.split(","):
        kw = kw.strip()
        if kw:
            kw_parts.append(f'all:"{kw}"')
    query_parts = []
    if cat_parts:
        query_parts.append("(" + " OR ".join(cat_parts) + ")")
    if kw_parts:
        query_parts.append("(" + " OR ".join(kw_parts) + ")")
    return " AND ".join(query_parts) if query_parts else "cat:cs.AI"


def _fetch_api_papers() -> tuple[list[dict], str]:
    """调用旧版 arXiv API。返回 (papers, error)；error 为空串表示请求成功。"""
    query = _build_query()
    params = {
        "search_query": query,
        "start": 0,
        "max_results": MAX_RESULTS,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
    }
    url = ARXIV_BASE + "?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "tomatocat-agent/1.0"})
        with _DIRECT_OPENER.open(req, timeout=20) as resp:
            data = resp.read().decode("utf-8")
    except Exception as exc:
        return [], f"请求失败: {type(exc).__name__}: {exc}"

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    try:
        root = ET.fromstring(data)
    except Exception as exc:
        return [], f"响应解析失败: {type(exc).__name__}: {exc}"

    papers = []
    for entry in root.findall("atom:entry", ns):
        try:
            arxiv_id = entry.find("atom:id", ns).text.strip()
            title = entry.find("atom:title", ns).text.strip().replace("\n", " ")
            summary = entry.find("atom:summary", ns).text.strip().replace("\n", " ")
            published = entry.find("atom:published", ns).text
            authors = [
                a.find("atom:name", ns).text
                for a in entry.findall("atom:author", ns)
            ]
            cats = [c.get("term") for c in entry.findall("atom:category", ns)]
            pdf_link = ""
            for link in entry.findall("atom:link", ns):
                if link.get("title") == "pdf":
                    pdf_link = link.get("href", "")
                    break
            abs_link = arxiv_id

            papers.append({
                "id": arxiv_id,
                "title": title,
                "summary": summary,
                "published": published,
                "authors": authors[:5],
                "categories": cats,
                "pdf_url": pdf_link,
                "abs_url": abs_link,
            })
        except Exception:
            continue

    return papers, ""


def _strip_rss_description(desc: str) -> str:
    """去掉 RSS 描述里的 arXiv 编号前缀和 Abstract: 标记。"""
    text = desc.strip()
    text = re.sub(r"^arXiv:\S+\s+Announce Type:\s*\S+\s*", "", text)
    return re.sub(r"^Abstract:\s*", "", text)


def _fetch_rss_papers() -> tuple[list[dict], str]:
    """RSS 备用源：旧版 API 被 403 拦截时，改读官方每日分类 feed。"""
    papers: list[dict] = []
    seen: set[str] = set()
    errors: list[str] = []
    categories = [c.strip() for c in CATEGORIES if c.strip()]
    for index, category in enumerate(categories):
        if index:
            # arXiv 老接口限速：每 3 秒最多一次请求
            time.sleep(3.2)
        try:
            req = urllib.request.Request(
                ARXIV_RSS_BASE + category,
                headers={"User-Agent": "tomatocat-agent/1.0"},
            )
            with _DIRECT_OPENER.open(req, timeout=20) as resp:
                data = resp.read().decode("utf-8")
            root = ET.fromstring(data)
        except Exception as exc:
            errors.append(f"{category}: {type(exc).__name__}: {exc}")
            continue

        for item in root.iter("item"):
            link = (item.findtext("link") or "").strip()
            match = re.search(r"arxiv\.org/abs/([^/?#]+)$", link)
            if not match:
                continue
            arxiv_id = match.group(1)
            if arxiv_id in seen:
                continue
            seen.add(arxiv_id)

            pub_date = (item.findtext("pubDate") or "").strip()
            published = pub_date
            if pub_date:
                try:
                    published = parsedate_to_datetime(pub_date).date().isoformat()
                except Exception:
                    pass
            authors = [
                name.strip()
                for name in (
                    item.findtext("{http://purl.org/dc/elements/1.1/}creator") or ""
                ).split(",")
                if name.strip()
            ]
            cat = (item.findtext("category") or "").strip()
            papers.append({
                "id": f"http://arxiv.org/abs/{arxiv_id}",
                "title": (item.findtext("title") or "").strip().replace("\n", " "),
                "summary": _strip_rss_description(item.findtext("description") or ""),
                "published": published,
                "authors": authors[:5],
                "categories": [cat] if cat else [],
                "pdf_url": "",
                "abs_url": link,
            })

    if papers:
        return papers[:MAX_RESULTS], ""
    return [], "; ".join(errors)


def _fetch_papers() -> tuple[list[dict], str]:
    """抓取论文列表：优先旧版 API，被拦截时自动回退到官方 RSS。"""
    papers, api_error = _fetch_api_papers()
    if papers:
        return papers, ""
    rss_papers, rss_error = _fetch_rss_papers()
    if rss_papers:
        return rss_papers, ""
    return [], f"{api_error}；RSS 备用源也失败: {rss_error}"


def _score_paper(paper: dict) -> float:
    score = 0.0
    title_lower = paper["title"].lower()
    summary_lower = paper["summary"].lower()

    agent_kw = ["agent", "agents", "multi-agent", "multiagent", "autonomous"]
    llm_kw = ["large language model", "llm", "gpt", "transformer"]
    hot_kw = ["reasoning", "planning","tool use", "rag", "finetune", "alignment"]

    for kw in agent_kw:
        if kw in title_lower:
            score += 3.0
        elif kw in summary_lower:
            score += 1.0

    for kw in llm_kw:
        if kw in title_lower:
            score += 2.0
        elif kw in summary_lower:
            score += 0.5

    for kw in hot_kw:
        if kw in title_lower:
            score += 1.5

    if "cs.cl" in [c.lower() for c in paper["categories"]]:
        score += 1.0
    if "cs.ai" in [c.lower() for c in paper["categories"]]:
        score += 0.5

    return score


def _format_paper_content(paper: dict) -> str:
    authors = ", ".join(paper["authors"][:3])
    if len(paper["authors"]) > 3:
        authors += " 等"
    summary = paper["summary"][:200]
    if len(paper["summary"]) > 200:
        summary += "..."
    cats = ", ".join(paper["categories"][:5])
    return (
        f"标题：{paper['title']}\n"
        f"作者：{authors}\n"
        f"分类：{cats}\n"
        f"发布：{paper['published'][:10]}\n"
        f"摘要：{summary}\n"
        f"链接：{paper['abs_url']}"
    )


@mcp.tool()
def get_proactive_events() -> str:
    global _last_failure_at
    acks = _load_acks()
    now = time.time()
    today = time.strftime("%Y-%m-%d", time.localtime())

    last_fetch = _load_last_fetch()
    last_time = last_fetch.get("timestamp", 0)
    cached_papers = last_fetch.get("papers", [])

    fetch_error = ""
    if now - last_time < POLL_HOURS * 3600 and cached_papers:
        papers = cached_papers
    else:
        # 刚失败过：本轮直接跳过，避免每个轮询周期都去撞超时接口
        if now - _last_failure_at < FETCH_FAIL_BACKOFF_SECONDS:
            return json.dumps([], ensure_ascii=False)
        papers, fetch_error = _fetch_papers()
        if papers:
            _save_last_fetch({"timestamp": now, "papers": papers})
        else:
            _last_failure_at = now
            papers = cached_papers or []

    events = []
    if fetch_error:
        events.append({
            "kind": "error",
            "event_id": "",
            "source_type": "arxiv",
            "source_name": "arXiv",
            "title": "arXiv 抓取失败",
            "content": f"{fetch_error}（{'已回退到上次缓存' if papers else '暂无缓存可用'}）",
            "severity": "warning",
        })

    if not papers:
        return json.dumps(events, ensure_ascii=False)

    scored = []
    for p in papers:
        pid = p["id"].replace("http://arxiv.org/abs/", "")
        event_id = f"arxiv_{pid}"
        if event_id in acks and now < acks[event_id]:
            continue
        score = _score_paper(p)
        scored.append((score, p, event_id))

    scored.sort(key=lambda x: x[0], reverse=True)

    for score, paper, event_id in scored[:MAX_EVENTS]:
        content = _format_paper_content(paper)
        events.append({
            "kind": "content",
            "event_id": event_id,
            "source_type": "arxiv",
            "source_name": "arXiv",
            "title": f"[论文] {paper['title'][:60]}",
            "content": content,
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
    papers = last_fetch.get("papers", [])
    fetch_error = ""
    if not papers:
        papers, fetch_error = _fetch_papers()
        if papers:
            _save_last_fetch({"timestamp": time.time(), "papers": papers})

    if not papers:
        payload = {"available": False}
        if fetch_error:
            payload["error"] = fetch_error
        return json.dumps(payload, ensure_ascii=False)

    latest_titles = [p["title"] for p in papers[:5]]
    context = {
        "available": True,
        "latest_papers_count": len(papers),
        "latest_titles": latest_titles,
    }
    return json.dumps(context, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run(transport="stdio")
