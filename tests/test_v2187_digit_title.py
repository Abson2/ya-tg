"""v2.1.87：纯数字片名（《12 12 12》）英文名兜底。

真机 2026-12-12：ya-tg 全库 787 部，仅《12 12 12 (2026) {tmdb-254630}》
english_title/english_source 双空、B 库文件名留中文。根因：TMDB en-US 官方名就是
纯数字、sanitize 要求含拉丁字母、pinyin_title 只认中文——三层全落空。
修法：新增 digit_words_title() 逐数字 token 转英文数词（12 12 12 → Twelve Twelve Twelve），
作为 _resolve_english_title 的最后一层零网络兜底。

反证：中文片名走拼音、含字母片名已是英文名，绝不进入数词转换；旧逻辑对纯数字必为空。
"""
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import mirror
from app.file_naming import (digit_words_title, english_file_name,
                             sanitize_english_title, work_core_title)

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "backend/app/file_naming.py").read_text(encoding="utf-8")
MIRROR_SRC = (ROOT / "backend/app/mirror.py").read_text(encoding="utf-8")


# ---------- 纯函数：数词转换 ----------

def test_digit_words_basic():
    assert digit_words_title("12 12 12") == "Twelve Twelve Twelve"
    assert digit_words_title("2026") == "Two Thousand Twenty-Six"
    assert digit_words_title("007") == "Seven"
    assert digit_words_title("1") == "One"


def test_digit_words_passes_sanitize():
    """数词结果必须能过英文名清洗（含拉丁字母），否则等于没翻译。"""
    eng = digit_words_title("12 12 12")
    assert eng and sanitize_english_title(eng) == eng


def test_digit_words_wont_touch_chinese():
    """中文片名交给拼音兜底，数词转换必须原样拒绝。"""
    assert digit_words_title("大醉侠") == ""
    assert digit_words_title("与君初相识恰似故人归") == ""


def test_digit_words_wont_touch_alphabetic():
    """已含拉丁字母的（本就是英文名/混合名）不进数词转换，避免误伤。"""
    assert digit_words_title("The Matrix") == ""
    assert digit_words_title("Battle 2026") == ""


def test_digit_words_mixed_junk_rejected():
    """纯数字片名里混进无法读的符号时拒绝，不瞎猜。"""
    assert digit_words_title("12 © 12") == ""


def test_counterproof_old_logic_returns_empty_for_digits():
    """反证：旧逻辑（sanitize + pinyin）对纯数字必为空——坐实这是真缺口。"""
    core, _ = work_core_title("12 12 12 (2026) {tmdb-254630}")
    assert core == "12 12 12"
    assert sanitize_english_title(core) == ""
    # pinyin_title 对纯数字：无中文 → 空
    from app.file_naming import pinyin_title
    assert pinyin_title(core) == ""
    # 新兜底补上
    assert digit_words_title(core) == "Twelve Twelve Twelve"


# ---------- 改名链路：数词名能真正替换文件名 ----------

def test_english_filename_replaces_digit_core():
    src = "12 12 12.2026.S01E02.第2集.2160p.WEB-DL.mkv"
    out = english_file_name(src, "12 12 12", "Twelve Twelve Twelve")
    assert out.startswith("Twelve Twelve Twelve.2026.S01E02.")
    assert out.endswith(".mkv")


# ---------- 端到端：_resolve_english_title 走 digits 分支 ----------

def test_resolve_english_title_falls_back_to_digits():
    """TMDB / AI 都无结果、拼音也不适用时，纯数字片名落到 digits。"""
    media = type("M", (), {
        "id": 999, "title_standard": "12 12 12 (2026) {tmdb-254630}",
        "media_type": "tv", "english_title": "", "english_source": "",
    })()
    db = type("D", (), {})()
    db.commit = lambda: None
    db.scalars = lambda stmt: type("R", (), {"all": lambda self: []})()
    db.scalar = lambda stmt: None

    async def no_result(coro, timeout, label):
        # 正确关闭传入的 coroutine，避免 RuntimeWarning
        if asyncio.iscoroutine(coro):
            coro.close()
        return ""

    async def run():
        with patch.object(mirror, "_bounded", new=no_result), \
             patch.object(mirror, "_persist_english_title_async", new=AsyncMock()) as persist:
            eng, source = await mirror._resolve_english_title(db, media)
        return eng, source, persist

    eng, source, persist = asyncio.run(run())
    assert eng == "Twelve Twelve Twelve"
    assert source == "digits"
    persist.assert_awaited_once()
    assert persist.await_args.args[2:] == ("Twelve Twelve Twelve", "digits")


# ---------- 源码级锁 ----------

def test_source_wires_digit_fallback():
    assert "digit_words_title" in MIRROR_SRC
    assert '"digits"' in MIRROR_SRC
    assert "from .file_naming import (digit_words_title" in MIRROR_SRC
    assert "_ONES = (" in SRC and "_SCALES =" in SRC
