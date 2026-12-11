"""朗読モード（sidecar/narration.py + podcast_runner の narration 経路）のテスト。

朗読は「本文を改変しない」ことが価値なので、整形で語が増減しないこと・
TTS 単位の分割が文の途中で切れないことを固定する。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from sidecar.narration import (
    build_narration_chunks,
    markdown_to_narration,
    narration_chunk_chars,
    narration_reads_figures,
    split_for_tts,
    strip_leading_heading,
)

CHAPTER = """# 第1章 はじめに

<!-- page 3 -->
本書は、忙しい人のための
本である。**重要**なのは「続けること」だ。

## 1-1 背景
- 項目A
- 項目B
![図](images/a.png)
【図: 売上の推移を示すグラフ】

| 年 | 売上 |
|---|---|
| 2020 | 100 |

---
See [the docs](http://example.com) for details[^1].
"""


class TestMarkdownToNarration:
    def test_keeps_words_and_drops_markup(self):
        paragraphs = markdown_to_narration(CHAPTER, read_figures=True)
        assert paragraphs == [
            "第1章 はじめに。",
            "本書は、忙しい人のための本である。重要なのは「続けること」だ。",
            "1-1 背景。",
            "項目A。",
            "項目B。",
            "（図：売上の推移を示すグラフ）",
            "年、売上。",
            "2020、100。",
            "See the docs for details.",
        ]

    def test_joins_ocr_line_breaks_without_spaces_in_japanese(self):
        assert markdown_to_narration("吾輩は\n猫である。") == ["吾輩は猫である。"]
        assert markdown_to_narration("hello\nworld") == ["hello world"]

    def test_figures_can_be_skipped(self):
        paragraphs = markdown_to_narration("前文。【図: グラフ】後文。", read_figures=False)
        assert paragraphs == ["前文。後文。"]

    def test_figure_flag_from_env(self, monkeypatch):
        monkeypatch.delenv("SIDECAR_NARRATION_FIGURES", raising=False)
        assert narration_reads_figures() is True
        monkeypatch.setenv("SIDECAR_NARRATION_FIGURES", "0")
        assert narration_reads_figures() is False

    def test_empty_and_markup_only_input(self):
        assert markdown_to_narration("") == []
        assert markdown_to_narration("---\n\n<!-- x -->\n![a](b.png)\n") == []


class TestSplitForTts:
    def test_never_cuts_inside_a_sentence_when_it_fits(self):
        chunks = split_for_tts(["一文目です。二文目です。三文目です。"], max_chars=10)
        assert chunks == ["一文目です。", "二文目です。", "三文目です。"]
        assert "".join(chunks) == "一文目です。二文目です。三文目です。"

    def test_packs_short_paragraphs_with_newlines(self):
        chunks = split_for_tts(["項目A。", "項目B。", "項目C。"], max_chars=100)
        assert chunks == ["項目A。\n項目B。\n項目C。"]

    def test_long_sentence_splits_on_commas_then_hard(self):
        sentence = "あ" * 30 + "、" + "い" * 30 + "。"
        chunks = split_for_tts([sentence], max_chars=40)
        assert all(len(c) <= 40 for c in chunks)
        assert "".join(chunks) == sentence

        unbroken = "う" * 95
        chunks = split_for_tts([unbroken], max_chars=40)
        assert [len(c) for c in chunks] == [40, 40, 15]
        assert "".join(chunks) == unbroken

    def test_keeps_closing_brackets_with_their_sentence(self):
        chunks = split_for_tts(["彼は「行く。」と言った。本当!?"], max_chars=8)
        assert chunks[0] == "彼は「行く。」"

    def test_chunk_size_env(self, monkeypatch):
        monkeypatch.delenv("SIDECAR_NARRATION_CHUNK_CHARS", raising=False)
        assert narration_chunk_chars() == 500
        monkeypatch.setenv("SIDECAR_NARRATION_CHUNK_CHARS", "10")
        assert narration_chunk_chars() == 80  # 下限
        monkeypatch.setenv("SIDECAR_NARRATION_CHUNK_CHARS", "abc")
        assert narration_chunk_chars() == 500


class TestBuildNarrationChunks:
    def test_announces_title_once_and_drops_the_heading_line(self):
        chunks = build_narration_chunks(CHAPTER, "第1章 はじめに", max_chars=500)
        assert chunks[0] == "第1章 はじめに。"
        assert sum(c.count("はじめに") for c in chunks) == 1

    def test_without_title_reads_the_heading(self):
        chunks = build_narration_chunks("# 序\n\n本文。", "", max_chars=500)
        assert chunks == ["序。\n本文。"]

    def test_empty_chapter_yields_nothing(self):
        assert build_narration_chunks("# 見出しだけ\n", "見出しだけ") == []

    def test_strip_leading_heading_only_strips_the_first_heading(self):
        assert strip_leading_heading("\n# A\n本文\n## B") == "本文\n## B"
        assert strip_leading_heading("本文\n# A") == "本文\n# A"


# ---------------------------------------------------------------------------
# podcast_runner: narration routing / robustness
# ---------------------------------------------------------------------------


def test_normalize_mode():
    from sidecar.podcast_runner import normalize_mode

    assert normalize_mode("") == "commentary"
    assert normalize_mode(None) == "commentary"
    assert normalize_mode(" Narration ") == "narration"
    with pytest.raises(ValueError):
        normalize_mode("summary")


def test_reset_clips_dir_removes_stale_clips(tmp_path):
    from sidecar.podcast_runner import reset_clips_dir

    clips = tmp_path / "clips"
    clips.mkdir()
    for i in range(3):
        (clips / f"{i:04d}.mp3").write_bytes(b"x")
    reset_clips_dir(tmp_path)
    assert list(clips.glob("*.mp3")) == []
    reset_clips_dir(tmp_path / "missing")  # no-op


def test_require_audio_file(tmp_path):
    from sidecar.podcast_runner import require_audio_file

    real = tmp_path / "a.mp3"
    real.write_bytes(b"x")
    require_audio_file({"final_output_file_path": real})
    for bad in (None, {}, {"final_output_file_path": "ERROR: No audio segment data"},
                {"final_output_file_path": tmp_path / "missing.mp3"}):
        with pytest.raises(ValueError):
            require_audio_file(bad)


@pytest.mark.asyncio
async def test_create_narration_reads_text_verbatim_with_first_speaker(monkeypatch, tmp_path):
    from sidecar import podcast_runner as pr

    profile = SimpleNamespace(speakers=[SimpleNamespace(name="Narrator")])
    monkeypatch.setattr(
        "podcast_creator.speakers.load_speaker_config", lambda name: profile
    )
    audio_graph = MagicMock()
    audio_graph.ainvoke = AsyncMock(
        return_value={"final_output_file_path": tmp_path / "out.mp3", "transcript": []}
    )
    monkeypatch.setattr(pr, "_audio_graph", audio_graph)
    monkeypatch.setenv("SIDECAR_NARRATION_CHUNK_CHARS", "500")

    await pr.create_narration(
        content=CHAPTER,
        chapter_title="第1章 はじめに",
        episode_name="e1",
        output_dir=str(tmp_path / "ep"),
        speaker_config="sp",
    )
    state = audio_graph.ainvoke.await_args.args[0]
    lines = [d.dialogue for d in state["transcript"]]
    assert lines[0] == "第1章 はじめに。"
    assert {d.speaker for d in state["transcript"]} == {"Narrator"}
    assert "重要なのは「続けること」だ。" in "".join(lines)
    assert state["outline"] is None


@pytest.mark.asyncio
async def test_create_narration_rejects_empty_chapter(monkeypatch, tmp_path):
    from sidecar import podcast_runner as pr

    monkeypatch.setattr(pr, "_audio_graph", MagicMock())
    with pytest.raises(ValueError, match="本文がありません"):
        await pr.create_narration(
            content="# 空\n", chapter_title="空", episode_name="e",
            output_dir=str(tmp_path), speaker_config="sp",
        )


@pytest.mark.asyncio
async def test_run_create_podcast_routes_narration_without_llm(monkeypatch, tmp_path):
    from sidecar import podcast_runner as pr

    out = tmp_path / "ep"
    (out / "clips").mkdir(parents=True)
    (out / "clips" / "0099.mp3").write_bytes(b"stale")
    final = out / "audio" / "e.mp3"
    final.parent.mkdir(parents=True)
    final.write_bytes(b"mp3")

    monkeypatch.setattr(pr, "_configure_podcast_creator", AsyncMock())
    single = AsyncMock()
    monkeypatch.setattr(pr, "create_podcast_single_pass", single)
    narration = AsyncMock(
        return_value={
            "final_output_file_path": final,
            "transcript": [SimpleNamespace(speaker="N", dialogue="x")],
        }
    )
    monkeypatch.setattr(pr, "create_narration", narration)

    result = await pr.run_create_podcast(
        content="本文。", briefing="", episode_name="e", output_dir=str(out),
        speaker_config="sp", episode_profile="ep", mode="narration",
        chapter_title="第1章",
    )
    single.assert_not_awaited()
    assert narration.await_args is not None
    assert narration.await_args.kwargs["chapter_title"] == "第1章"
    assert result.final_output_file_path == str(final)
    assert result.outline is None
    assert not (out / "clips" / "0099.mp3").exists(), "stale clips are cleared"


@pytest.mark.asyncio
async def test_run_create_podcast_rejects_unknown_mode(monkeypatch, tmp_path):
    from sidecar import podcast_runner as pr

    monkeypatch.setattr(pr, "_configure_podcast_creator", AsyncMock())
    with pytest.raises(ValueError):
        await pr.run_create_podcast(
            content="c", briefing="b", episode_name="e", output_dir=str(tmp_path),
            speaker_config="s", episode_profile="p", mode="bogus",
        )


@pytest.mark.asyncio
async def test_commentary_error_path_is_not_saved_as_audio(monkeypatch, tmp_path):
    from sidecar import podcast_runner as pr

    monkeypatch.setattr(pr, "_configure_podcast_creator", AsyncMock())
    monkeypatch.setattr(
        pr,
        "create_podcast_single_pass",
        AsyncMock(return_value={"final_output_file_path": "ERROR: No audio segment data"}),
    )
    monkeypatch.delenv("SIDECAR_SINGLE_PASS", raising=False)
    with pytest.raises(ValueError, match="生成されませんでした"):
        await pr.run_create_podcast(
            content="c", briefing="b", episode_name="e", output_dir=str(tmp_path),
            speaker_config="s", episode_profile="p",
        )


def test_proto_carries_mode_and_chapter_title():
    import sys

    gen = Path(__file__).resolve().parent.parent / "sidecar" / "gen"
    if str(gen) not in sys.path:
        sys.path.insert(0, str(gen))
    podcast_pb2 = pytest.importorskip("podcast_pb2")
    req = podcast_pb2.CreatePodcastRequest(mode="narration", chapter_title="第1章")
    assert req.mode == "narration"
    assert req.chapter_title == "第1章"
