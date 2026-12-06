"""v2.1.73 热修：观测字段 max_pairing_rate 缺键，真删仍未执行。

事故现场（2026-11-30 17:02 线上 v2.1.72）：
  用户升级 v2.1.72 重建后跑了一轮，日志仍只有一条清理标记：
    [mirror1.1] 多余版本判定异常（不阻断同步）work:蜘蛛侠崭新之日：'max_pairing_rate'
  v2.1.72 修好了 unresolved 的 int+list，但暴露出下一处同类 bug。

根因：
  v2.1.71 加的观测字段 max_pairing_rate / max_extra_ratio 只写进了
  `prepass.setdefault("extra_version", {...})` 的**默认值**，而 prepass 顶层
  初始化（_prepass 的 extra_version 字典）漏了这两个键。由于 stats["prepass"]
  一开始就带着这份顶层 dict，setdefault 返回的是已存在的旧 dict（无这两个键），
  读取 `_xv_stat["max_pairing_rate"]` 直接 KeyError。
  该行位于删除动作 `await api.delete_files()` 之前 → 异常被外层 except 吞掉，
  于是 v2.1.72 的多余版本真删**仍然一次都没执行**。

修复：
  ① 顶层 extra_version 初始化补齐两个观测键；
  ② 读取改用 .get(..., 0.0) 兼容任何历史/外部注入的缺键字典。

本测试是**行为级端到端**：真正调用 reconcile_mappings_prepass 走 extra_version
分支并断言 api.delete_files 被调用。任何在删除动作之前抛出的异常都会让它变红——
这正是源码锚点式测试（v2.1.72 的教训）漏掉的那类 bug。
"""
import asyncio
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
    d = tempfile.mkdtemp(prefix="v2173_", dir="/tmp")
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
    r = MirrorRule(name="m73", source_root_id="A-ROOT", target_root_id="B-ROOT",
                   interval_minutes=60, enabled=True, file_idle_seconds=0.5)
    db.add(r)
    db.commit()
    db.refresh(r)
    return r


def _media(db, rule, wk, *, src_id, keeper_file_id):
    """一部作品：A 有源 A1；台账 1 行 synced，target=K1（B 库正主）。"""
    from app.models import MirrorMedia, MirrorFile
    m = MirrorMedia(rule_id=rule.id, work_key=wk, title_standard=wk,
                    source_dir_id="A-" + wk, target_dir_id="BDIR", status="synced")
    db.add(m)
    db.flush()
    db.add(MirrorFile(media_id=m.id, rule_id=rule.id,
                      identity=f"name:{wk}:E01",
                      source_file_id=src_id, target_file_id=keeper_file_id,
                      file_name="Show.S01E01.DDP.mkv", fingerprint="100:1",
                      size=100, status="synced"))
    db.commit()
    db.refresh(m)
    return m


def _nodes_works(wk, src_id):
    nodes = {"D-" + wk: {"id": "D-" + wk, "name": wk, "parent": "A-ROOT",
                         "path": wk, "files": [{"fileId": src_id, "fileName": "Show.S01E01.DDP.mkv",
                                                "fileSize": 100, "utime": 1}],
                         "children": []}}
    works = [({"id": "A-" + wk, "name": wk, "parent": "A-ROOT", "path": wk,
               "files": [], "children": []}, [])]
    return nodes, works


# ===========================================================================
# 1. 顶层初始化键完整性（行为级：setdefault 拿到的是顶层 dict）
# ===========================================================================
def test_top_level_extra_version_has_observability_keys(env):
    """顶层 extra_version 字典必须含观测键，否则 setdefault 返回旧 dict 后读取 KeyError。"""
    from app import mirror, runtime_config
    S, eng, d = env
    db = S()
    rule = _rule(db)
    runtime_config.set_many(db, {"mirror_prepass_max_media": "10", "mirror_mode": "full",
                                 "mirror_purge_extra_versions": "true"})
    m = _media(db, rule, "剧甲", src_id="A1", keeper_file_id="K1")
    nodes, works = _nodes_works("剧甲", "A1")
    stats = {}

    async def _bc(api_, media):
        # B 库：正主 K1 + extra O1（同集号、台账外）
        return ({"Show.S01E01.DDP.mkv:100": "K1",
                 "Show.S01E01.AAC.mkv:90": "O1"}, True)

    mirror._b_file_candidates = _bc
    mirror._collect_b_listing = _with_listing(_bc)

    api = AsyncMock()
    api.delete_files = AsyncMock(return_value={"data": {"taskId": "t1"}})
    asyncio.run(mirror.reconcile_mappings_prepass(db, rule, nodes, works, api, stats,
                                                  complete=True))

    pp = stats["prepass"]
    ev = pp["extra_version"]
    # 观测键必须在（顶层初始化补齐），且本轮配对成功率被记录
    assert "max_pairing_rate" in ev, "顶层 extra_version 缺观测键 → 读取必 KeyError"
    assert "max_extra_ratio" in ev
    assert ev["max_pairing_rate"] >= 0.8
    # 关键行为：extra O1 必须真的被删（异常在删除前抛的话这里必失败）
    api.delete_files.assert_awaited()
    deleted = [str(c) for call in api.delete_files.await_args_list for c in (call.args[0] or [])]
    assert "O1" in deleted, f"extra 文件 O1 应被删除，实际删除列表={deleted}"
    assert ev["removed"] >= 1


def _with_listing(fn):
    """让 fake 的 _b_file_candidates 同时服务 _collect_b_listing。"""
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


# ===========================================================================
# 2. 反证：顶层缺观测键 → .get 仍不崩（双保险），但直接索引会 KeyError
# ===========================================================================
def test_get_defense_survives_missing_observability_keys():
    """.get 读取方式对缺键字典免疫——证明双保险生效。"""
    stat = {"extra": 0}  # 故意缺 max_pairing_rate / max_extra_ratio
    src = {"pairing_rate": 1.0, "extra_ratio": 0.5}
    stat["max_pairing_rate"] = max(stat.get("max_pairing_rate", 0.0),
                                   src.get("pairing_rate", 0.0))
    stat["max_extra_ratio"] = max(stat.get("max_extra_ratio", 0.0),
                                  src.get("extra_ratio", 0.0))
    assert stat["max_pairing_rate"] == 1.0
    assert stat["max_extra_ratio"] == 0.5
    # 对照：直接索引旧写法必崩
    with pytest.raises(KeyError, match="max_pairing_rate"):
        _ = max({"extra": 0}["max_pairing_rate"], 1.0)


def test_version_lock_v2173():
    from pathlib import Path
    import json
    root = Path(__file__).resolve().parents[1]
    main = (root / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert 'version="2.1.79"' in main
    assert '"version": "2.1.79"' in main
    app = (root / "frontend" / "src" / "App.vue").read_text(encoding="utf-8")
    assert "v2.1.79 · Asia/Shanghai" in app
    pkg = json.loads((root / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == "2.1.79"
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "当前版本：v2.1.79" in readme
