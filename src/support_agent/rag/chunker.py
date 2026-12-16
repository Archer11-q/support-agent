import hashlib
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

ERROR_CODE_RE = re.compile(r"\bERR_[A-Z0-9_]+\b")
HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")


class DocChunk(BaseModel):
    chunk_id: str
    source_file: str
    section_title: str
    chunk_type: str = "text"  # text | table | code
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)


def _make_chunk_id(source_file: str, section_title: str, idx: int, content: str) -> str:
    digest = hashlib.sha1(f"{source_file}:{section_title}:{idx}:{content}".encode()).hexdigest()[:10]
    return f"chk_{digest}"


def _split_markdown_table(
    table_lines: list[str],
    max_chars: int,
) -> list[str]:
    """按行拆分超长 Markdown 表格，并在每个分块中保留表头，避免列语义丢失。"""
    if len(table_lines) <= 2:
        return ["\n".join(table_lines)]

    header = table_lines[:2]
    body_rows = table_lines[2:]
    header_text = "\n".join(header)
    blocks: list[str] = []
    current = list(header)
    current_len = len(header_text)

    for row in body_rows:
        if len(current) > 2 and current_len + len(row) + 1 > max_chars:
            blocks.append("\n".join(current))
            current = list(header)
            current_len = len(header_text)
        current.append(row)
        current_len += len(row) + 1

    if len(current) > 2:
        blocks.append("\n".join(current))
    return blocks


def chunk_markdown(
    text: str,
    source_file: str,
    max_chars: int = 700,
) -> list[DocChunk]:
    """结构感知 Markdown 切分：保留标题层级、完整代码块与带表头的表格。"""
    lines = text.splitlines()
    doc_title = source_file
    section_title = source_file
    chunks: list[DocChunk] = []

    i = 0
    buf: list[str] = []

    def flush_text() -> None:
        nonlocal buf
        raw = "\n".join(buf).strip()
        buf = []
        if not raw:
            return
        # 按段落合并至 max_chars
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", raw) if p.strip()]
        acc = ""
        for para in paragraphs:
            if acc and len(acc) + len(para) + 2 > max_chars:
                _append_chunk(acc, "text")
                acc = para
            else:
                acc = f"{acc}\n\n{para}" if acc else para
        if acc:
            _append_chunk(acc, "text")

    def _append_chunk(body: str, chunk_type: str) -> None:
        full_content = f"[{doc_title} > {section_title}]\n{body}"
        codes = sorted(set(ERROR_CODE_RE.findall(body)))
        chunk_id = _make_chunk_id(source_file, section_title, len(chunks), full_content)
        chunks.append(
            DocChunk(
                chunk_id=chunk_id,
                source_file=source_file,
                section_title=section_title,
                chunk_type=chunk_type,
                content=full_content,
                metadata={"doc_title": doc_title, "error_codes": codes},
            )
        )

    while i < len(lines):
        line = lines[i]
        heading_match = HEADING_RE.match(line)
        if heading_match:
            flush_text()
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            if level == 1:
                doc_title = title
                section_title = title
            else:
                section_title = title
            i += 1
            continue

        # 代码块保持完整
        if line.strip().startswith("```"):
            flush_text()
            code_lines = [line]
            i += 1
            while i < len(lines):
                code_lines.append(lines[i])
                if lines[i].strip().startswith("```"):
                    i += 1
                    break
                i += 1
            _append_chunk("\n".join(code_lines), "code")
            continue

        # Markdown 表格块（连续 | 开头行）
        if line.strip().startswith("|"):
            flush_text()
            table_lines: list[str] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                table_lines.append(lines[i].strip())
                i += 1
            for table_part in _split_markdown_table(table_lines, max_chars=max_chars):
                _append_chunk(table_part, "table")
            continue

        buf.append(line)
        i += 1

    flush_text()
    return chunks


def load_and_chunk_dir(docs_dir: Path, max_chars: int = 700) -> list[DocChunk]:
    chunks: list[DocChunk] = []
    for path in sorted(docs_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        chunks.extend(chunk_markdown(text, source_file=path.name, max_chars=max_chars))
    return chunks
