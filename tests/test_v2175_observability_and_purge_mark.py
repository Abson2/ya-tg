"""v2.1.75：清理可观测性 + 删文件回写 resources 行。

真机问题（2026-11-30）：
  v2.1.74 升级后仙逆 218 个多余版本文件被真删（审计 files 26240→26022），但：
    ① root logger=WARNING，app.mirror effective=WARNING → `logger.info` 全被吞，
       docker logs 零条「多余版本已删」，用户以为没删；
    ② mirror_run 审计 detail 只写 media/new/done/unknown/renamed/pipeline，
       last_message 也不回显 removed → 删了没有任何项目内数字记录；
    ③ resources 台账外空态行（仙逆 83 行）不回写，下一轮又被
       `_resources_orphan_candidates` 当候选，每轮白列举。

三项修复：
  1. removed 写进 mirror_run 审计 detail 的 purge 段 + last_message 回显；
  2. 关键清理日志 logger.info → logger.warning（root=WARNING 下可见）；
  3. 删 B 库文件成功后，把对应 resources 空态行标 cleaned + 专门 reason
     'B库多余版本已删（资源清单定位）'，自动退出候选/页面，且不误触幽灵目录清理、
     不被 v2.1.66 归档复活误伤。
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

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def env():
    from app.db import Base
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2175_", dir="/tmp")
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
    r = MirrorRule(name="m75", source_root_id="A-ROOT", target_root_id="B-ROOT",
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
    from app.models import MirrorFile
    db.add(MirrorFile(media_id=media.id, rule_id=media.rule_id,
                      identity=f"name:{media.work_key}:E166",
                      source_file_id=src, target_file_id=target,
                      file_name=name, target_name=name,
                      fingerprint="100:1", size=100, status="synced"))
    db.commit()


def _resource(db, fid, name, root_id, *, season_dir="S1", size=90,
              clean_state="", clean_reason="", source_name=None):
    from app.models import Resource
    chain = json.dumps([season_dir, root_id, "CAT", "ROOT"])
    db.add(Resource(file_id=fid, name=name, size=size, parent_id=season_dir,
                    dir_chain_json=chain, clean_state=clean_state,
                    clean_reason=clean_reason, share_dir_id=root_id,
                    source_name=source_name))
    db.commit()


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


def _a_tree(root_id, src_ids=("A1", "A166")):
    files = [{"fileId": sid, "fileName": f"Show.S01E{e:03d}.DDP.mkv",
              "fileSize": 100, "utime": 1} for sid, e in zip(src_ids, (1, 166))]
    node = {"id": root_id, "name": root_id, "parent": "A-ROOT", "path": root_id,
            "files": files, "children": []}
    return {root_id: node}, [({"id": root_id, "name": root_id, "parent": "A-ROOT",
                               "path": root_id, "files": [], "children": []}, [])]


# ===========================================================================
# 1. 行为级：_mark_resources_purged 只标台账外空态行
# ===========================================================================
def test_mark_purged_only_orphan_empty_rows(env):
    """只标 clean_state='' 的目标 file_id；台账内/其他归档行/别的文件不动。"""
    from app import mirror
    from app.models import Resource
    S, eng, d = env
    db = S()
    # 目标空态行（应标）+ 另一个空态行（不该标）+ cleaned 行（不该重复标）
    db.add(Resource(file_id="OLD166", name="old", size=90, clean_state=""))
    db.add(Resource(file_id="OTHER", name="other", size=90, clean_state=""))
    db.add(Resource(file_id="ARCH", name="arch", size=90, clean_state="cleaned",
                    clean_reason="B库内容已移除"))
    db.commit()
    n = mirror._mark_resources_purged(db, ["OLD166", ""])
    assert n == 1, f"只应标 1 行，实际 {n}"
    db.expire_all()
    marked = db.execute(select(Resource).where(Resource.file_id == "OLD166")).scalar_one()
    assert marked.clean_state == "cleaned"
    assert marked.clean_reason == "B库多余版本已删（资源清单定位）"
    assert marked.cleaned_at is not None
    other = db.execute(select(Resource).where(Resource.file_id == "OTHER")).scalar_one()
    assert other.clean_state == ""
    arch = db.execute(select(Resource).where(Resource.file_id == "ARCH")).scalar_one()
    assert arch.clean_reason == "B库内容已移除"  # 原有归档 reason 不被覆盖


def test_mark_purged_empty_input_noop(env):
    from app import mirror
    S, eng, d = env
    db = S()
    assert mirror._mark_resources_purged(db, []) == 0
    assert mirror._mark_resources_purged(db, ["", None]) == 0


def test_marked_rows_exit_candidates(env):
    """反证核心：标 cleaned 后同一批文件不再被资源清单定位为候选。"""
    from app import mirror
    S, eng, d = env
    db = S()
    rule = _rule(db)
    m = _media(db, rule, "仙逆", root_id="B-ROOT-XIANNI")
    _resource(db, "OLD166", "Show.S01E166.AAC.mp4", "B-ROOT-XIANNI")
    assert len(mirror._resources_orphan_candidates(db, rule)) == 1
    mirror._mark_resources_purged(db, ["OLD166"])
    db.commit()
    assert mirror._resources_orphan_candidates(db, rule) == [], \
        "标记后不应再入选候选，否则每轮白列举"


def test_marked_reason_not_mistaken_for_ghost_dir(env):
    """反证：专门 reason 不匹配 'B库内容已%'，不会被幽灵目录清理当候选。"""
    from app import mirror
    from app.models import Resource
    S, eng, d = env
    db = S()
    _resource(db, "OLD166", "Show.S01E166.AAC.mp4", "B-ROOT-X", clean_state="cleaned",
              clean_reason="B库多余版本已删（资源清单定位）")
    # 幽灵目录清理的判据：clean_state=='cleaned' AND clean_reason like 'B库内容已%'
    hits = db.execute(select(Resource.file_id).where(
        Resource.clean_state == "cleaned",
        Resource.clean_reason.like("B库内容已%"))).all()
    assert hits == [], "多余版本标记不能被幽灵目录清理误判为待删空壳目录"


def test_marked_not_revived_by_v2166(env):
    """反证：v2.1.66 归档复活按 source_name 精确命中 A 库 live，已删文件不在 A 库。"""
    from app.main import _revive_archived_with_a_source
    from app.models import Resource
    S, eng, d = env
    db = S()
    rule = _rule(db)
    _media(db, rule, "仙逆", root_id="B-ROOT-X")  # A 库只有 E01 的 A1（live）
    # 被标 cleaned 的旧版本，source_name 是 E166 旧文件名（A 库没有）
    _resource(db, "OLD166", "Show.S01E166.AAC.mp4", "B-ROOT-X",
              clean_state="cleaned", clean_reason="B库多余版本已删（资源清单定位）",
              source_name="Show.S01E166.AAC.mp4")
    revived = _revive_archived_with_a_source(db)
    assert revived == [], "A 库无此源文件，不应被复活"


# ===========================================================================
# 2. 端到端：真删后回写 resources 行 + marked 统计
# ===========================================================================
def test_end_to_end_delete_marks_resources_rows(env):
    from app import mirror, runtime_config
    from app.models import Resource
    S, eng, d = env
    db = S()
    rule = _rule(db)
    m = _media(db, rule, "仙逆", root_id="B-ROOT-XIANNI")
    _add_keeper(db, m)
    _resource(db, "OLD166", "Show.S01E166.AAC.mp4", "B-ROOT-XIANNI")
    nodes, works = _a_tree("A-XIANNI")
    runtime_config.set_many(db, {
        "mirror_prepass_enabled": "true", "mirror_prepass_max_media": "1",
        "mirror_mode": "full", "mirror_purge_extra_versions": "true",
        "mirror_purge_extra_versions_max": "100"})
    async def _bc(api_, media):
        return ({"Show.S01E01.DDP.mkv:100": "K1",
                 "Show.S01E166.DDP.mkv:100": "K166",
                 "Show.S01E166.AAC.mp4:90": "OLD166"}, True)
    mirror._b_file_candidates = _bc
    mirror._collect_b_listing = _with_listing(_bc)
    api = AsyncMock()
    api.delete_files = AsyncMock(return_value={"data": {"taskId": "t"}})
    stats = {}
    asyncio.run(mirror.reconcile_mappings_prepass(db, rule, nodes, works, api,
                                                  stats, complete=True))
    pp = stats["prepass"]
    # 删除可能由主循环 extra_version 段先执行（它在资源清单段之前），
    # 也可能由资源清单段执行；两段都走 _mark_resources_purged。合并断言。
    total_removed = (pp["extra_version"]["removed"]
                     + pp["resources_orphan_purge"]["removed"])
    total_marked = (pp["extra_version"]["marked"]
                    + pp["resources_orphan_purge"]["marked"])
    assert total_removed >= 1, f"应有删除，实际 {pp}"
    assert total_marked >= 1, "删除后必须回写 resources 统计"
    db.expire_all()
    row = db.execute(select(Resource).where(Resource.file_id == "OLD166")).scalar_one()
    assert row.clean_state == "cleaned"
    assert row.clean_reason == "B库多余版本已删（资源清单定位）"


# ===========================================================================
# 3. 源码锚点：审计 detail / last_message / 日志级别
# ===========================================================================
def test_audit_detail_contains_purge():
    """mirror_run 审计 detail 必须含 purge 段与 removed 字段。"""
    src = (ROOT / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    seg = src[src.find('add_audit(db, "mirror_run"'):src.find('add_audit(db, "mirror_run"') + 1400]
    assert '"purge"' in seg, "审计 detail 缺少 purge 段"
    assert 'extra_removed' in seg
    assert 'resources_orphan_removed' in seg
    assert 'resources_marked' in seg


def test_last_message_echoes_removed():
    """last_message 必须回显已清理多余版本数。"""
    src = (ROOT / "backend" / "app" / "mirror.py").read_text(encoding="utf-8")
    assert "已清理多余版本" in src, "last_message 未回显 removed"


def test_delete_logs_are_warning():
    """两处删除日志都用 warning（root=WARNING 下可见），不再用 info。"""
    src = (ROOT / "backend" / "app" / "mirror.py").read_text(encoding="utf-8")
    warn_hits = src.count('logger.warning("[mirror1.1] 多余版本已删')
    assert warn_hits >= 2, f"应有两处 warning 删除日志，实际 {warn_hits}"
    assert 'logger.info("[mirror1.1] 多余版本已删' not in src, "仍有 info 级删除日志会被吞"


# ===========================================================================
# 4. 版本锁
# ===========================================================================
def test_version_lock_v2175():
    main = (ROOT / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert 'version="2.1.82"' in main
    assert '"version": "2.1.82"' in main
    app = (ROOT / "frontend" / "src" / "App.vue").read_text(encoding="utf-8")
    assert "v2.1.82 · Asia/Shanghai" in app
    pkg = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == "2.1.82"
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "当前版本：v2.1.82" in readme
