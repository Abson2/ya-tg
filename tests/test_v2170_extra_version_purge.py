"""v2.1.70：A 库已不存在的多余文件清理 —— 判据、护栏与反证。

真机背景（2026-11-30）：仙逆 E166 在 B 库有两份（1.38GiB 新版 + 1.18GiB 旧版），
A 库只剩一份。三条清理路径全部绕过它：

  ① C 类按作品级判定（整部作品还在 A 库就整段不进）；
  ② A 类缺集判定只判「B 少」（B 库文件数 ≥ 台账行数时直接不判）；
  ③ 归档对账按 clean_state 走（旧版本在资源库里是空态）。

本版补两条独立清理。测试的重点**不是**「能不能删」，而是「什么情况下必须不删」，
所以每个判据都配了反证。
"""
import asyncio
import inspect
from types import SimpleNamespace

import pytest


# ---------------------------------------------------------------------------
# 假 API：只实现 _collect_b_listing 用到的 list_files
# ---------------------------------------------------------------------------
class _FakeApi:
    def __init__(self, tree: dict[str, list[dict]]):
        self.tree = tree
        self.deleted: list[list[str]] = []
        self.fail_on: set[str] = set()

    async def list_files(self, parent_id="", page=0, page_size=100):
        if parent_id in self.fail_on:
            raise RuntimeError("boom")
        if page > 0:
            return {"list": [], "total": 0}
        items = self.tree.get(parent_id, [])
        return {"list": [dict(i) for i in items], "total": len(items)}

    async def delete_files(self, ids):
        self.deleted.append(list(ids))
        return "TASK"


def _file(fid, name, size=1000):
    return {"fileId": fid, "resType": 1, "fileName": name, "fileSize": size}


def _dir(fid, name):
    return {"fileId": fid, "resType": 2, "fileName": name}


def _media(target_dir_id="BDIR"):
    return SimpleNamespace(target_dir_id=target_dir_id)


def _row(rid, mid, status, src, tgt, fname, tname=None):
    return SimpleNamespace(id=rid, media_id=mid, status=status,
                           source_file_id=src, target_file_id=tgt,
                           file_name=fname, target_name=tname or "")


# ===========================================================================
# 1. 拆分等价性：_candidates_from_items(_collect_b_listing()) 与拆分前逐字一致
# ===========================================================================
def _legacy_candidates(tree_items):
    """拆分前 `_b_file_candidates` 里那段构造逻辑的**原样复刻**，用来对拍。"""
    from app.mirror import _dir_name
    from app.utils import normalize_work_name
    candidates = {}
    for it in tree_items:
        if int(it.get("resType", 1) or 1) == 2:
            continue
        fid = str(it.get("fileId") or "")
        name = _dir_name(it)
        size = int(it.get("fileSize", 0) or 0)
        if fid:
            candidates[f"{normalize_work_name(name)}:{size}".rstrip(":")] = fid
            candidates[normalize_work_name(name)] = fid
    return candidates


def test_split_candidates_match_legacy_exactly():
    from app import mirror
    tree = {
        "BDIR": [_dir("S1", "Season 1"), _file("F0", "Movie.2020.mkv", 500)],
        "S1": [
            _file("F1", "Show.S01E01.mkv", 1000),
            _file("F2", "Show.S01E02.mkv", 1000),
            # 同名同 size 两份：字典会覆盖，但两个函数必须**以同样方式**覆盖，
            # 否则拆分就引入了行为变化（这正是不能拿 candidates 做全集的原因）
            _file("F3", "Show.S01E03.mkv", 1000),
            _file("F4", "Show.S01E03.mkv", 1000),
            _file("F5", "", 0),
        ],
    }
    api = _FakeApi(tree)
    items, verified = asyncio.run(mirror._collect_b_listing(api, _media()))
    assert verified is True
    assert mirror._candidates_from_items(items) == _legacy_candidates(items)
    # 原始条目不去重（两份 E03 都在，空文件名的 F5 也在——旧实现同样收它，
    # 因为它有 fileId），目录条目 `S1` 已剔除。这正是 candidates 做不到的事。
    assert len(items) == 6
    # 反证：字典确实丢了信息（两份 E03 只留一个），这是必须拆分的理由
    got = mirror._candidates_from_items(items)
    assert len({v for k, v in got.items() if k.count(":") == 1
                and "e03" in k.lower()}) == 1


