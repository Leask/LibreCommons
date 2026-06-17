from __future__ import annotations

import os
import re
from dataclasses import dataclass


GITHUB_CHUNK_POLICY_ID = os.getenv(
    'GITHUB_CHUNK_POLICY_ID',
    'github_markdown_heading_pack_v1',
)


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


_LEGACY_CHUNK_SIZE = _int_env('GITHUB_DOCUMENT_CHUNK_SIZE', 4096)
GITHUB_DOCUMENT_CHUNK_TARGET_BYTES = max(
    256,
    _int_env('GITHUB_DOCUMENT_CHUNK_TARGET_BYTES', _LEGACY_CHUNK_SIZE),
)
GITHUB_DOCUMENT_CHUNK_MAX_BYTES = max(
    GITHUB_DOCUMENT_CHUNK_TARGET_BYTES,
    _int_env(
        'GITHUB_DOCUMENT_CHUNK_MAX_BYTES',
        GITHUB_DOCUMENT_CHUNK_TARGET_BYTES * 2,
    ),
)
GITHUB_DOCUMENT_CHUNK_OVERLAP_BLOCKS = max(
    0,
    _int_env(
        'GITHUB_DOCUMENT_CHUNK_OVERLAP_BLOCKS',
        _int_env('GITHUB_DOCUMENT_CHUNK_OVERLAP', 1),
    ),
)

_HEADING_RE = re.compile(r'^\s{0,3}#{1,6}\s+\S')
_FENCE_RE = re.compile(r'^\s*(```+|~~~+)')
_SENTENCE_END_RE = re.compile(r'[.!?。！？；;][)"\']*(?:\s+|$)|\n+')


@dataclass(frozen=True)
class GitHubMarkdownChunkResult:
    chunks: list[str]
    warnings: tuple[str, ...]


def count_utf8_bytes(value: str) -> int:
    return len(value.encode('utf-8'))


def chunk_github_markdown(
    markdown: str,
    *,
    target_bytes: int = GITHUB_DOCUMENT_CHUNK_TARGET_BYTES,
    max_bytes: int = GITHUB_DOCUMENT_CHUNK_MAX_BYTES,
    overlap_blocks: int = GITHUB_DOCUMENT_CHUNK_OVERLAP_BLOCKS,
) -> GitHubMarkdownChunkResult:
    target_bytes = max(1, int(target_bytes))
    max_bytes = max(target_bytes, int(max_bytes))
    overlap_blocks = max(0, int(overlap_blocks))
    warnings: list[str] = []
    text = _normalize_newlines(markdown).strip()
    if not text:
        return GitHubMarkdownChunkResult(chunks=[], warnings=())

    blocks = _markdown_blocks(text, warnings)
    split_blocks: list[str] = []
    for block in blocks:
        if count_utf8_bytes(block) <= max_bytes:
            split_blocks.append(block)
            continue
        _warn(
            warnings,
            'markdown block exceeded max bytes and was split by paragraphs',
        )
        split_blocks.extend(_split_oversized_block(block, max_bytes, warnings))

    chunks = _pack_blocks(
        split_blocks,
        target_bytes=target_bytes,
        max_bytes=max_bytes,
        overlap_blocks=overlap_blocks,
        warnings=warnings,
    )
    return GitHubMarkdownChunkResult(chunks=chunks, warnings=tuple(warnings))


def _normalize_newlines(value: str) -> str:
    return value.replace('\r\n', '\n').replace('\r', '\n')


def _warn(warnings: list[str], message: str) -> None:
    if message not in warnings:
        warnings.append(message)


def _markdown_blocks(text: str, warnings: list[str]) -> list[str]:
    lines = text.split('\n')
    blocks: list[str] = []
    current: list[str] = []
    in_fence = False
    saw_heading = False

    for line in lines:
        if _FENCE_RE.match(line):
            in_fence = not in_fence
        if not in_fence and _HEADING_RE.match(line):
            saw_heading = True
            if current:
                _append_block(blocks, '\n'.join(current))
            current = [line]
            continue
        current.append(line)

    if current:
        _append_block(blocks, '\n'.join(current))
    if not saw_heading:
        _warn(
            warnings,
            'markdown headings not found; chunked by paragraphs and sentences',
        )
    return blocks or [text]


def _append_block(blocks: list[str], value: str) -> None:
    stripped = value.strip()
    if stripped:
        blocks.append(stripped)


def _split_oversized_block(
    block: str,
    max_bytes: int,
    warnings: list[str],
) -> list[str]:
    parts: list[str] = []
    for paragraph in _split_paragraphs(block):
        if count_utf8_bytes(paragraph) <= max_bytes:
            parts.append(paragraph)
            continue
        _warn(
            warnings,
            'paragraph exceeded max bytes and was split by sentences',
        )
        parts.extend(_split_oversized_paragraph(paragraph, max_bytes, warnings))
    return parts


def _split_paragraphs(text: str) -> list[str]:
    return [
        paragraph.strip()
        for paragraph in re.split(r'\n\s*\n+', text)
        if paragraph.strip()
    ]


def _split_oversized_paragraph(
    paragraph: str,
    max_bytes: int,
    warnings: list[str],
) -> list[str]:
    sentences = _split_sentences(paragraph)
    parts: list[str] = []
    current: list[str] = []
    for sentence in sentences:
        if count_utf8_bytes(sentence) > max_bytes:
            if current:
                parts.append(' '.join(current).strip())
                current = []
            _warn(
                warnings,
                'sentence exceeded max bytes and was split by utf-8 bytes',
            )
            parts.extend(_split_by_utf8_bytes(sentence, max_bytes))
            continue
        candidate = ' '.join([*current, sentence]).strip()
        if current and count_utf8_bytes(candidate) > max_bytes:
            parts.append(' '.join(current).strip())
            current = [sentence]
        else:
            current.append(sentence)
    if current:
        parts.append(' '.join(current).strip())
    return parts


def _split_sentences(text: str) -> list[str]:
    sentences: list[str] = []
    start = 0
    for match in _SENTENCE_END_RE.finditer(text):
        end = match.end()
        sentence = text[start:end].strip()
        if sentence:
            sentences.append(sentence)
        start = end
    tail = text[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences or [text.strip()]


def _split_by_utf8_bytes(text: str, max_bytes: int) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    current_bytes = 0
    for char in text:
        char_bytes = count_utf8_bytes(char)
        if current and current_bytes + char_bytes > max_bytes:
            parts.append(''.join(current).strip())
            current = []
            current_bytes = 0
        current.append(char)
        current_bytes += char_bytes
    if current:
        parts.append(''.join(current).strip())
    return [part for part in parts if part]


def _pack_blocks(
    blocks: list[str],
    *,
    target_bytes: int,
    max_bytes: int,
    overlap_blocks: int,
    warnings: list[str],
) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []

    for block in blocks:
        if not current:
            current = [block]
            continue
        candidate = _join_blocks([*current, block])
        if count_utf8_bytes(candidate) <= target_bytes:
            current.append(block)
            continue
        chunks.append(_join_blocks(current))
        overlap = current[-overlap_blocks:] if overlap_blocks else []
        if overlap:
            overlap_candidate = _join_blocks([*overlap, block])
            if count_utf8_bytes(overlap_candidate) <= max_bytes:
                current = [*overlap, block]
                continue
            _warn(
                warnings,
                'chunk overlap skipped because it exceeded max bytes',
            )
        current = [block]

    if current:
        chunks.append(_join_blocks(current))
    return chunks


def _join_blocks(blocks: list[str]) -> str:
    return '\n\n'.join(block.strip() for block in blocks if block.strip())
