"""v2.1.81 分类上限截断治本回归。

线上根因（2026-12-07）：启用分类 28 个、发布规则 category_limit=20，
plan_engine / forecast 永远只取前 20 个分类；剩下 29 部可推作品全在
真人秀 / 科幻奇幻 / 战争政治里，今日排期因此为 0。

本组测试锁住四件事：
  1. 分类窗口按轮转起点移动，但数量上限不变；
  2. 新计划版本的默认 category_limit 随官方分类字典自适应；
  3. 本轮 0 产出且窗口外有真可推作品时，自动把窗口移过去；
  4. 均匀排期方案随窗口重建，forecast 仍如实上报当前窗口外卡点。
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import sessionmaker

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
os.environ.setdefault("APP_SECRET", "t" * 40)
os.environ.setdefault("ADMIN_PASSWORD", "testpass")

from conftest import ensure_full_day_hour_window  # noqa: E402
from app import models  # noqa: F401,E402
from app import share_center_v2 as sc2  # noqa: E402
from app import utils  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import (Bot, Channel, Resource, SCSharePlan, SCSharePlanVersion,
                        SCCategory, SCCategoryCursor, SCLibraryVersion,
                        SCWorkCategory, SCPublishTask, SCPushList,
                        SCPushListItem)  # noqa: E402
from app.security import encrypt_secret  # noqa: E402


@pytest.fixture
def env():
    d = tempfile.mkdtemp(prefix="v2181rotation_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'v2181.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng, autoflush=False)
    yield S, eng
    shutil.rmtree(d, ignore_errors=True)


CAT_A = "genre:剧情"
CAT_B = "genre:动作"
CAT_C = "genre:真人秀"


def _plan(S, *, category_limit=2, work_limit=50, extra=None):
    with S() as db:
        plan = SCSharePlan(name="p", plan_type="daily", enabled=True)
        db.add(plan)
        db.flush()
        cfg = {"category_limit": category_limit, "work_limit": work_limit}
        if extra:
            cfg.update(extra)
        ver = SCSharePlanVersion(plan_id=plan.id, version_no=1, status="active",
                                 config_json=json.dumps(cfg))
        db.add(ver)
        db.flush()
        ensure_full_day_hour_window(db, ver.id)
        db.commit()
        return ver.id


def _category(S, key, name, priority):
    with S() as db:
        db.add(SCCategory(category_key=key, name=name, enabled=True,
                          priority=priority))
        db.commit()


def _channel(S):
    with S() as db:
        bot = Bot(name="b", token=encrypt_secret("1:FAKE"), enabled=True)
        db.add(bot)
        db.flush()
        ch = Channel(name="ch", bot_id=bot.id, chat_id="-1001", enabled=True)
        db.add(ch)
        db.commit()
        return bot.id, ch.id


def _work(S, title, category_key, file_id):
    with S() as db:
        res = Resource(file_id=file_id, name=f"{title}.S01E01.mkv", ext=".mkv",
                       size=100, utime=1, identify_status="identified",
                       media_type="tv", tmdb_id=1, media_title=title,
                       share_dir_name=title, share_status="not_created",
                       share_url="")
        db.add(res)
        db.flush()
        wk = utils.work_group_key(res)
        lv = SCLibraryVersion(
            work_key=wk, version_no=1, fingerprint=f"fp-{file_id}",
            media_type="tv", resource_ids_json=json.dumps([res.id]),
            metadata_json=json.dumps({"title": title}), change_type="created")
        db.add(lv)
        db.flush()
        db.add(SCWorkCategory(work_key=wk, category_key=category_key))
        db.commit()
        return wk, int(lv.id)


def _cfg(S, version_id):
    with S() as db:
        ver = db.get(SCSharePlanVersion, version_id)
        return sc2._jload(ver.config_json, {})


def _set_rotation(S, version_id, index):
    with S() as db:
        ver = db.get(SCSharePlanVersion, version_id)
        cfg = sc2._jload(ver.config_json, {})
        cfg[sc2.CATEGORY_ROTATION_KEY] = index
        ver.config_json = sc2._jdump(cfg)
        db.commit()


def test_category_window_rotates_without_raising_limit():
    cats = [SimpleNamespace(category_key=k) for k in (CAT_A, CAT_B, CAT_C)]
    kept0, dropped0 = sc2._category_window(cats, 2, 0)
    kept1, dropped1 = sc2._category_window(cats, 2, 1)
    kept2, dropped2 = sc2._category_window(cats, 2, 2)
    assert [c.category_key for c in kept0] == [CAT_A, CAT_B]
    assert [c.category_key for c in dropped0] == [CAT_C]
    assert [c.category_key for c in kept1] == [CAT_B, CAT_C]
    assert [c.category_key for c in kept2] == [CAT_A, CAT_C]
    for kept in (kept0, kept1, kept2):
        assert len(kept) == 2, "轮转只换窗口，不放大 category_limit"


def test_default_category_limit_follows_catalog(env):
    S, _eng = env
    with S() as db:
        sc2.ensure_defaults(db)
        ver = sc2._active_version(db)
        cfg = sc2._jload(ver.config_json, {})
    assert cfg["category_limit"] == len(sc2._tmdb_genre_catalog()) + 1


def test_zero_output_advances_rotation_and_forecast_stays_truthful(env):
    S, _eng = env
    version_id = _plan(S)
    _category(S, CAT_A, "剧情", 9)
    _category(S, CAT_B, "动作", 8)
    _category(S, CAT_C, "真人秀", 7)
    _channel(S)
    _work(S, "被截断的剧", CAT_C, "f-truncated")

    with S() as db:
        before = sc2.forecast_schedule(db)
    assert before["config"]["category_rotation_index"] == 0
    assert "真人秀" in [b["category"] for b in before["blocked"]]
    assert "上限" in before["reason"]

    with S() as db:
        first = sc2.plan_engine(db)
    assert first["tasks"] == 0
    assert _cfg(S, version_id)[sc2.CATEGORY_ROTATION_KEY] == 2, \
        "0 产出且窗口外真有可推作品时，窗口必须移到那个分类"

    with S() as db:
        second = sc2.plan_engine(db)
    assert second["tasks"] >= 1, "第二个调度周期应从新窗口出货"
    with S() as db:
        rows = db.execute(select(SCPushListItem.category_key).where(
            SCPushListItem.category_key == CAT_C)).all()
    assert rows, "新出货任务必须落在原先被截断的分类"
    with S() as db:
        after = sc2.forecast_schedule(db)
    assert after["config"]["category_rotation_index"] == 2
    assert "真人秀" not in [b["category"] for b in after["blocked"]]


def test_even_plan_rebuilt_for_rotated_window(env):
    S, _eng = env
    version_id = _plan(S, extra={"cycle_plan": {"hour_max": 2}})
    _category(S, CAT_A, "剧情", 9)
    _category(S, CAT_B, "动作", 8)
    _category(S, CAT_C, "真人秀", 7)
    _channel(S)
    _work(S, "被截断的剧", CAT_C, "f-even")
    _set_rotation(S, version_id, 2)

    with S() as db:
        result = sc2.build_even_plan(db)
    assert result["ok"] is True, result
    assert result["category_rotation_index"] == 2
    with S() as db:
        ver = db.get(SCSharePlanVersion, version_id)
        plan = sc2._jload(ver.config_json, {}).get(sc2.EVEN_PLAN_KEY, {})
    assert any(CAT_C in row for row in plan["items"].values()), \
        "轮转后方案必须给新窗口里的分类分配额，不能沿用旧窗口的零配额"


def test_full_skip_batch_advances_cursor(env):
    S, _eng = env
    version_id = _plan(S, work_limit=1)
    _category(S, CAT_A, "剧情", 9)
    bot_id, ch_id = _channel(S)
    wk_done, lv_done = _work(S, "已推过", CAT_A, "f-done")
    wk_new, lv_new = _work(S, "待推", CAT_A, "f-new")

    with S() as db:
        chat_id = "-1001"
        lst = SCPushList(list_key="old-list", name="old", status="active")
        db.add(lst)
        db.flush()
        item = SCPushListItem(
            list_id=lst.id, work_key=wk_done, library_version_id=lv_done,
            category_key=CAT_A, target_type="group", bot_id=bot_id,
            chat_id=chat_id, dedup_key=f"{wk_done}:{ch_id}:first",
            source_kind="first", status="published")
        db.add(item)
        db.flush()
        db.add(SCPublishTask(
            list_item_id=item.id, work_key=wk_done, plan_version_id=version_id,
            kind="first", status="published", link_state="active", priority=0,
            scheduled_at=datetime.now(timezone.utc)))
        db.add(SCCategoryCursor(plan_version_id=version_id, category_key=CAT_A,
                                last_library_version_id=0))
        db.commit()

    with S() as db:
        first = sc2.plan_engine(db)
    assert first["tasks"] == 0, "队头作品已推且链接有效，本轮应跳过"
    with S() as db:
        cursor = db.scalar(select(SCCategoryCursor).where(
            SCCategoryCursor.plan_version_id == version_id,
            SCCategoryCursor.category_key == CAT_A))
    assert int(cursor.last_library_version_id or 0) >= lv_done, \
        "整批 skip 也必须越过队头，否则后面的新作品永远轮不到"

    with S() as db:
        second = sc2.plan_engine(db)
    assert second["tasks"] >= 1, "下一批应处理到后面的新作品"
    with S() as db:
        built = db.scalar(select(func.count(SCPublishTask.id)).where(
            SCPublishTask.work_key == wk_new))
    assert int(built or 0) >= 1