def test_split_verified_semantics_unchanged():
    from app import mirror
    # 没有目标目录（一个目录都没列）→ verified False
    api = _FakeApi({})
    _, ok = asyncio.run(mirror._collect_b_listing(api, _media("")))
    assert ok is False
    # 列目录抛异常 → verified False，但不崩
    api2 = _FakeApi({"BDIR": [_file("F1", "a.mkv")]})
    api2.fail_on = {"BDIR"}
    items, ok2 = asyncio.run(mirror._collect_b_listing(api2, _media()))
    assert ok2 is False and items == []
    # 正常 → True
    api3 = _FakeApi({"BDIR": [_file("F1", "a.mkv")]})
    items3, ok3 = asyncio.run(mirror._collect_b_listing(api3, _media()))
    assert ok3 is True and len(items3) == 1


def test_b_file_candidates_is_pure_delegation():
    """反证：`_b_file_candidates` 不许再留一份自己的遍历实现。"""
    from app import mirror
    src = inspect.getsource(mirror._b_file_candidates)
    body = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    assert "_collect_b_listing" in body and "_candidates_from_items" in body
    for legacy in ("while stack", "truncated = True", "candidates["):
        assert legacy not in body, f"旧遍历实现又回来了：{legacy}"


# ===========================================================================
# 2. 清理二：B 库同集多版本
# ===========================================================================
def _e166_fixture():
    b_items = [
        _file("B-new-166", "Renegade Immortal.2023.S01E166.DDP 2.0.mkv", 1482000000),
        _file("B-old-166", "Renegade Immortal.2023.S01E166.AAC 2.0-ColorWEB.mp4", 1267000000),
        _file("B-new-165", "Renegade Immortal.2023.S01E165.DDP 2.0.mkv", 1482000000),
    ]
    rows = [
        _row(1, 200, "synced", "A-166", "B-new-166",
             "仙逆.2023.S01E166.DDP 2.0.mkv",
             "Renegade Immortal.2023.S01E166.DDP 2.0.mkv"),
        _row(2, 200, "synced", "A-165", "B-new-165",
             "仙逆.2023.S01E165.DDP 2.0.mkv",
             "Renegade Immortal.2023.S01E165.DDP 2.0.mkv"),
    ]
    return b_items, rows, {"A-166", "A-165"}


def test_extra_version_detects_old_copy():
    from app import mirror
    b_items, rows, a_ids = _e166_fixture()
    r = mirror._plan_extra_version_purge(b_items, rows, a_ids)
    assert r["files_total"] == 3 and r["extra"] == 1
    assert r["candidates"] == 1 and r["anomaly"] is False
    d = r["to_delete"][0]
    assert d["file_id"] == "B-old-166" and d["episode"] == 166
    assert d["keeper_file_id"] == "B-new-166"   # 留正主、删旧版


def test_extra_version_requires_live_keeper():
    """反证：台账记着一个 B 库已不存在的 fileId 时，绝不能删眼前这份。

    这正是「按台账一刀切」会删掉唯一副本的场景。
    """
    from app import mirror
    b_items, _, a_ids = _e166_fixture()
    rows = [_row(1, 200, "synced", "A-166", "B-ALREADY-GONE",
                 "仙逆.2023.S01E166.mkv", "Renegade Immortal.2023.S01E166.mkv")]
    r = mirror._plan_extra_version_purge(b_items, rows, a_ids)
    assert r["candidates"] == 0
    assert r["to_delete"] == []
    assert all("没有可用的正确版本" in u["reason"] for u in r["unresolved"])


def test_extra_version_ignores_source_gone_rows():
    """反证：A 源已删的行归「清理一」，不参与本判据，避免两套逻辑争抢同一行。"""
    from app import mirror
    b_items, _, _ = _e166_fixture()
    rows = [_row(1, 200, "synced", "A-DELETED", "B-new-166",
                 "仙逆.2023.S01E166.mkv", "Renegade Immortal.2023.S01E166.mkv")]
    r = mirror._plan_extra_version_purge(b_items, rows, {"A-166", "A-165"})
    assert r["candidates"] == 0


def test_extra_version_non_synced_keeper_not_trusted():
    from app import mirror
    b_items, _, a_ids = _e166_fixture()
    rows = [_row(1, 200, "pending", "A-166", "B-new-166",
                 "仙逆.2023.S01E166.mkv", "Renegade Immortal.2023.S01E166.mkv")]
    r = mirror._plan_extra_version_purge(b_items, rows, a_ids)
    assert r["candidates"] == 0


def test_extra_version_no_episode_goes_to_manual_list():
    from app import mirror
    b_items = [_file("B-x", "花絮合集.mkv", 100), _file("B-y", "Making Of.mkv", 100)]
    r = mirror._plan_extra_version_purge(b_items, [], set())
    assert r["candidates"] == 0 and r["no_ep"] == 2
    assert len(r["unresolved"]) == 2


