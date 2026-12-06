"""v2.1.80 验收：手动推送的链接三态——失效重建 / 未失效复用 / 无链接自动建。

用户口径 2026-12-07：
  手动推送时，失效链接自动重新建链接，未失效的链接复用，无链接自动建链接。

断链点：`register_force_tasks` 原来只看 `Resource.share_status == 'active'`，
而 link_check / B 库删除事件只改 `sc_publish_tasks.link_state`、不回写 Resource
——于是失效链接仍被当成有效缓存带进 dispatch；dispatch 的目录级兜底
`_existing_share_on_dir` 同样只看 Resource，也会把坏链捡回来。
本文件锁死三态决策 + dispatch 层不再兜底复用失效链接。
"""
import asyncio
import json

import pytest
from sqlalchemy import delete, select

from app import share_center_v2 as sc2
from app import utils
from app.db import SessionLocal, migrate
from app.models import (
    AppConfig,
    AuditLog,
    Bot,
    Channel,
    QueueItem,
    Resource,
    Rule,
    SCCategory,
    SCCategoryCursor,
    SCCategorySchedule,
    SCLibraryVersion,
    SCPublishTask,
    SCPushList,
    SCPushListItem,
    SCSharePlan,
    SCSharePlanVersion,
    SCWorkCategory,
    ShareTask,
)

from conftest import ensure_full_day_hour_window

WIPED = (SCPublishTask, SCPushListItem, SCPushList, SCLibraryVersion,
         SCCategoryCursor, SCCategorySchedule, SCWorkCategory, SCCategory,
         SCSharePlanVersion, SCSharePlan, ShareTask, QueueItem, Resource,
         Channel, Rule, Bot, AppConfig, AuditLog)

POSTER = "/sJVh2U27BXwnfT05kpLOmo0ZUop.jpg"
OLD_URL = "https://www.guangyapan.com/s/1973606512617029648_aey8CVbCzY9joZbY"
NEW_URL = "https://www.guangyapan.com/s/NEWLINK_xxxxxxxx"


@pytest.fixture(autouse=True)
def _fresh():
    migrate()
    for _ in range(2):
        with SessionLocal() as db:
            for model in WIPED:
                db.execute(delete(model))
            db.commit()
    yield


def _channel(db, *, chat_id="-1001234567890"):
    bot = Bot(name="b", token="x", enabled=True)
    db.add(bot)
    db.flush()
    ch = Channel(bot_id=bot.id, name="频道", chat_id=chat_id,
                 kind="group" if str(chat_id).startswith("-") else "channel",
                 enabled=True)
    db.add(ch)
    db.commit()
    return ch


def _plan(db):
    plan = SCSharePlan(name="p", plan_type="daily", enabled=True)
    db.add(plan)
    db.flush()
    ver = SCSharePlanVersion(plan_id=plan.id, version_no=1, status="active",
                             config_json=json.dumps({"category_limit": 20,
                                                     "work_limit": 50}))
    db.add(ver)
    db.flush()
    ensure_full_day_hour_window(db, ver.id)
    db.add(SCCategory(category_key="genre:剧情", name="剧情", enabled=True, priority=0))
    db.commit()
    return ver


def _work(db, *, title="鹿鼎记II：神龙教", file_id="f-1", share_url="",
          share_dir_id=""):
    res = Resource(file_id=file_id, name=f"{title}.1992.mkv", ext=".mkv",
                   size=100, utime=1, identify_status="identified", media_type="movie",
                   tmdb_id=1, media_title=title, share_dir_name=title,
                   share_dir_id=share_dir_id, share_scope="series_dir",
                   share_status="active" if share_url else "not_created",
                   share_url=share_url, poster_path=POSTER)
    db.add(res)
    db.flush()
    wk = utils.work_group_key(res)
    db.add(SCLibraryVersion(work_key=wk, version_no=1, fingerprint="fp1",
                            media_type="movie",
                            resource_ids_json=json.dumps([res.id]),
                            metadata_json=json.dumps(
                                {"title": title, "poster_path": POSTER},
                                ensure_ascii=False),
                            change_type="first"))
    db.add(SCWorkCategory(work_key=wk, category_key="genre:剧情"))
    db.commit()
    return res, wk


def _prior_task(db, wk, *, url, state):
    """造一条历史 v2 任务（代表这条链接的当前状态）。"""
    lst = sc2._force_push_list(db, 0)
    item = SCPushListItem(list_id=lst.id, work_key=wk, chat_id="-100123",
                          dedup_key=f"prior:{wk}:{state}", source_kind="first",
                          status="planned")
    db.add(item)
    db.flush()
    t = SCPublishTask(list_item_id=item.id, work_key=wk, kind="first",
                      status="published", link_state=state, share_url=url)
    db.add(t)
    db.flush()
    return t


