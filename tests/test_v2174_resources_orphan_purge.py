"""v2.1.74：用「资源清单差集」全库定位多版本残留并安全清理。

真机问题（2026-11-30）：
  v2.1.71/.72/.73 的多余版本清理挂在主循环 probe_ids = all_medias[:50]（按 id 硬
  切片、无轮转），731 部作品里仙逆 id=200（第199位）、完美世界等后排作品永远扫不到
  → 清理从未触发。用户拍板改用「映射清单快速定位异常作品」：从 resources 台账外
  空态行反查作品，零盲扫、全库覆盖。

用户拍板的判据（三选一里选了「台账配对+实列确认」，最安全）：
  ① 纯 SQL 用 resources 台账外空态行（file_id 不在 mirror_files.target_file_id、
     clean_state=''）按 dir_chain_json[1]（作品根）关联 mirror_media.target_dir_id，
     全库定位候选作品；实测 502 行 / 15 部有台账作品（含仙逆 83）。
  ② 只对候选作品列 B 库二次确认，删除仍走 _plan_extra_version_purge 的正主实存+
     集号配对+anomaly 护栏，防 resources 记录滞后误删。
  ③ 无台账正主的历史孤儿（1279 行，如封神英雄榜）配不上正主，护栏拦，不碰。

关联路径勿改：dir_chain_json[1] = 作品根 = mirror_media.target_dir_id。
  parent_id 是季目录、share_dir_id 时而是季目录时而是作品根，都不稳定。
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
os.environ.setdefault("APP_SECRET", "t" * 40)
os.environ.setdefault("ADMIN_PASSWORD", "testpass")


@pytest.fixture
def env():
    from app.db import Base
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2174_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'b.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng, autoflush=False)
    yield S, eng, d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(autouse=True)
def _restore_hooks():
    from app import mirror
    saved_b = mirror._b_file_candidates
    saved_l = getattr(mirror, "_collect_b_listing", None)
    yield
    mirror._b_file_candidates = saved_b
    if saved_l is not None:
        mirror._collect_b_listing = saved_l


def _rule(db):
    from app.models import MirrorRule
    r = MirrorRule(name="m74", source_root_id="A-ROOT", target_root_id="B-ROOT",
                   interval_minutes=60, enabled=True, file_idle_seconds=0.5)
    db.add(r); db.commit(); db.refresh(r)
    return r


def _media(db, rule, wk, *, root_id, mid_src="A1", keeper_target="K1"):
    from app.models import MirrorMedia, MirrorFile
    m = MirrorMedia(rule_id=rule.id, work_key=wk, title_standard=wk,
                    source_dir_id="A-" + wk, target_dir_id=root_id, status="synced")
    db.add(m); db.flush()
    db.add(MirrorFile(media_id=m.id, rule_id=rule.id, identity=f"name:{wk}:E01",
                      source_file_id=mid_src, target_file_id=keeper_target,
                      file_name="Show.S01E01.DDP.mkv", target_name="Show.S01E01.DDP.mkv",
                      fingerprint="100:1", size=100, status="synced"))
    db.commit(); db.refresh(m)
    return m


def _add_keeper(db, media, *, src="A166", target="K166", name="Show.S01E166.DDP.mkv"):
    """给作品加一行 E166 的台账 synced 正主（B 库实列里对应 K166）。"""
    from app.models import MirrorFile
    db.add(MirrorFile(media_id=media.id, rule_id=media.rule_id,
                      identity=f"name:{media.work_key}:E166",
                      source_file_id=src, target_file_id=target,
                      file_name=name, target_name=name,
                      fingerprint="100:1", size=100, status="synced"))
    db.commit()


def _resource(db, fid, name, root_id, *, season_dir="S1", size=90, clean_state=""):
    from app.models import Resource
    chain = json.dumps([season_dir, root_id, "CAT", "ROOT"])
    db.add(Resource(file_id=fid, name=name, size=size, parent_id=season_dir,
                    dir_chain_json=chain, clean_state=clean_state,
                    share_dir_id=root_id))
    db.commit()


# ===========================================================================
# 1. 纯函数：resources 差集定位候选作品
# ===========================================================================
def test_candidates_located_by_dir_chain_root_not_parent(env):
    """台账外行按 dir_chain_json[1] 关联作品根，定位出候选作品（含后排 id）。"""
    from app import mirror
    S, eng, d = env
    db = S()
    rule = _rule(db)
    m = _media(db, rule, "仙逆", root_id="B-ROOT-XIANNI")
    # 台账外旧版本（E166 AAC），chain[1]=作品根
    _resource(db, "OLD166", "Show.S01E166.AAC.mp4", "B-ROOT-XIANNI", season_dir="SEASON1")
    cands = mirror._resources_orphan_candidates(db, rule)
    assert len(cands) == 1
    assert cands[0]["media"].id == m.id
    assert cands[0]["root_dir_id"] == "B-ROOT-XIANNI"
    assert cands[0]["orphan_files"][0]["file_id"] == "OLD166"


def test_no_ledger_orphan_excluded(env):
    """反证：作品根不在 mirror_media（整部没镜像的历史孤儿）不列为候选。"""
    from app import mirror
    S, eng, d = env
    db = S()
    rule = _rule(db)
    # 没有建 mirror_media，只放一条台账外 resources 行
    _resource(db, "ORPHAN", "Show.S01E01.mkv", "B-ROOT-NOLEDGER")
    cands = mirror._resources_orphan_candidates(db, rule)
    assert cands == [], "无台账正主的历史孤儿不应进入候选（护栏会拦）"


def test_archived_and_ledger_files_excluded(env):
    """归档行(cleaned)与台账内文件都不进候选。"""
    from app import mirror
    from app.models import Resource
    S, eng, d = env
    db = S()
    rule = _rule(db)
    _media(db, rule, "剧甲", root_id="B-ROOT-A")
    _resource(db, "ARCHIVED", "Show.S01E02.mkv", "B-ROOT-A", clean_state="cleaned")
    # 台账内文件 K1（已在 _media 建 MirrorFile.target_file_id=K1）
    _resource(db, "K1", "Show.S01E01.DDP.mkv", "B-ROOT-A")
    cands = mirror._resources_orphan_candidates(db, rule)
    assert cands == []


def test_sorted_by_orphan_count_and_limited(env):
    """残留多的作品优先，受 limit 限制。"""
    from app import mirror
    S, eng, d = env
    db = S()
    rule = _rule(db)
    m1 = _media(db, rule, "剧甲", root_id="B-ROOT-A")
    m2 = _media(db, rule, "剧乙", root_id="B-ROOT-B", mid_src="A2", keeper_target="K2")
    _resource(db, "A_OLD1", "A.S01E01.old.mkv", "B-ROOT-A")
    _resource(db, "B_OLD1", "B.S01E01.old.mkv", "B-ROOT-B")
    _resource(db, "B_OLD2", "B.S01E02.old.mkv", "B-ROOT-B")
    cands = mirror._resources_orphan_candidates(db, rule)
    assert [c["media"].id for c in cands] == [m2.id, m1.id]  # B 有2个残留排前
    assert len(mirror._resources_orphan_candidates(db, rule, limit=1)) == 1


# ===========================================================================
# 2. 端到端：候选作品列 B 库二次确认 + 配对删除
# ===========================================================================
def _with_listing(fn):
    from app.mirror import _candidates_from_items
    async def _items(api_, media):
        cands, ver = await fn(api_, media)
        items, seen = [], set()
        for k, fid in (cands or {}).items():
            if fid in seen:
                continue
            seen.add(fid)
            name, size = (k.rsplit(":", 1) if ":" in k else (k, "0"))
            if not str(size).isdigit():
                name, size = k, "0"
            items.append({"fileId": fid, "resType": 1,
                          "fileName": name, "fileSize": int(size)})
        return items, ver
    return _items


def _run_prepass(db, rule, api, *, nodes, works):
    from app import mirror, runtime_config
    runtime_config.set_many(db, {
        "mirror_prepass_enabled": "true", "mirror_prepass_max_media": "1",
        "mirror_mode": "full", "mirror_purge_extra_versions": "true",
        "mirror_purge_extra_versions_max": "100"})
    stats = {}
    asyncio.run(mirror.reconcile_mappings_prepass(db, rule, nodes, works, api,
                                                  stats, complete=True))
    return stats["prepass"]


def _a_tree(root_id, src_ids=("A1", "A166")):
    """A 树含 E01 + E166 两个源文件（对应台账两行 synced 正主）。"""
    files = [{"fileId": sid, "fileName": f"Show.S01E{e:03d}.DDP.mkv",
              "fileSize": 100, "utime": 1} for sid, e in zip(src_ids, (1, 166))]
    node = {"id": root_id, "name": root_id, "parent": "A-ROOT", "path": root_id,
            "files": files, "children": []}
    return {root_id: node}, [({"id": root_id, "name": root_id, "parent": "A-ROOT",
                               "path": root_id, "files": [], "children": []}, [])]


def test_end_to_end_deletes_only_confirmed_orphan(env):
    """候选作品 → 列 B 库确认正主实存 → 配对的旧版本被删，台账正主不动。"""
    from app import mirror
    S, eng, d = env
    db = S()
    rule = _rule(db)
    m = _media(db, rule, "仙逆", root_id="B-ROOT-XIANNI")
    _add_keeper(db, m)  # E166 有台账正主 K166
    _resource(db, "OLD166", "Show.S01E166.AAC.mp4", "B-ROOT-XIANNI")
    nodes, works = _a_tree("A-XIANNI")

    # B 库实列：台账正主 K1(E01) + 旧版本 OLD166(E166) + 一份 E166 正主 K166（让 E166 可配对）
    async def _bc(api_, media):
        return ({"Show.S01E01.DDP.mkv:100": "K1",
                 "Show.S01E166.DDP.mkv:100": "K166",
                 "Show.S01E166.AAC.mp4:90": "OLD166"}, True)
    mirror._b_file_candidates = _bc
    mirror._collect_b_listing = _with_listing(_bc)
    api = AsyncMock()
    api.delete_files = AsyncMock(return_value={"data": {"taskId": "t"}})

    pp = _run_prepass(db, rule, api, nodes=nodes, works=works)
    # v2.1.76：主循环 extra_version 段删除后会回写 resources 行（标 cleaned），
    # 资源清单段可能因候选已被清掉而 removed=0；两段任一删除都算达成。
    # 本测试本意是「配对的旧版本被删、正主不删」，合并两段统计同样覆盖。
    ro = pp["resources_orphan_purge"]
    xv = pp["extra_version"]
    api.delete_files.assert_awaited()
    deleted = [x for call in api.delete_files.await_args_list for x in (call.args[0] or [])]
    assert "OLD166" in deleted, f"配对的旧版本应被删，实际={deleted}"
    assert "K166" not in deleted, "台账正主不能被删"
    assert xv["removed"] + ro["removed"] >= 1, "两段合计至少删 1 个"


def test_no_live_keeper_blocks_delete(env):
    """反证：B 库实列里该集没有台账正主（正主不存在）→ 护栏拦，不删眼前这份。"""
    from app import mirror
    S, eng, d = env
    db = S()
    rule = _rule(db)
    _media(db, rule, "仙逆", root_id="B-ROOT-XIANNI")
    _resource(db, "OLD166", "Show.S01E166.AAC.mp4", "B-ROOT-XIANNI")
    nodes, works = _a_tree("A-XIANNI")

    async def _bc(api_, media):
        # E166 只有 OLD166，台账里 E166 没有正主（台账只有 E01 的 K1）
        return ({"Show.S01E01.DDP.mkv:100": "K1",
                 "Show.S01E166.AAC.mp4:90": "OLD166"}, True)
    mirror._b_file_candidates = _bc
    mirror._collect_b_listing = _with_listing(_bc)
    api = AsyncMock()
    api.delete_files = AsyncMock(return_value={"data": {"taskId": "t"}})

    pp = _run_prepass(db, rule, api, nodes=nodes, works=works)
    deleted = [x for call in api.delete_files.await_args_list for x in (call.args[0] or [])]
    assert "OLD166" not in deleted, "正主实存判据必须拦住，否则删掉唯一副本"
    assert pp["resources_orphan_purge"]["skipped_no_keeper"] >= 1


def test_dry_run_when_switch_off(env):
    """显式关开关 → 只统计候选不删（回到 dry-run）。"""
    from app import mirror, runtime_config
    S, eng, d = env
    db = S()
    rule = _rule(db)
    _media(db, rule, "仙逆", root_id="B-ROOT-XIANNI")
    _resource(db, "OLD166", "Show.S01E166.AAC.mp4", "B-ROOT-XIANNI")
    runtime_config.set_many(db, {"mirror_purge_extra_versions": "false"})
    nodes, works = _a_tree("A-XIANNI")
    stats = {}
    api = AsyncMock()
    api.delete_files = AsyncMock(return_value={"data": {"taskId": "t"}})
    asyncio.run(mirror.reconcile_mappings_prepass(db, rule, nodes, works, api,
                                                  stats, complete=True))
    ro = stats["prepass"]["resources_orphan_purge"]
    assert ro["candidate_works"] >= 1
    assert ro["dry_run"] is True
    assert ro["removed"] == 0
    api.delete_files.assert_not_awaited()


# ===========================================================================
# 3. 版本锁
# ===========================================================================
def test_version_lock_v2174():
    from pathlib import Path
    import json as _json
    root = Path(__file__).resolve().parents[1]
    main = (root / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert 'version="2.1.85"' in main
    assert '"version": "2.1.85"' in main
    app = (root / "frontend" / "src" / "App.vue").read_text(encoding="utf-8")
    assert "v2.1.85 · Asia/Shanghai" in app
    pkg = _json.loads((root / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == "2.1.85"
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "当前版本：v2.1.85" in readme
