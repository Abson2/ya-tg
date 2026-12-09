"""v2.1.76 更新窗口到期消费验收：补集/追更信号不再停在 open 窗口。

真机事故（2026-12-01，两京十五日）：identified 事件经 merge_update_windows
合并成 SCUpdateWindow 后就把事件 consumed，但没有任何代码把窗口转成推送任务，
全库 6235 个窗口全部 status=open——补集有记录、无推送。

本文件验收：
  ① 默认开关关闭时不推（防升级瞬间群推）
  ② 到期窗口 + 开开关 → 建 update 任务 + 队列项（复用首推链接）
  ③ 未到期的窗口不处理
  ④ 每轮限量（batch）
  ⑤ 纯 removed 窗口只标 consumed 不推送
  ⑥ 无代表资源/无链接跳过并 consumed
  ⑦ 重复消费幂等（consumed 后不再建）
  ⑧ 版本锁 2.1.76
"""
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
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
    d = tempfile.mkdtemp(prefix="v2176_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'd.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng, autoflush=False)
    yield S, eng
    shutil.rmtree(d, ignore_errors=True)


def _setup_work(db, wk="work:两京十五日", *, with_link=True, with_rep=True):
    """建一部作品：资源 + 快照 + 首推任务（带链接）+ 启用渠道。"""
    from app.models import (Bot, Channel, Resource, SCLibraryVersion,
                            SCPublishTask, SCWorkCategory)
    from app import share_center_v2 as sc2
    db.add(Bot(id=1, name="b", token="t", enabled=True))
    db.add(Channel(id=1, name="c", bot_id=1, chat_id="-1001", enabled=True))
    res = Resource(file_id="f1", name="Show.S01E01.mkv", media_title="两京十五日",
                   identify_status="identified", poster_path="/p.jpg",
                   media_type="tv", genres="[18]", size=100)
    db.add(res)
    db.flush()
    if with_rep:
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


def _add_window(db, wk, *, minutes_ago=30, keys=None, status="open"):
    from app.models import SCUpdateWindow
    from app import share_center_v2 as sc2
    now = sc2.utcnow()
    w = SCUpdateWindow(
        work_key=wk,
        window_start=now - timedelta(minutes=minutes_ago + 10),
        window_end=now - timedelta(minutes=minutes_ago),
        event_keys_json=__import__("json").dumps(keys or [f"identified|{wk}|1"]),
        fingerprint="fp", status=status)
    db.add(w)
    db.flush()
    return w


def _enable(db):
    from app import runtime_config
    runtime_config.set_many(db, {"sc_update_window_push_enabled": "true"})


def test_default_disabled_no_push(env):
    """① 默认关：即使有到期窗口也不推。"""
    from app import share_center_v2 as sc2
    from app.models import SCPublishTask
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        _setup_work(db)
        _add_window(db, "work:两京十五日")
        db.commit()
        out = sc2.dispatch_update_windows(db)
        assert out["pushed"] == 0
        assert db.scalar(select(SCPublishTask).where(
            SCPublishTask.kind == "update")) is None


def test_due_window_pushes_update_task(env):
    """② 到期窗口 + 开开关 → update 任务 + 队列项，复用首推链接。"""
    from app import share_center_v2 as sc2
    from app.models import SCPublishTask, QueueItem, SCUpdateWindow
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        res = _setup_work(db)
        w = _add_window(db, "work:两京十五日")
        db.commit()
        _enable(db)
        out = sc2.dispatch_update_windows(db)
        assert out["pushed"] == 1, out
        task = db.scalar(select(SCPublishTask).where(SCPublishTask.kind == "update"))
        assert task is not None
        assert task.share_url == "https://www.guangyapan.com/s/x_key"
        assert task.link_state == "active"
        assert task.status == "submitted"
        q = db.scalar(select(QueueItem).where(QueueItem.resource_id == res.id))
        assert q is not None and q.push_reason == "sc_v2" and q.event_id == task.id
        assert q.status_ext == "submitted" and q.status == "pending"
        assert db.get(SCUpdateWindow, w.id).status == "consumed"


def test_not_due_window_skipped(env):
    """③ 未到期窗口不处理。"""
    from app import share_center_v2 as sc2
    from app.models import SCPublishTask, SCUpdateWindow
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        _setup_work(db)
        now = sc2.utcnow()
        from app.models import SCUpdateWindow as W
        w = W(work_key="work:两京十五日", window_start=now,
              window_end=now + timedelta(minutes=30),
              event_keys_json='["identified|work:两京十五日|1"]', status="open")
        db.add(w)
        db.commit()
        _enable(db)
        out = sc2.dispatch_update_windows(db)
        assert out["windows"] == 0 and out["pushed"] == 0
        assert db.get(W, w.id).status == "open"


def test_batch_limit(env):
    """④ 每轮限量：3 个到期窗口，batch=1，只推 1 个。"""
    from app import runtime_config
    from app import share_center_v2 as sc2
    from app.models import SCUpdateWindow
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        _setup_work(db)
        for i in range(3):
            _add_window(db, "work:两京十五日", minutes_ago=30 - i)
        db.commit()
        _enable(db)
        runtime_config.set_many(db, {"sc_update_window_push_batch": "1"})
        out = sc2.dispatch_update_windows(db)
        assert out["windows"] == 1 and out["pushed"] == 1, out
        assert db.scalar(select(SCUpdateWindow).where(
            SCUpdateWindow.status == "open")) is not None


def test_removed_only_window_no_push(env):
    """⑤ 纯 removed 窗口只标 consumed，不推送。"""
    from app import share_center_v2 as sc2
    from app.models import SCPublishTask, SCUpdateWindow
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        _setup_work(db)
        w = _add_window(db, "work:两京十五日",
                        keys=["removed|work:两京十五日|0"])
        db.commit()
        _enable(db)
        out = sc2.dispatch_update_windows(db)
        assert out["pushed"] == 0
        assert db.get(SCUpdateWindow, w.id).status == "consumed"
        assert db.scalar(select(SCPublishTask).where(
            SCPublishTask.kind == "update")) is None


def test_no_link_skipped(env):
    """⑥ 无可复用链接 → 跳过并 consumed，不建分享。"""
    from app import share_center_v2 as sc2
    from app.models import SCPublishTask, SCUpdateWindow
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        _setup_work(db, with_link=False)
        w = _add_window(db, "work:两京十五日")
        db.commit()
        _enable(db)
        out = sc2.dispatch_update_windows(db)
        assert out["pushed"] == 0
        assert db.get(SCUpdateWindow, w.id).status == "consumed"
        assert db.scalar(select(SCPublishTask).where(
            SCPublishTask.kind == "update")) is None


def test_idempotent_second_run(env):
    """⑦ 二次调用不重复建任务（窗口已 consumed + dedup 兜底）。"""
    from app import share_center_v2 as sc2
    from app.models import SCPublishTask
    S, _ = env
    with S() as db:
        sc2.ensure_defaults(db)
        _setup_work(db)
        _add_window(db, "work:两京十五日")
        db.commit()
        _enable(db)
        sc2.dispatch_update_windows(db)
        n1 = len(db.scalars(select(SCPublishTask).where(
            SCPublishTask.kind == "update")).all())
        sc2.dispatch_update_windows(db)
        n2 = len(db.scalars(select(SCPublishTask).where(
            SCPublishTask.kind == "update")).all())
        assert n1 == n2 == 1


def test_window_push_before_plan_no_double_push():
    """⑧ 时序护栏：window_push 在 plan/dispatch 之前，新作品首轮无首推链接 → 不双推。"""
    src = (ROOT / "backend/app/share_center_v2.py").read_text(encoding="utf-8")
    wp = src.index('"window_push": dispatch_update_windows(db)')
    plan = src.index('"plan": plan_engine(db)')
    dispatch = src.index('result["dispatch"] = await dispatch_ready_tasks(db')
    assert wp < plan < dispatch, "window_push 必须在 plan/dispatch 之前，避免新作品首推与窗口重推双发"


def test_version_lock_v2176():
    """⑨ 版本锁。"""
    main = (ROOT / "backend/app/main.py").read_text(encoding="utf-8")
    assert 'version="2.1.86"' in main
    assert '"version": "2.1.86"' in main