# ---------------------------------------------------------------------------
# ① 未失效 → 复用
# ---------------------------------------------------------------------------
def test_force_reuses_valid_v2_link():
    """v2 仍有效的链接优先复用（即使 Resource 缓存写的是另一条）。"""
    with SessionLocal() as db:
        _plan(db)
        ch = _channel(db)
        res, wk = _work(db, share_url=OLD_URL)
        _prior_task(db, wk, url=OLD_URL, state="active")
        task = sc2.register_force_tasks(db, res, [ch.id])[0]
        db.refresh(task)
        assert task.share_url == OLD_URL
        assert task.link_state == "active"


def test_force_reuses_resource_cache_without_v2_task():
    """没有 v2 任务时仍复用 Resource 缓存，保住既有行为。"""
    with SessionLocal() as db:
        _plan(db)
        ch = _channel(db)
        res, _wk = _work(db, share_url=OLD_URL)
        task = sc2.register_force_tasks(db, res, [ch.id])[0]
        db.refresh(task)
        assert task.share_url == OLD_URL
        assert task.link_state == "active"


def test_force_reuses_suspicious_link_not_yet_confirmed_invalid():
    """第1次失效（suspicious）尚未确认，不算失效 → 仍复用，防抖。"""
    with SessionLocal() as db:
        _plan(db)
        ch = _channel(db)
        res, wk = _work(db, share_url=OLD_URL)
        _prior_task(db, wk, url=OLD_URL, state="suspicious")
        task = sc2.register_force_tasks(db, res, [ch.id])[0]
        db.refresh(task)
        assert task.share_url == OLD_URL


# ---------------------------------------------------------------------------
# ② 已失效 → 空链进 dispatch，自动重建
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad_state", ["inactive", "cleaned", "invalid"])
def test_force_does_not_reuse_invalid_link(bad_state):
    """失效态链接绝不复用：force 任务空链 + unknown，交给 dispatch 重建。"""
    with SessionLocal() as db:
        _plan(db)
        ch = _channel(db)
        res, wk = _work(db, share_url=OLD_URL)
        _prior_task(db, wk, url=OLD_URL, state=bad_state)
        task = sc2.register_force_tasks(db, res, [ch.id])[0]
        db.refresh(task)
        assert task.share_url == ""
        assert task.link_state == "unknown"


# ---------------------------------------------------------------------------
# ③ 无链接 → 空链进 dispatch，自动建
# ---------------------------------------------------------------------------
def test_force_no_link_left_blank_for_dispatch():
    with SessionLocal() as db:
        _plan(db)
        ch = _channel(db)
        res, _wk = _work(db)
        task = sc2.register_force_tasks(db, res, [ch.id])[0]
        db.refresh(task)
        assert task.share_url == ""
        assert task.link_state == "unknown"


# ---------------------------------------------------------------------------
# ④ dispatch 目录级兜底也不捡失效链接
# ---------------------------------------------------------------------------
def test_dir_share_url_skips_invalid_v2_mark():
    """_existing_share_on_dir 只看 Resource；新封装必须把失效链接滤掉。"""
    with SessionLocal() as db:
        res, wk = _work(db, share_url=OLD_URL, share_dir_id="dir-1")
        _prior_task(db, wk, url=OLD_URL, state="inactive")
        assert sc2._existing_share_on_dir(db, "dir-1") == OLD_URL  # 旧封装会捡回来
        assert sc2._reusable_dir_share_url(db, "dir-1") == ""       # 新封装拦住


def test_dispatch_rebuilds_invalid_resource_link(monkeypatch):
    """端到端：Resource 仍写 active 但链接已失效 → dispatch 真正新建，不复用。"""
    async def _fake_create(client, dir_id, title, retries):
        return "sid-new", NEW_URL

    from unittest.mock import AsyncMock
    monkeypatch.setattr(sc2, "create_share_parsed", AsyncMock(side_effect=_fake_create))

    with SessionLocal() as db:
        _plan(db)
        ch = _channel(db)
        res, wk = _work(db, share_url=OLD_URL, share_dir_id="dir-1")
        _prior_task(db, wk, url=OLD_URL, state="inactive")
        # force 任务按三态决策应为空链
        task = sc2.register_force_tasks(db, res, [ch.id])[0]
        task_id = task.id
        assert task.share_url == "" and task.link_state == "unknown"

    with SessionLocal() as db:
        result = asyncio.run(sc2.dispatch_ready_tasks(db, limit=10))

    with SessionLocal() as db:
        task = db.get(SCPublishTask, task_id)
        assert task.share_url == NEW_URL, f"必须新建链接，实际={task.share_url!r}；统计={result}"
        assert task.link_state == "active"
        assert task.status in ("ready", "submitted", "published"), (task.status, task.error)