def test_extra_version_anomaly_guard_blocks_mass_delete():
    """反证：多余文件占实存过半且数量大 → 整部跳过（更像列目录错或台账没回填）。"""
    from app import mirror
    b_items = [_file(f"B{i}", f"Show.S01E{i:02d}.mkv", 100) for i in range(1, 41)]
    r = mirror._plan_extra_version_purge(b_items, [], set())
    assert r["anomaly"] is True
    assert r["candidates"] == 0 and r["to_delete"] == []


def test_extra_version_respects_max_delete():
    from app import mirror
    b_items = []
    rows = []
    for i in range(1, 31):
        b_items.append(_file(f"B-keep-{i}", f"Show.S01E{i:02d}.DDP.mkv", 100))
        b_items.append(_file(f"B-old-{i}", f"Show.S01E{i:02d}.AAC.mp4", 90))
        rows.append(_row(i, 1, "synced", f"A{i}", f"B-keep-{i}",
                         f"Show.S01E{i:02d}.DDP.mkv"))
    r = mirror._plan_extra_version_purge(b_items, rows, {f"A{i}" for i in range(1, 31)},
                                         max_delete=5)
    assert r["candidates"] == 5 and r["truncated"] == 25


# ===========================================================================
# 3. 清理一：A 库源文件已删的台账行
# ===========================================================================
def test_source_gone_detects_rows():
    from app import mirror
    rows = [_row(i, 1, "synced", f"A{i}", f"B{i}", "x.mkv") for i in range(1, 11)]
    r = mirror._plan_source_gone_purge(rows, {f"A{i}" for i in range(1, 9)})
    assert r["checked"] == 10 and r["candidates"] == 2
    assert [c["row_id"] for c in r["to_delete"]] == [9, 10]


def test_source_gone_anomaly_guard():
    """反证：超过三成被判「源已删」→ 疑似 A 树枚举不全，一条都不删。"""
    from app import mirror
    rows = [_row(i, 1, "synced", f"A{i}", f"B{i}", "x.mkv") for i in range(1, 11)]
    r = mirror._plan_source_gone_purge(rows, {f"A{i}" for i in range(1, 6)})
    assert r["anomaly"] is True and r["candidates"] == 0
    assert "三成" in r["skipped_reason"]


def test_source_gone_ignores_non_synced_and_empty_target():
    from app import mirror
    rows = [
        _row(1, 1, "failed", "A9", "B9", "x"),
        _row(2, 1, "pending", "A9", "B9", "x"),
        _row(3, 1, "superseded", "A9", "B9", "x"),
        _row(4, 1, "synced", "A9", "", "x"),      # 无 B 句柄
        _row(5, 1, "synced", "", "B9", "x"),      # 无源 id
    ]
    r = mirror._plan_source_gone_purge(rows, set())
    assert r["candidates"] == 0


def test_source_gone_respects_max():
    from app import mirror
    # 20 行里 5 行源已删 = 25%，低于三成护栏，才轮到预算截断
    rows = [_row(i, 1, "synced", f"A{i}", f"B{i}", "x") for i in range(1, 21)]
    r = mirror._plan_source_gone_purge(rows, {f"A{i}" for i in range(1, 16)},
                                       max_delete=3)
    assert r["candidates"] == 3 and r["truncated"] == 2


# ===========================================================================
# 4. 开关默认值（v2.1.71 口径反转）
# ===========================================================================
def test_switches_default_on_in_full_mirror():
    """v2.1.70 曾默认 false（dry-run）；v2.1.71 真机确认完全镜像模式下
    B 比 A 多 0.5t（222 个旧版本孤儿），用户拍板「换版本即删旧文件」，
    两开关改默认 true——但仍受 mirror_mode=full + complete + anomaly 三闸约束。
    本测试跟随当前口径；历史背景保留在 docstring。"""
    from app import runtime_config
    for key in ("mirror_purge_extra_versions", "mirror_purge_source_gone"):
        assert key in runtime_config.DEFAULTS, f"{key} 未注册 → 页面改不了"
        assert runtime_config.DEFAULTS[key][1] == "true", f"{key} 默认应为 true（完全镜像自动回收）"
    for key in ("mirror_purge_extra_versions_max", "mirror_purge_source_gone_max"):
        assert key in runtime_config.DEFAULTS


def test_prepass_wires_both_plans_and_keeps_gates():
    from app import mirror
    body = inspect.getsource(mirror.reconcile_mappings_prepass)
    assert "_plan_extra_version_purge" in body
    assert "_plan_source_gone_purge" in body
    # 真删必须同时受 complete 与 mirror_mode 约束
    assert "_full_all" in body and "_extra_delete" in body and "_sg_delete" in body
    # A 类「只判 B 少」的既有口径不许被本版改掉（改了就是另一种行为变化）
    assert "b_file_count < len(synced_a_rows)" in body.replace(" ", "").replace(
        "b_file_count<len(synced_a_rows)", "b_file_count < len(synced_a_rows)")
