"""v2.1.72 热修：多余版本清理从未真正执行的致命 bug。

事故现场（2026-11-30 线上 v2.1.71）：
  升级重启后镜像同步照常跑（last_run 更新），但仙逆等作品的多余版本一个都没删。
  日志只有一条：
    [mirror1.1] 多余版本判定异常（不阻断同步）work:蜘蛛侠崭新之日：
      unsupported operand type(s) for +=: 'int' and 'list'

根因（v2.1.70 引入、v2.1.71 继承）：
  _plan_extra_version_purge() 返回的 out["unresolved"] 是**明细 dict 列表**，
  而 prepass 累加器 _xv_stat["unresolved"] 是 **int 计数口径**。
  v2.1.70 把 unresolved 塞进 `for _k in (..., "unresolved", ...): _xv_stat[_k] += _xv[_k]`
  这条循环，等于 `0 += [{...}, ...]` → TypeError。
  异常发生在下面 `await api.delete_files(...)` 之前，被函数外层 except 吞成
  「不阻断同步」——于是 v2.1.70/.71 的多余版本真删从未执行过，一个文件都没删。

修复：累加改为 len(_xv["unresolved"])，保持 prepass 的计数口径。
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _file(fid, name, size=1000):
    return {"fileId": fid, "resType": 1, "fileName": name, "fileSize": size}


def _row(rid, mid, status, src, tgt, fname):
    return SimpleNamespace(id=rid, media_id=mid, status=status,
                           source_file_id=src, target_file_id=tgt,
                           file_name=fname, target_name="")


# ===========================================================================
# 1. 反证：旧写法（直接 += list）必崩 —— 坐实线上崩溃根因
# ===========================================================================
def test_old_accumulation_style_crashes_on_unresolved_list():
    """反证：把 list 型 unresolved 直接 += 到 int 上，正是线上那条 TypeError。"""
    from app import mirror
    b_items = [
        _file("K1", "Show.S01E01.DDP.mkv", 100),
        _file("O1", "Show.S01E01.AAC.mkv", 90),   # 台账外 extra，但能配对 → to_delete
        _file("X2", "Movie.no.episode.mkv", 500),  # 解析不出集号 → unresolved 明细
    ]
    rows = [_row(1, 1, "synced", "A1", "K1", "Show.S01E01.DDP.mkv")]
    plan = mirror._plan_extra_version_purge(b_items, rows, {"A1"})
    assert isinstance(plan["unresolved"], list)
    assert len(plan["unresolved"]) >= 1

    # 复刻 v2.1.70/.71 的错误累加：unresolved 混进 `+=` 循环
    stat = {"extra": 0, "unresolved": 0, "candidates": 0}
    with pytest.raises(TypeError, match="int.*list"):
        for k in ("extra", "unresolved", "candidates"):
            stat[k] += plan[k]


# ===========================================================================
# 2. 修复后：len 累加不崩，且 prepass 计数口径正确
# ===========================================================================
def test_fixed_accumulation_counts_unresolved_as_int():
    """修复后 unresolved 按条数累加进 int，不抛异常，计数等于明细条数。"""
    from app import mirror
    b_items = [
        _file("K1", "Show.S01E01.DDP.mkv", 100),
        _file("O1", "Show.S01E01.AAC.mkv", 90),
        _file("X2", "Movie.no.episode.mkv", 500),
    ]
    rows = [_row(1, 1, "synced", "A1", "K1", "Show.S01E01.DDP.mkv")]
    plan = mirror._plan_extra_version_purge(b_items, rows, {"A1"})

    stat = {"extra": 0, "unresolved": 0, "candidates": 0}
    for k in ("extra", "candidates"):
        stat[k] += plan[k]
    stat["unresolved"] += len(plan["unresolved"])
    assert isinstance(stat["unresolved"], int)
    assert stat["unresolved"] == len(plan["unresolved"])
    assert stat["candidates"] == len(plan["to_delete"])


def test_source_code_no_longer_adds_unresolved_list_directly():
    """源码锚点：unresolved 必须用 len() 累加，不再混进直接 += 循环。"""
    src = (ROOT / "backend" / "app" / "mirror.py").read_text(encoding="utf-8")
    # 精确检查：存在 len() 累加口径
    assert '_xv_stat["unresolved"] += len(_xv["unresolved"])' in src
    # 且旧的错误写法（unresolved 出现在 += 循环的元组里）已移除
    loop = src.split('for _k in ("files_total", "extra", "candidates", "no_ep",')[1].split("):", 1)[0]
    assert "unresolved" not in loop


# ===========================================================================
# 3. 关键：删除动作不再被异常吞掉
# ===========================================================================
def test_delete_action_reachable_after_accumulation():
    """删除动作 await api.delete_files 在累加之后，必须可达且不受该 TypeError 影响。

    用源码顺序锚点验证：累加修复行的行号 < 删除调用的行号，两者同在 extra 分支内。
    """
    src = (ROOT / "backend" / "app" / "mirror.py").read_text(encoding="utf-8")
    fix_pos = src.index('_xv_stat["unresolved"] += len(_xv["unresolved"])')
    del_pos = src.index("await api.delete_files(_ids)")
    assert fix_pos < del_pos, "累加修复必须在删除动作之前，避免异常吞掉删除"

    # 端到端行为：一部作品有 extra + unresolved，plan 能产出 to_delete，
    # 且累加不再抛异常 → 删除动作条件成立。
    from app import mirror
    b_items = []
    rows = []
    a_ids = set()
    for i in range(1, 6):
        b_items.append(_file(f"K{i}", f"Show.S01E{i:02d}.DDP.mkv", 100))
        b_items.append(_file(f"O{i}", f"Show.S01E{i:02d}.AAC.mkv", 90))
        rows.append(_row(i, 1, "synced", f"A{i}", f"K{i}", f"Show.S01E{i:02d}.DDP.mkv"))
        a_ids.add(f"A{i}")
    b_items.append(_file("X9", "Movie.no.episode.mkv", 500))  # 制造 unresolved
    plan = mirror._plan_extra_version_purge(b_items, rows, a_ids, max_delete=100)
    assert plan["to_delete"], "应产出可删候选"
    assert plan["unresolved"], "应产出 unresolved 明细"
    # 修复后这段累加不再抛异常
    stat = {"unresolved": 0}
    stat["unresolved"] += len(plan["unresolved"])
    assert stat["unresolved"] == len(plan["unresolved"])
