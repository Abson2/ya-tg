"""v2.1.78：新入库/剧集更新事件即时转追更推送（复用分享链接）。

验收口径：
  ① identified 新事件：开关 sc_update_window_push_enabled 仍 false 时也即时追更
  ② 追更复用已有分享链接，不新建分享，不占首推名额
  ③ 同批多条事件只推一次（按作品窗口合并）
  ④ prefer_backlog 存量排期优先：整条追更通道仍停用
  ⑤ 存量 open 窗口不被本改法扫到（防历史 6000+ 窗口群推）
  ⑥ 无有效链接：窗口 consumed，不建分享/任务
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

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
    d = tempfile.mkdtemp(prefix="v2178_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'd.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng, autoflush=False)
    yield S, eng
    shutil.rmtree(d, ignore_errors=True)


def _setup_work(db, wk="work:古乐风华录", *, with_link=True):
    from app.models import (Bot, Channel, Resource, SCLibraryVersion,
                            SCPublishTask, SCWorkCategory)
    db.add(Bot(id=1, name="b", token="t", enabled=True))
    db.add(Channel(id=1, name="c", bot_id=1, chat_id="-1001", enabled=True))
    res = Resource(file_id="f1", name="Show.S01E01.mkv", media_title="古乐风华录",
                   identify_status="identified", poster_path="/p.jpg",
                   media_type="tv", genres="[18]", size=100)
    db.add(res)
    db.flush()
    db.add(SCLibraryVersion(work_key=wk, version_no=1, media_type="tv",
                            fingerprint="fp1", resource_ids_json=f"[{res.id}]",
                            change_type="created"))
    db.add(SCWorkCategory(work_key=wk, category_key="genre:剧情",
                          media_type="tv", source="tmdb", confidence=1.0))
    if with_link:
        db.add(SCPublishTask(work_key=wk, kind="first", status="published",
                             share_url="https://www.guangyapan.com/s/x_key",
                             link_state="active"))
    db.commit()
    return res


def _add_identified_event(db, wk, resource_id, *, suffix=""):
    from app.models import ResourceEvent
    from app import events
    ev = events.emit_resource_event(
        db, event_type=events.RESOURCE_NEW, work_key=wk,
        resource_id=int(resource_id),
        payload={"media_type": "tv", "decoupled": True},
        fingerprint=suffix)
    db.commit()
    return ev


def _counts(db):
    from app.models import QueueItem, SCUpdateWindow, SCPublishTask
    return {
        "update_tasks": len(db.scalars(select(SCPublishTask).where(
            SCPublishTask.kind == "update")).all()),
        "first_tasks": len(db.scalars(select(SCPublishTask).where(
            SCPublishTask.kind == "first")).all()),
        "queues": len(db.scalars(select(QueueItem)).all()),
        "open_windows": len(db.scalars(select(SCUpdateWindow).where(
            SCUpdateWindow.status == "open")).all()),
        "consumed_windows": len(db.scalars(select(SCUpdateWindow).where(
            SCUpdateWindow.status == "consumed")).all()),
    }


def test_identified_event_live_pushes_without_window_switch(env):
    from app import share_center_v2 as sc2
    from app.models import QueueItem, SCPublishTask, SCUpdateWindow
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        res = _setup_work(db)
        _add_identified_event(db, "work:古乐风华录", res.id)

        out = sc2.merge_update_windows(db)
        assert out["events_merged"] == 1
        assert out["live_push"]["pushed"] == 1, out

        task = db.scalar(select(SCPublishTask).where(SCPublishTask.kind == "update"))
        assert task is not None
        assert task.share_url == "https://www.guangyapan.com/s/x_key"
        assert task.status == "submitted"
        assert task.link_state == "active"
        q = db.scalar(select(QueueItem).where(QueueItem.resource_id == res.id))
        assert q is not None and q.push_reason == "sc_v2"
        assert q.event_id == task.id and q.status == "pending"
        assert db.scalar(select(SCUpdateWindow).where(
            SCUpdateWindow.status == "open")) is None


def test_batch_events_only_one_push(env):
    from app import share_center_v2 as sc2
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        res = _setup_work(db)
        _add_identified_event(db, "work:古乐风华录", res.id, suffix="e17")
        _add_identified_event(db, "work:古乐风华录", res.id, suffix="e18")
        out = sc2.merge_update_windows(db)
        assert out["events_merged"] == 2
        assert out["live_push"]["pushed"] == 1, out
        assert _counts(db)["update_tasks"] == 1


def test_prefer_backlog_blocks_live_push(env):
    from app import runtime_config
    from app import share_center_v2 as sc2
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        runtime_config.set_many(db, {"sc_conflict_policy": "prefer_backlog"})
        res = _setup_work(db)
        _add_identified_event(db, "work:古乐风华录", res.id)
        out = sc2.merge_update_windows(db)
        assert out["events_merged"] == 1
        assert out.get("live_push") is None
        c = _counts(db)
        assert c["update_tasks"] == 0 and c["open_windows"] == 1


def test_existing_stock_window_not_touched(env):
    from datetime import timedelta
    from app import share_center_v2 as sc2
    from app.models import SCUpdateWindow
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        res = _setup_work(db)
        now = sc2.utcnow()
        old = SCUpdateWindow(work_key="work:存量作品", status="open",
                             window_start=now - timedelta(minutes=30),
                             window_end=now - timedelta(minutes=20),
                             event_keys_json='["identified|work:存量作品|1"]',
                             fingerprint="old")
        db.add(old)
        db.commit()
        old_id = int(old.id)

        _add_identified_event(db, "work:古乐风华录", res.id)
        sc2.merge_update_windows(db)

        assert db.get(SCUpdateWindow, old_id).status == "open"
        assert _counts(db)["update_tasks"] == 1


def test_no_reusable_link_skips_without_building(env):
    from app import share_center_v2 as sc2
    from app.models import SCPublishTask, SCUpdateWindow
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        res = _setup_work(db, with_link=False)
        _add_identified_event(db, "work:古乐风华录", res.id)
        out = sc2.merge_update_windows(db)
        assert out["live_push"]["skipped"] == 1
        assert _counts(db)["update_tasks"] == 0
        assert _counts(db)["first_tasks"] == 0
        assert db.scalar(select(SCUpdateWindow).where(
            SCUpdateWindow.status == "consumed")) is not None


def test_source_guard_live_dispatch_only_touched_keys():
    src = (ROOT / "backend/app/share_center_v2.py").read_text(encoding="utf-8")
    assert "if touched_keys and not update_push_suppressed(db):" in src
    assert "for wk in sorted(touched_keys):" in src
    assert "one = _dispatch_update_window(db, win)" in src
