"""オーディオブックを「1フォルダ・人間が読めるファイル名」でエクスポートする。

内部の保存形式（data/podcasts/episodes/<uuid>/audio/<uuid>.mp3）は API 配信の
契約（#1030 の相対パス解決）なので変えず、聴取・持ち出し用に整理したコピーを
作る:

    data/audiobooks/<本のタイトル>/
        00_コンサル頭のつくり方.mp3      ← ID3タグ（書名・章名・トラック番号）付き
        01_はじめに.mp3
        ...
        playlist.m3u8
        <本のタイトル>.m4b               ← --m4b 指定時: 章マーカー付きの1ファイル

Usage:
    uv run --env-file .env python scripts/export_audiobook.py \
        --audiobook audiobook:xxxx [--out data/audiobooks] [--link] [--m4b] \
        [--author 著者名]

--link はコピーの代わりにハードリンク（ディスク節約。同一ボリューム限定）。
       元ファイルを共有するため ID3 タグは書き込まない。
--m4b  は全章を1つの .m4b（AAC）にまとめ、章ごとのチャプターマーカーと書名・
       著者のメタデータを付ける。Apple Books などオーディオブック用プレイヤーで
       章送り・しおり・続きから再生がそのまま使える。ffmpeg / ffprobe が必要。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def safe_filename(title: str, max_len: int = 60) -> str:
    """ファイル名に使えない文字と柱由来の記号ノイズを除去する。"""
    cleaned = re.sub(r'[/\\:*?"<>|]', "", title)
    cleaned = re.sub(r"[|｜]\s*", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ・·.")
    return (cleaned or "無題")[:max_len]


@dataclass
class ExportedChapter:
    """書き出した1章（m4b の章マーカー生成に使う）。"""

    title: str
    path: Path


def ffmetadata_escape(value: str) -> str:
    """FFMETADATA1 の値エスケープ（= ; # \\ と改行）。"""
    value = re.sub(r"([=;#\\])", r"\\\1", value)
    return value.replace("\n", "\\\n")


def build_ffmetadata(
    book_title: str, chapters: list[tuple[str, int]], author: str | None = None
) -> str:
    """書名・著者と章マーカー（各章の長さ ms から開始/終了を積算）を返す。"""
    lines = [
        ";FFMETADATA1",
        f"title={ffmetadata_escape(book_title)}",
        f"album={ffmetadata_escape(book_title)}",
        "genre=Audiobook",
    ]
    if author:
        lines.append(f"artist={ffmetadata_escape(author)}")
        lines.append(f"album_artist={ffmetadata_escape(author)}")
    start = 0
    for title, duration_ms in chapters:
        end = start + max(0, int(duration_ms))
        lines += [
            "",
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={start}",
            f"END={end}",
            f"title={ffmetadata_escape(title)}",
        ]
        start = end
    return "\n".join(lines) + "\n"


def concat_list_line(path: Path) -> str:
    """ffmpeg concat demuxer の1行（シングルクォートを安全にエスケープ）。"""
    return "file '" + str(path.resolve()).replace("'", "'\\''") + "'"


def ffmpeg_available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def probe_duration_ms(path: Path) -> int:
    """ffprobe で音声の長さ（ミリ秒）を得る。"""
    out = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return int(round(float(out) * 1000))


def write_tagged_mp3(
    src: Path, dst: Path, *, book_title: str, chapter_title: str,
    track: int, total: int, author: str | None,
) -> None:
    """ストリームはコピーしたまま（再エンコードなし）ID3 タグだけ付けて書き出す。

    スマホの音楽アプリは曲順をファイル名ではなくタグ（アルバム・トラック番号）で
    並べるため、タグが無いと章順が崩れたり「不明なアルバム」に散らばる。
    """
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
        "-map", "0:a", "-c", "copy", "-map_metadata", "-1", "-id3v2_version", "3",
        "-metadata", f"title={chapter_title}",
        "-metadata", f"album={book_title}",
        "-metadata", f"track={track}/{total}",
        "-metadata", "genre=Audiobook",
    ]
    if author:
        cmd += ["-metadata", f"artist={author}", "-metadata", f"album_artist={author}"]
    subprocess.run(cmd + ["-f", "mp3", str(dst)], check=True)


