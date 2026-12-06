"""v2.1.71 验收：多版本清理护栏修正（配对成功率）+ 默认开真删。

真机背景（2026-11-30）：
  线上 v2.1.70，B 库 64.0985TiB vs A 库 63.6868TiB，多 0.5t。
  根因 = 222 个「B 有、台账无、resources 空态」的旧版本文件（仙逆 E166 双版本等）。
  v2.1.70 已内置 `_plan_extra_version_purge`，但两处让它清不动：
    ① 开关默认 false（只统计不删）；
    ② 护栏「extra>20 且占比>50% 整部跳过」把繁华落尽 66/100=66% 的真实多版本
       误判成列目录异常，永远清不掉（111.7GiB）。

本版修正：护栏改用「配对成功率>=80%」——extra 里能解析集号且每集都配到
「台账正主实存」的比例够高，就判定真实多版本（占比再高也清）；配不上才拦。
真机实测：218/222 能配对，繁华落尽 66 个、仙逆 83 个均可判，4 个无集号进人工清单。
"""
import inspect
from types import SimpleNamespace

import pytest


def _file(fid, name, size=1000):
    return {"fileId": fid, "resType": 1, "fileName": name, "fileSize": size}


def _row(rid, mid, status, src, tgt, fname, tname=None):
    return SimpleNamespace(id=rid, media_id=mid, status=status,
                           source_file_id=src, target_file_id=tgt,
                           file_name=fname, target_name=tname or "")


def _multi_work(extra_n: int, keep_n: int, *, size_old=90, size_new=100):
    """造一部作品：keep_n 集有台账正主，extra_n 集各多一份旧版本。"""
    from app.mirror import _plan_extra_version_purge
    b_items, rows, a_ids = [], [], set()
    for i in range(1, keep_n + 1):
        b_items.append(_file(f"K{i}", f"Show.S01E{i:02d}.DDP.mkv", size_new))
        b_items.append(_file(f"O{i}", f"Show.S01E{i:02d}.AAC.mp4", size_old))
        rows.append(_row(i, 1, "synced", f"A{i}", f"K{i}", f"Show.S01E{i:02d}.DDP.mkv"))
        a_ids.add(f"A{i}")
    # 额外的 extra 只加到前 extra_n 集（每集第三份），或扩到更多集号
    for i in range(1, extra_n + 1):
        b_items.append(_file(f"X{i}", f"Show.S01E{i:02d}.OLD.mkv", size_old - 10))
    return b_items, rows, a_ids


# ===========================================================================
# 1. 护栏修正：真实多版本（配对成功率高）哪怕占比过半也要清
# ===========================================================================
def test_fanhuajian_66_of_100_is_purgeable():
    """真机繁华落尽场景：66 个 extra / 100 文件 = 66%，但全部配对成功 → 必须可判。

    旧护栏（extra>20 且占比>50% 整部跳过）会误判 anomaly，永远清不掉 111.7GiB。
    """
    from app import mirror
    b_items, rows, a_ids = _multi_work(extra_n=32, keep_n=34)
    # 34 keep + 34 old + 32 extra = 100 文件，extra=32+34=66（两份都是台账外）
    r = mirror._plan_extra_version_purge(b_items, rows, a_ids, max_delete=100)
    assert r["anomaly"] is False, f"真实多版本被护栏误拦：{r['skipped_reason']}"
    assert r["pairing_rate"] >= 0.8
    assert r["extra_ratio"] > 0.5
    assert r["candidates"] > 0


def test_xianni_83_episodes_purgeable_in_one_round():
    """真机仙逆：83 个 extra / 252 文件 = 33%，max_delete=100 应一轮清完。"""
    from app import mirror
    b_items, rows, a_ids = _multi_work(extra_n=0, keep_n=84)
    # 84 keep + 84 old = 168 文件，extra=84
    r = mirror._plan_extra_version_purge(b_items, rows, a_ids, max_delete=100)
    assert r["extra"] == 84
    assert r["anomaly"] is False
    assert r["candidates"] == 84 and r["truncated"] == 0


def test_pairing_rate_recorded_for_observability():
    """新字段 pairing_rate / extra_ratio 必须落进结果，供 prepass 统计观测。"""
    from app import mirror
    b_items, rows, a_ids = _multi_work(extra_n=0, keep_n=5)
    r = mirror._plan_extra_version_purge(b_items, rows, a_ids)
    assert "pairing_rate" in r and "extra_ratio" in r
    assert r["pairing_rate"] == 1.0
    assert r["extra_ratio"] == 0.5


