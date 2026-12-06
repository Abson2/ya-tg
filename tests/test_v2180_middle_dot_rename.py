"""v2.1.80 验收：段间单个 ·/* 的双段中文剧名整段替换。

真机事故（2026-12-07，与君初相识·恰似故人归 tmdb-136973）：
work_core_title 把 title_standard 里所有 · 删掉 → core=`与君初相识恰似故人归`；
但 A 库文件名是 `与君初相识·恰似故人归`（段间一个 ·）。
_core_variants 只生成「每字之间插·」和「无·」变体，没有「段间一个·」，
全部匹配失败 → 兜底只取第一个中文连续段 `与君初相识` → 只翻前半，
`·恰似故人归` 留在文件名里。

修复：兜底正则从「第一个中文连续段」扩为「开头中文段 + 段间单个 ·/* 连接的
后续中文段」，把整段片名替换掉；数字、点号、集数后缀（第N集）照旧保留，
严守「只换中文片名段」口径。
"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.file_naming import english_file_name, work_core_title  # noqa: E402

SUFFIX = ".2022.S01E26.第26集.2160p.WEB-DL.H.265.60fps.AAC.mp4"


def test_two_part_title_with_middle_dot_replaced_whole():
    """与君初相识·恰似故人归：两段片名整段替换，集数中文保留。"""
    src = "与君初相识·恰似故人归" + SUFFIX
    core, year = work_core_title("与君初相识恰似故人归 (2022) {tmdb-136973}")
    assert core == "与君初相识恰似故人归" and year == "2022"
    out = english_file_name(src, core, "The Blue Whisper")
    assert out == "The Blue Whisper" + SUFFIX, out
    assert "恰似故人归" not in out and "第26集" in out


def test_two_part_title_with_middle_star_replaced_whole():
    """段间 * 同样处理（老压制命名）。"""
    src = "与君初相识*恰似故人归" + SUFFIX
    out = english_file_name(src, "与君初相识恰似故人归", "The Blue Whisper")
    assert out == "The Blue Whisper" + SUFFIX, out


def test_jiuzhou_middle_dot():
    """九州·海上牧云记：同型，整段替换。"""
    src = "九州·海上牧云记.2017.S01E39.第39集.2160p.WEB-DL.mkv"
    out = english_file_name(src, "九州海上牧云记", "Tribes and Empires Storm of Prophecy")
    assert out == "Tribes and Empires Storm of Prophecy.2017.S01E39.第39集.2160p.WEB-DL.mkv", out
    assert "海上牧云记" not in out


def test_suffix_chinese_still_preserved():
    """飞虎神鹰.滨海版...：段间是点号不是 ·，只换片名，后缀中文保留。"""
    src = "飞虎神鹰.滨海版.2011.S01E42.第42集.1080p.mkv"
    out = english_file_name(src, "飞虎神鹰", "Flying tiger Condor")
    assert out == "Flying tiger Condor.滨海版.2011.S01E42.第42集.1080p.mkv", out


def test_legacy_every_char_dot_still_works():
    """回归：大·醉·侠（每字一个·）由现有变体覆盖，不能被新兜底破坏。"""
    out = english_file_name("大·醉·侠 (2002).mkv", "大醉侠", "The Drunk Hero")
    assert out == "The Drunk Hero (2002).mkv", out


def test_no_middle_dot_single_title_unchanged():
    """回归：单片名正常替换。"""
    out = english_file_name("大醉侠.2002.S01E01.第01集.mkv", "大醉侠", "The Drunk Hero")
    assert out == "The Drunk Hero.2002.S01E01.第01集.mkv", out