def build_m4b(
    chapters: list[ExportedChapter], out_file: Path, *, book_title: str,
    author: str | None = None, bitrate: str = "64k",
) -> Path:
    """全章を1つの m4b（AAC + 章マーカー + 書名/著者）にまとめる。"""
    if not chapters:
        raise ValueError("m4b にまとめる章がありません")
    durations = [probe_duration_ms(c.path) for c in chapters]
    metadata = build_ffmetadata(
        book_title, [(c.title, d) for c, d in zip(chapters, durations)], author
    )
    with tempfile.TemporaryDirectory() as tmp:
        list_file = Path(tmp) / "concat.txt"
        list_file.write_text(
            "\n".join(concat_list_line(c.path) for c in chapters) + "\n", encoding="utf-8"
        )
        meta_file = Path(tmp) / "metadata.txt"
        meta_file.write_text(metadata, encoding="utf-8")
        tmp_out = Path(tmp) / "book.m4b"
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(list_file),
                "-i", str(meta_file),
                "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1",
                "-c:a", "aac", "-b:a", bitrate, "-movflags", "+faststart",
                "-f", "mp4", str(tmp_out),
            ],
            check=True,
        )
        out_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp_out), out_file)
    return out_file


async def export(
    audiobook_id: str,
    out_root: Path,
    link: bool,
    *,
    m4b: bool = False,
    author: str | None = None,
    tag: bool = True,
) -> Path:
    from open_notebook.config import PODCASTS_FOLDER
    from open_notebook.database.repository import repo_query

    rows = await repo_query(
        "SELECT name FROM audiobook WHERE type::string(id) = $ab", {"ab": audiobook_id}
    )
    if not rows:
        sys.exit(f"{audiobook_id} が見つかりません")
    raw_title = (rows[0].get("name") or "audiobook").strip()
    book_title = safe_filename(raw_title)

    chapters = await repo_query(
        "SELECT chapter_index, chapter_title, name, audio_file FROM episode "
        "WHERE type::string(audiobook) = $ab ORDER BY chapter_index",
        {"ab": audiobook_id},
    )
    if m4b and not ffmpeg_available():
        sys.exit("--m4b には ffmpeg と ffprobe が必要です")
    out_dir = out_root / book_title
    out_dir.mkdir(parents=True, exist_ok=True)

    can_tag = tag and not link and ffmpeg_available()
    if tag and not link and not can_tag:
        print("  ! ffmpeg が見つからないため ID3 タグなしでコピーします")

    playable = [
        ch for ch in chapters
        if ch.get("audio_file") and (Path(PODCASTS_FOLDER) / ch["audio_file"]).exists()
    ]
    exported: list[str] = []
    m4b_chapters: list[ExportedChapter] = []
    missing: list[str] = []
    for ch in chapters:
        index = ch.get("chapter_index") or 0
        label = ch.get("name") or ch.get("chapter_title") or f"第{index}章"
        audio_rel = ch.get("audio_file")
        if not audio_rel:
            missing.append(label)
            continue
        src = Path(PODCASTS_FOLDER) / audio_rel
        if not src.exists():
            print(f"  ! 音源が見つかりません: {src}")
            missing.append(label)
            continue
        name = f"{index:02d}_{safe_filename(ch.get('chapter_title') or f'第{index}章')}.mp3"
        dst = out_dir / name
        if dst.exists():
            dst.unlink()
        if link:
            os.link(src, dst)
        elif can_tag:
            write_tagged_mp3(
                src, dst, book_title=raw_title, chapter_title=label,
                track=len(exported) + 1, total=len(playable), author=author,
            )
        else:
            shutil.copy2(src, dst)
        exported.append(name)
        m4b_chapters.append(ExportedChapter(title=label, path=src))
        print(f"  {name}")

    # 再生順プレイリスト（VLC 等でそのまま連続再生できる）
    playlist = out_dir / "playlist.m3u8"
    playlist.write_text("#EXTM3U\n" + "\n".join(exported) + "\n", encoding="utf-8")

    print(f"\n{len(exported)}章を {out_dir}/ へ出力（未完了 {len(missing)}）")
    print(f"プレイリスト: {playlist}")
    if missing:
        print("  ! 音声の無い章があります（生成中・失敗）。オーディオブックタブの")
        print("    「未完了の章を再開」で生成し直してから再エクスポートしてください:")
        for label in missing:
            print(f"    - {label}")

    if m4b:
        if not m4b_chapters:
            sys.exit("m4b にまとめられる章がありません")
        m4b_path = build_m4b(
            m4b_chapters, out_dir / f"{book_title}.m4b", book_title=raw_title, author=author
        )
        print(f"m4b（章マーカー {len(m4b_chapters)}）: {m4b_path}")
    return out_dir


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--audiobook", required=True)
    ap.add_argument("--out", default="data/audiobooks")
    ap.add_argument("--link", action="store_true")
    ap.add_argument("--m4b", action="store_true", help="章マーカー付きの .m4b を1つ作る")
    ap.add_argument("--author", default=None, help="メタデータに入れる著者名")
    ap.add_argument("--no-tags", action="store_true", help="mp3 に ID3 タグを書かない")
    args = ap.parse_args()
    asyncio.run(
        export(
            args.audiobook, Path(args.out), args.link,
            m4b=args.m4b, author=args.author, tag=not args.no_tags,
        )
    )
