#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文档分块：把 Markdown 正文切成适合检索与引用的短片段。

设计要点：
1. 先按 Markdown 二级/三级标题分节（文献的 `## Abstract`、说明书的
   `## Indications and usage` 等），节标题会写进片段元数据；三级标题会带上级
   标题（如 `Dosage and administration > 2.1 ...`）。第一个 `##` 之前的标题、
   期刊、作者等属于元数据，不进入正文分块。
2. 节内按空行分段；单段超过 `max_tokens` 时先按句子拆开，单句仍超长时再按
   词硬切，保证任何片段都不超过 `max_tokens`（被硬切的超长词除外，实际语料
   不会出现）。
3. 相邻片段按 `overlap_tokens` 保留上一片段的尾部句子作为重叠，避免一句话被
   切断后两边都查不到。
4. Token 数用 `estimate_tokens()` 估算：英文按空白分词后 1 词 ≈ 1.33 token，
   中日韩字符按 1 字 ≈ 1 token。仓库当前未安装分词器（tiktoken 等），这是
   近似值而不是精确 tokenizer 结果，用于控制块大小，写入统计时如实标注。

索引文本（写入 `chunks_fts.text`）的格式：
    第一行：文档标题
    第二行（有章节时）：`Section: 章节名`
    空行
    片段正文
这样 BM25 能命中标题与章节名，检索结果也能从文本自身还原标题/章节（即使
`documents` 表里没有对应记录）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

DEFAULT_MAX_TOKENS = 500
DEFAULT_OVERLAP_TOKENS = 70

# 章节标题：行首 2~4 个 #；一级标题（# 文档名）不切节
_HEADING_RE = re.compile(r"^(#{2,4})\s+(.+?)\s*#*\s*$")
# 英文词、带连字符/撇号的词（如 2'-O-methyl、off-target）
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 按句末标点加空白切句（保留标点）；中文句末无空格也能切
_SENTENCE_RE = re.compile(r"(?<=[.!?。！？])[\s]+|(?<=[。！？])")
_BLANK_LINE_RE = re.compile(r"\n\s*\n+")


def estimate_tokens(text: str) -> int:
    """估算一段文本的 token 数（近似值，说明见模块文档）。

    英文/数字词按 1 词 ≈ 1.33 token 计，中日韩字符按 1 字 ≈ 1 token 计；
    空白串返回 0。该值只用于控制分块大小，不代表真实分词器的计数。
    """
    if not text or not text.strip():
        return 0
    words = len(_WORD_RE.findall(text))
    cjk = len(_CJK_RE.findall(text))
    return max(1, int(round(words * 1.33 + cjk)))


@dataclass(frozen=True)
class Chunk:
    """一个文本片段。"""

    doc_id: str
    chunk_id: str
    index: int
    section: str
    text: str
    tokens: int


def split_sections(body: str) -> list[tuple[str, str]]:
    """把 Markdown 正文按 `##`/`###`/`####` 标题分节，返回 [(章节名, 正文), ...]。

    - 第一个 `##` 之前的内容（文档标题、期刊、作者等元数据）直接跳过。
    - 三级及以下标题会拼上最近的二级标题，如 `Indications and usage > 2.1`。
    - 去掉空章节；正文里没有 `##` 标题时，整篇作为一个章节（章节名为空串），
      若首行是一级标题 `# ...` 则去掉首行。
    - 解析不到任何内容时返回空列表。
    """
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    sections: list[tuple[str, str]] = []
    has_subheading = False
    current_heading: Optional[str] = None
    parent_h2 = ""
    buffer: list[str] = []

    def _flush() -> None:
        if current_heading is None:
            return
        content = "\n".join(buffer).strip()
        if content:
            sections.append((current_heading, content))

    for line in text.split("\n"):
        match = _HEADING_RE.match(line.strip())
        if match:
            if current_heading is not None:
                _flush()
            has_subheading = True
            level = len(match.group(1))
            heading = match.group(2).strip()
            if level == 2:
                parent_h2 = heading
                current_heading = heading
            else:
                current_heading = f"{parent_h2} > {heading}" if parent_h2 else heading
            buffer = []
        elif current_heading is not None:
            buffer.append(line)
    if current_heading is not None:
        _flush()

    if has_subheading:
        return sections

    plain = text.strip()
    if not plain:
        return []
    first_line, _, rest = plain.partition("\n")
    if first_line.startswith("# "):
        plain = rest.strip()
        if not plain:
            return []
    elif first_line.startswith("#"):
        plain = plain  # 形如 "#标题" 但非标准一级标题，保留原样
    return [("", plain)]


def _split_sentences(paragraph: str) -> list[str]:
    """按句末标点切句，去掉空串；没有句末标点的一大段返回 [原段]。"""
    parts = [p.strip() for p in _SENTENCE_RE.split(paragraph) if p and p.strip()]
    return parts or [paragraph.strip()]


def _hard_split_words(text: str, max_tokens: int) -> list[str]:
    """单句仍超过 max_tokens 时按空白词硬切成多段。"""
    words = text.split()
    if not words:
        return []
    pieces: list[str] = []
    current: list[str] = []
    for word in words:
        candidate = " ".join(current + [word])
        if current and estimate_tokens(candidate) > max_tokens:
            pieces.append(" ".join(current))
            current = [word]
        else:
            current.append(word)
    if current:
        pieces.append(" ".join(current))
    return pieces