# ===========================================================================
# 2. 反证：配对成功率低（台账没回填 / 列目录异常）仍必须拦截
# ===========================================================================
def test_low_pairing_rate_still_blocked():
    """反证：40 个 extra 全部配不上正主（rows 空）→ 占比过半且成功率0 → 必须拦。"""
    from app import mirror
    b_items = [_file(f"B{i}", f"Show.S01E{i:02d}.mkv", 100) for i in range(1, 41)]
    r = mirror._plan_extra_version_purge(b_items, [], set())
    assert r["anomaly"] is True
    assert r["pairing_rate"] == 0.0
    assert r["candidates"] == 0 and r["to_delete"] == []


def test_high_ratio_low_pairing_blocked():
    """反证：extra 过半且只有少数配上（<80%）→ 仍拦，防止误删唯一副本。"""
    from app import mirror
    b_items, rows, a_ids = [], [], set()
    for i in range(1, 31):
        b_items.append(_file(f"K{i}", f"Show.S01E{i:02d}.DDP.mkv", 100))
        b_items.append(_file(f"O{i}", f"Show.S01E{i:02d}.AAC.mp4", 90))
        rows.append(_row(i, 1, "synced", f"A{i}", f"K{i}", f"Show.S01E{i:02d}.DDP.mkv"))
        a_ids.add(f"A{i}")
    # 只让 10/30 集配上（删掉其余 20 集的台账正主），成功率 33% < 80%
    rows = rows[:10]
    r = mirror._plan_extra_version_purge(b_items, rows, a_ids)
    assert r["anomaly"] is True
    assert r["pairing_rate"] < 0.8
    assert r["candidates"] == 0


def test_keeper_not_in_b_listing_blocks_pairing():
    """反证：台账正主 fileId 不在 B 实列 → 那条集配不上，不删眼前这份（防删唯一副本）。"""
    from app import mirror
    b_items = [_file("O1", "Show.S01E01.AAC.mp4", 90)]
    # 台账说正主是 K1，但 B 实列里只有 O1 —— K1 已不存在
    rows = [_row(1, 1, "synced", "A1", "K1", "Show.S01E01.DDP.mkv")]
    r = mirror._plan_extra_version_purge(b_items, rows, {"A1"})
    assert r["pairing_rate"] == 0.0
    assert r["candidates"] == 0


# ===========================================================================
# 3. 默认值：完全镜像模式下两道清理默认开（真删），仍受总闸约束
# ===========================================================================
def _defaults():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    return (root / "backend" / "app" / "runtime_config.py").read_text(encoding="utf-8")


def test_purge_switches_default_on():
    """v2.1.71 口径反转：两开关默认 true，max 从 20 提到 100。"""
    src = _defaults()
    assert '"mirror_purge_extra_versions": ("mirror_purge_extra_versions", "true")' in src
    assert '"mirror_purge_source_gone": ("mirror_purge_source_gone", "true")' in src
    assert '"mirror_purge_extra_versions_max": ("mirror_purge_extra_versions_max", "100")' in src


def test_delete_still_gated_by_full_and_complete():
    """默认开不等于裸删：真删仍需 full 模式 + complete 完整轮次两道总闸。"""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    src = (root / "backend" / "app" / "mirror.py").read_text(encoding="utf-8")
    assert "_xv_can_delete = bool(_extra_delete and complete and _full_all)" in src
    assert "_sg_do = bool(_sg_delete and complete and _full_all)" in src


def test_dry_run_still_available():
    """显式设 false 仍退回只统计不删（dry-run），给用户观察清单的退路。"""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    src = (root / "backend" / "app" / "mirror.py").read_text(encoding="utf-8")
    assert '_xv_stat["dry_run"] = not _xv_can_delete' in src
    assert '_sg_stat["dry_run"] = not _sg_do' in src


# ===========================================================================
# 4. 版本号锁
# ===========================================================================
def test_version_lock_v2171():
    from pathlib import Path
    import json
    root = Path(__file__).resolve().parents[1]
    main = (root / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert 'version="2.1.77"' in main
    assert '"version": "2.1.77"' in main
    app = (root / "frontend" / "src" / "App.vue").read_text(encoding="utf-8")
    assert "v2.1.77 · Asia/Shanghai" in app
    pkg = json.loads((root / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == "2.1.77"
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "当前版本：v2.1.77" in readme
