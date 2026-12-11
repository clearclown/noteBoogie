"""朗読モード（narration）: 章本文をそのまま読み上げるためのテキスト整形。

解説モード（commentary）は台本LLMが章を「メンターの一人語り」に書き換えるが、
朗読モードは**本文を改変しない**。LLM を一切呼ばず、取り込み済みの Markdown を
TTS が読める平文に整え、TTS 1回分の長さに分割するだけ。PMVV の価値1
「原本と出典を確かめられる（AIの説明と本文を区別する）」に沿った、捏造の
入り込む余地が無い経路で、費用も TTS のみになる。

ここは純関数だけを置く（DB・podcast-creator・gRPC を import しない）ので、
単体テストで整形結果を厳密に固定できる。
"""

from __future__ import annotations

import os
import re

# TTS 1クリップあたりの最大文字数の既定値。Gemini/OpenAI 系 TTS の入力上限
# （OpenAI は 4096 字）より十分小さく、1クリップ失敗時の再生成コストも小さい。
DEFAULT_CHUNK_CHARS = 500

_CJK = re.compile(r"[　-ヿ㐀-鿿豈-﫿＀-￯]")
_FIGURE = re.compile(r"【図[:：]\s*(.*?)】", re.DOTALL)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_FOOTNOTE_REF = re.compile(r"\[\^[^\]]+\]")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_HTML_TAG = re.compile(r"</?[A-Za-z][^>]*>")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_HRULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_LIST_MARKER = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_BLOCKQUOTE = re.compile(r"^\s*>\s?")
_FENCE = re.compile(r"^\s*(```|~~~)")
_EMPHASIS = re.compile(r"(\*\*|__)(.+?)\1|(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")
_INLINE_CODE = re.compile(r"`([^`]*)`")
# 文末: 句点・感嘆・疑問の後ろに閉じ括弧が続くことがある（「…です。」）
_SENTENCE_END = re.compile(r"[。！？!?]+[」』）)】]*")
_TERMINAL = ("。", "！", "？", "!", "?", "」", "』", "）", ")")


def narration_chunk_chars() -> int:
    """SIDECAR_NARRATION_CHUNK_CHARS（既定500、下限80）。"""
    try:
        value = int(os.getenv("SIDECAR_NARRATION_CHUNK_CHARS", str(DEFAULT_CHUNK_CHARS)))
    except ValueError:
        value = DEFAULT_CHUNK_CHARS
    return max(80, value)


def narration_reads_figures() -> bool:
    """SIDECAR_NARRATION_FIGURES=0 で図キャプション（【図: …】）を読み飛ばす。"""
    return os.getenv("SIDECAR_NARRATION_FIGURES", "1").lower() in ("1", "true", "yes")


def _join_lines(lines: list[str]) -> str:
    """OCR 由来の段落内改行を連結する。和文同士は空白なし、それ以外は空白1つ。"""
    out = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if out and not (_CJK.search(out[-1]) or _CJK.search(line[0])):
            out += " "
        out += line
    return out


def _sentence(text: str) -> str:
    """見出し・表の行など、句点の無い断片を1文として読ませる。"""
    text = text.strip()
    if not text:
        return ""
    return text if text.endswith(_TERMINAL) else text + "。"


def _inline(text: str, read_figures: bool) -> str:
    text = _IMAGE.sub("", text)
    text = _FIGURE.sub(
        (lambda m: f"（図：{m.group(1).strip()}）" if m.group(1).strip() else "")
        if read_figures
        else "",
        text,
    )
    text = _LINK.sub(r"\1", text)
    text = _FOOTNOTE_REF.sub("", text)
    text = _HTML_TAG.sub("", text)
    text = _INLINE_CODE.sub(r"\1", text)
    text = _EMPHASIS.sub(lambda m: m.group(2) or m.group(3) or "", text)
    return re.sub(r"[ \t　]+", " ", text).strip()