def _section_units(text: str, max_tokens: int) -> list[str]:
    """把一节正文拆成若干“装载单元”，每个单元的估算 token 数不超过 max_tokens。"""
    units: list[str] = []
    for paragraph in _BLANK_LINE_RE.split(text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if estimate_tokens(paragraph) <= max_tokens:
            units.append(paragraph)
            continue
        for sentence in _split_sentences(paragraph):
            if not sentence:
                continue
            if estimate_tokens(sentence) <= max_tokens:
                units.append(sentence)
            else:
                units.extend(_hard_split_words(sentence, max_tokens))
    return units


def _chunk_section(
    text: str, max_tokens: int = DEFAULT_MAX_TOKENS, overlap_tokens: int = DEFAULT_OVERLAP_TOKENS
) -> list[str]:
    """把一节正文按段落/句子贪心拼成不超过 max_tokens 的片段，相邻片段保留重叠。

    重叠取上一片段末尾完整句子（或段落），总估算 token 数不超过 overlap_tokens，
    且必须给新片段的下一个单元留出空间（重叠 + 下一单元 ≤ max_tokens）。
    当 overlap_tokens <= 0 或新单元本身已占满 max_tokens 时不保留重叠。
    """
    units = _section_units(text, max_tokens)
    if not units:
        return []

    chunks: list[str] = []
    current: list[str] = []
    current_tokens = 0
    index = 0
    total = len(units)

    while index < total:
        unit = units[index]
        unit_tokens = estimate_tokens(unit)

        if not current:
            current.append(unit)
            current_tokens = unit_tokens
            index += 1
            continue

        if current_tokens + unit_tokens <= max_tokens:
            current.append(unit)
            current_tokens += unit_tokens
            index += 1
            continue

        # 装不下下一个单元：先输出当前片段，再用尾部单元做重叠
        chunks.append("\n\n".join(current))
        overlap_units: list[str] = []
        overlap_total = 0
        if overlap_tokens > 0:
            for candidate in reversed(current):
                candidate_tokens = estimate_tokens(candidate)
                if (
                    overlap_total + candidate_tokens <= overlap_tokens
                    and overlap_total + candidate_tokens + unit_tokens <= max_tokens
                ):
                    overlap_units.insert(0, candidate)
                    overlap_total += candidate_tokens
                else:
                    break
        current = overlap_units
        current_tokens = overlap_total

    if current:
        chunks.append("\n\n".join(current))
    # 去掉因重叠导致的完全重复片段（极短章节可能触发）
    deduped: list[str] = []
    for piece in chunks:
        if not deduped or piece != deduped[-1]:
            deduped.append(piece)
    return deduped


def chunk_document(
    doc_id: str,
    body: str,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[Chunk]:
    """把一篇文档的正文切成片段列表。

    参数：
        doc_id: 文档主键，用于生成 chunk_id（`{doc_id}:{序号:03d}`）。
        body: Markdown 正文（不含 front matter）。
        max_tokens / overlap_tokens: 片段大小上限与相邻重叠的估算 token 数。
    返回按出现顺序排列的 Chunk 列表；正文为空时返回空列表。
    章节名写入 Chunk.section，片段正文为节内文本（不含标题前缀）。
    """
    if not body or not body.strip():
        return []
    if max_tokens <= 0:
        raise ValueError("max_tokens 必须为正整数")
    if overlap_tokens < 0:
        raise ValueError("overlap_tokens 不能为负数")
    if overlap_tokens >= max_tokens:
        raise ValueError("overlap_tokens 必须小于 max_tokens")

    chunks: list[Chunk] = []
    for heading, text in split_sections(body):
        for piece in _chunk_section(text, max_tokens=max_tokens, overlap_tokens=overlap_tokens):
            position = len(chunks)
            chunks.append(
                Chunk(
                    doc_id=doc_id,
                    chunk_id=f"{doc_id}:{position:03d}",
                    index=position,
                    section=heading,
                    text=piece,
                    tokens=estimate_tokens(piece),
                )
            )
    return chunks


def build_index_text(title: str, section: str, text: str) -> str:
    """拼出写入 chunks_fts.text 的索引文本（标题行 + 可选的 Section 行 + 正文）。"""
    lines: list[str] = []
    clean_title = (title or "").strip()
    clean_section = (section or "").strip()
    if clean_title:
        lines.append(clean_title)
    if clean_section:
        lines.append(f"Section: {clean_section}")
    header = "\n".join(lines)
    body = (text or "").strip()
    if header and body:
        return f"{header}\n\n{body}"
    return header or body


def parse_index_text(index_text: str) -> tuple[str, str, str]:
    """从 chunks_fts.text 还原 (title, section, body)，用于 documents 表缺记录时兜底。"""
    text = (index_text or "").replace("\r\n", "\n")
    if "\n\n" in text:
        header, body = text.split("\n\n", 1)
    else:
        header, body = "", text
    header_lines = [line.strip() for line in header.split("\n") if line.strip()]
    title = ""
    section = ""
    for line in header_lines:
        if line.startswith("Section: "):
            section = line[len("Section: "):].strip()
        elif not title:
            title = line
    if not header_lines:
        # 极短文本可能只有一行正文，没有单独标题
        return "", "", text.strip()
    return title, section, body.strip()
