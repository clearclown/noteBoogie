"""Unit tests for scripts/export_audiobook.py."""

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from scripts.export_audiobook import (
    build_ffmetadata,
    concat_list_line,
    export,
    ffmetadata_escape,
    safe_filename,
)


class TestSafeFilename:
    def test_strips_forbidden_and_running_header_noise(self):
        assert safe_filename('第1部 | ケース面接入門編') == "第1部 ケース面接入門編"
        assert safe_filename('a/b\\c:d*e?f"g<h>i|j') == "abcdefghij"
        assert safe_filename("第7章 ·") == "第7章"

    def test_empty_falls_back(self):
        assert safe_filename("|| ・") == "無題"

    def test_length_cap(self):
        assert len(safe_filename("あ" * 100)) == 60


@pytest.mark.asyncio
async def test_export_writes_ordered_files_and_playlist(tmp_path, monkeypatch):
    podcasts = tmp_path / "podcasts"
    (podcasts / "episodes/e1/audio").mkdir(parents=True)
    (podcasts / "episodes/e1/audio/e1.mp3").write_bytes(b"mp3-1")
    (podcasts / "episodes/e2/audio").mkdir(parents=True)
    (podcasts / "episodes/e2/audio/e2.mp3").write_bytes(b"mp3-2")
    monkeypatch.setattr("open_notebook.config.PODCASTS_FOLDER", str(podcasts))

    async def fake_query(q, binds=None):
        if "FROM audiobook" in q:
            return [{"name": "テストの本"}]
        return [
            {"chapter_index": 0, "chapter_title": "序章", "audio_file": "episodes/e1/audio/e1.mp3"},
            {"chapter_index": 1, "chapter_title": "第1章 | 本論", "audio_file": "episodes/e2/audio/e2.mp3"},
            {"chapter_index": 2, "chapter_title": "生成中", "audio_file": None},
        ]

    monkeypatch.setattr("open_notebook.database.repository.repo_query", fake_query)

    out_dir = await export("audiobook:a", tmp_path / "audiobooks", link=False, tag=False)
    assert out_dir == tmp_path / "audiobooks/テストの本"
    names = sorted(p.name for p in out_dir.glob("*.mp3"))
    assert names == ["00_序章.mp3", "01_第1章 本論.mp3"]
    assert (out_dir / "00_序章.mp3").read_bytes() == b"mp3-1"

    playlist = (out_dir / "playlist.m3u8").read_text()
    assert playlist.splitlines() == ["#EXTM3U", "00_序章.mp3", "01_第1章 本論.mp3"]


@pytest.mark.asyncio
async def test_export_missing_audiobook_exits(monkeypatch):
    monkeypatch.setattr(
        "open_notebook.database.repository.repo_query", AsyncMock(return_value=[])
    )
    with pytest.raises(SystemExit):
        await export("audiobook:none", Path("/tmp"), link=False)


class TestFfmetadata:
    def test_escapes_special_characters(self):
        assert ffmetadata_escape("a=b;c#d\\e") == "a\\=b\\;c\\#d\\\\e"
        assert ffmetadata_escape("一\n二") == "一\\\n二"

    def test_chapters_are_contiguous_from_durations(self):
        meta = build_ffmetadata("本", [("序章", 1500), ("第1章 本論", 2000)], author="著者")
        lines = meta.splitlines()
        assert lines[0] == ";FFMETADATA1"
        assert "title=本" in lines and "artist=著者" in lines
        assert meta.count("[CHAPTER]") == 2
        assert "START=0\nEND=1500\ntitle=序章" in meta
        assert "START=1500\nEND=3500\ntitle=第1章 本論" in meta

    def test_concat_line_escapes_quotes(self, tmp_path):
        line = concat_list_line(tmp_path / "it's.mp3")
        assert line.startswith("file '") and line.endswith("it'\\''s.mp3'")


def _sine_mp3(path: Path, seconds: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "libmp3lame", str(path)],
        check=True,
    )


def _probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json",
         "-show_format", "-show_chapters", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return json.loads(out)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.asyncio
async def test_export_tags_mp3s_and_builds_m4b_with_chapters(tmp_path, monkeypatch):
    podcasts = tmp_path / "podcasts"
    _sine_mp3(podcasts / "episodes/e1/audio/e1.mp3", 1.0)
    _sine_mp3(podcasts / "episodes/e2/audio/e2.mp3", 2.0)
    monkeypatch.setattr("open_notebook.config.PODCASTS_FOLDER", str(podcasts))

    async def fake_query(q, binds=None):
        if "FROM audiobook" in q:
            return [{"name": "テストの本"}]
        return [
            {"chapter_index": 0, "chapter_title": "はじめに", "name": "序章 はじめに",
             "audio_file": "episodes/e1/audio/e1.mp3"},
            {"chapter_index": 1, "chapter_title": "本論", "name": "第1章 本論",
             "audio_file": "episodes/e2/audio/e2.mp3"},
            {"chapter_index": 2, "chapter_title": "未生成", "name": "第2章 未生成",
             "audio_file": None},
        ]

    monkeypatch.setattr("open_notebook.database.repository.repo_query", fake_query)

    out_dir = await export(
        "audiobook:a", tmp_path / "audiobooks", link=False, m4b=True, author="著者"
    )

    tags = _probe(out_dir / "01_本論.mp3")["format"]["tags"]
    assert tags["album"] == "テストの本"
    assert tags["title"] == "第1章 本論"
    assert tags["track"] == "2/2"
    assert tags["artist"] == "著者"

    book = _probe(out_dir / "テストの本.m4b")
    titles = [c["tags"]["title"] for c in book["chapters"]]
    assert titles == ["序章 はじめに", "第1章 本論"]
    assert book["format"]["tags"]["title"] == "テストの本"
    second = book["chapters"][1]
    assert abs(float(second["start_time"]) - 1.0) < 0.15
    assert abs(float(book["format"]["duration"]) - 3.0) < 0.3