def markdown_to_narration(markdown: str, *, read_figures: bool | None = None) -> list[str]:
    """章 Markdown を読み上げ用の段落リストへ変換する（本文の語は変えない）。

    - 見出しは句点を補って1段落として読む
    - 表は区切り行を捨て、各行のセルを「、」でつないで1文ずつ読む
    - 画像リンク・HTML・強調記号・リンクURL・脚注参照など読めない記号を除く
    - 【図: キャプション】は「（図：キャプション）」として読む（環境変数で無効化可）
    - 段落内の OCR 改行は連結する
    """
    if read_figures is None:
        read_figures = narration_reads_figures()

    text = _HTML_COMMENT.sub("", markdown or "")
    paragraphs: list[str] = []
    buffer: list[str] = []

    def flush() -> None:
        if buffer:
            joined = _inline(_join_lines(buffer), read_figures)
            if joined:
                paragraphs.append(joined)
            buffer.clear()

    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or _HRULE.match(line) or _FENCE.match(line):
            flush()
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            title = _sentence(_inline(heading.group(1), read_figures))
            if title:
                paragraphs.append(title)
            continue
        if line.lstrip().startswith("|"):
            flush()
            if _TABLE_SEP.match(line):
                continue
            cells = [_inline(c, read_figures) for c in line.strip().strip("|").split("|")]
            row = "、".join(c for c in cells if c)
            if row:
                paragraphs.append(_sentence(row))
            continue
        line = _BLOCKQUOTE.sub("", line)
        if _LIST_MARKER.match(line):
            # 箇条書きは項目ごとに区切って読む（前の項目と連結しない）
            flush()
            item = _sentence(_inline(_LIST_MARKER.sub("", line), read_figures))
            if item:
                paragraphs.append(item)
            continue
        buffer.append(line)
    flush()
    return paragraphs


def _split_long_sentence(sentence: str, max_chars: int) -> list[str]:
    """上限を超える1文は読点で、それでも長ければ文字数で切る。"""
    if len(sentence) <= max_chars:
        return [sentence]
    pieces: list[str] = []
    current = ""
    for part in re.split(r"(?<=[、，,])", sentence):
        while len(part) > max_chars:
            if current:
                pieces.append(current)
                current = ""
            pieces.append(part[:max_chars])
            part = part[max_chars:]
        if len(current) + len(part) > max_chars:
            pieces.append(current)
            current = part
        else:
            current += part
    if current:
        pieces.append(current)
    return [p for p in pieces if p.strip()]


def _sentences(paragraph: str) -> list[str]:
    sentences: list[str] = []
    start = 0
    for m in _SENTENCE_END.finditer(paragraph):
        if m.end() > start:
            sentences.append(paragraph[start : m.end()].strip())
            start = m.end()
    if start < len(paragraph):
        sentences.append(paragraph[start:].strip())
    return [s for s in sentences if s]


def split_for_tts(paragraphs: list[str], max_chars: int) -> list[str]:
    """段落を文単位に分け、TTS 1回分（max_chars 以下）に詰めて返す。

    短い段落（箇条書き・表の行・見出し）は改行でつないで同じクリップに詰める
    （1行1クリップにすると API 呼び出しが無駄に増える）。文の途中では切らない
    （1文が上限を超える場合のみ読点・文字数で切る）。
    """
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        separator = "\n"
        for sentence in _sentences(paragraph):
            for piece in _split_long_sentence(sentence, max_chars):
                joiner = separator if current else ""
                if current and len(current) + len(joiner) + len(piece) > max_chars:
                    chunks.append(current)
                    current = piece
                else:
                    current += joiner + piece
                separator = ""
    if current:
        chunks.append(current)
    return chunks


def strip_leading_heading(markdown: str) -> str:
    """章本文の先頭見出し行（章タイトル）を除く。タイトルは別途アナウンスする。"""
    lines = (markdown or "").splitlines()
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        if _HEADING.match(line):
            return "\n".join(lines[i + 1 :])
        break
    return markdown or ""


def build_narration_chunks(
    content: str, chapter_title: str = "", *, max_chars: int | None = None
) -> list[str]:
    """章タイトルのアナウンス + 本文の読み上げ単位を返す（空章は空リスト）。"""
    if max_chars is None:
        max_chars = narration_chunk_chars()
    body = content
    title = (chapter_title or "").strip()
    if title:
        body = strip_leading_heading(content)
    chunks = split_for_tts(markdown_to_narration(body), max_chars)
    if not chunks:
        return []
    if title:
        chunks.insert(0, _sentence(_inline(title, read_figures=False)))
    return chunks
