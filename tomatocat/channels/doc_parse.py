"""本地文档正文提取：PDF / Word（docx）。

拖到猫猫身上的文档由 Electron 主进程调用 /api/parse-file，
这里只做内存解析，不落盘、不上传，解析失败返回可读错误。
"""
from __future__ import annotations

from pathlib import Path

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 6000
SUPPORTED_EXTS = {".pdf", ".docx"}


def _extract_pdf(path: Path) -> tuple[str, int]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    parts: list[str] = []
    total = 0
    pages = 0
    for page in reader.pages:
        pages += 1
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        if text.strip():
            parts.append(text.strip())
            total += len(text)
        if total >= MAX_TEXT_CHARS:
            break
    return "\n\n".join(parts)[:MAX_TEXT_CHARS], pages


def _extract_docx(path: Path) -> tuple[str, int]:
    from docx import Document

    doc = Document(str(path))
    parts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    # 简历/报告常把关键信息放在表格里，一并抽取
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    text = "\n".join(parts)
    return text[:MAX_TEXT_CHARS], 0


def parse_document(raw_path: str) -> dict:
    """解析本地文档，返回 {ok, name, size, text, truncated, pages} 或 {ok: False, error}。"""
    if not raw_path:
        return {"ok": False, "error": "没有收到文件路径"}
    path = Path(raw_path)
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTS:
        return {"ok": False, "error": f"暂不支持解析 {ext or '该'} 格式"}
    try:
        size = path.stat().st_size
    except OSError:
        return {"ok": False, "error": "文件不存在或没有读取权限"}
    if size > MAX_FILE_BYTES:
        return {"ok": False, "error": "文件太大，20MB 以内的才能解析"}

    try:
        if ext == ".pdf":
            text, pages = _extract_pdf(path)
        else:
            text, pages = _extract_docx(path)
    except Exception as exc:  # 加密、损坏、扫描件等
        return {"ok": False, "error": f"解析失败：{exc}"}

    text = text.strip()
    if not text:
        return {
            "ok": False,
            "error": "没有提取到文字（可能是扫描件或纯图片 PDF）",
        }
    return {
        "ok": True,
        "name": path.name,
        "size": size,
        "text": text,
        "truncated": len(text) >= MAX_TEXT_CHARS,
        "pages": pages,
    }
