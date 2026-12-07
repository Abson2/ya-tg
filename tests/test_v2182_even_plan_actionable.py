"""v2.1.82 均匀排期「按可首推量分配」回归。

线上根因（2026-12-07 14:51，v2.1.81 升级后仍 0 排期）：
  · 均匀方案按「在库总数」分配额度，已推成功且链接有效的作品也算在内；
  · 动作 62 / 冒险 7 / 奇幻 3 / 真人秀 5 全部推完，却拿满本小时配额；
  · 动画 2 / 科幻奇幻 13 / 战争政治 10 真能推，配额是 0；
  · `_even_allows` 把整小时挡死，`plan_engine` 连续 0 任务。

本组测试锁住：
  1. 可首推库存不含「已推且链接有效」的作品；
  2. 方案只把额度分给真能推的分类；
  3. 旧方案与本小时库存脱节时，自动重算并恢复出货；
  4. 配额里只要有一个分类有货就不算脱节（不误重建）；
  5. 自动重算有 10 分钟限频。
"""
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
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
                        SCCategory, SCLibraryVersion, SCWorkCategory,
                        SCPublishTask, SCPushList, SCPushListItem)  # noqa: E402
from app.security import encrypt_secret  # noqa: E402

CAT_A = "genre:动作"
CAT_B = "genre:科幻奇幻"
CAT_C = "genre:战争政治"


@pytest.fixture
def env():
    d = tempfile.mkdtemp(prefix="v2182actionable_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'v2182.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng, autoflush=False)
    yield S, eng
    shutil.rmtree(d, ignore_errors=True)


def _plan(S, *, category_limit=2, work_limit=50, extra=None):
    with S() as db:
        plan = SCSharePlan(name="p", plan_type="daily", enabled=True)
        db.add(plan)
        db.flush()
        cfg = {"category_limit": category_limit, "work_limit": work_limit,
               "cycle_plan": {"hour_max": 5}}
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


def _push_done(S, *, work_key, lv_id, category_key, bot_id, ch_id, version_id):
    """造一条「已推成功且链接有效」的首推记录（占住名额）。"""
    with S() as db:
        lst = SCPushList(list_key=f"done-{lv_id}", name="done", status="active")
        db.add(lst)
        db.flush()
        item = SCPushListItem(
            list_id=lst.id, work_key=work_key, library_version_id=lv_id,
            category_key=category_key, target_type="group", bot_id=bot_id,
            chat_id="-1001", dedup_key=f"{work_key}:{ch_id}:first",
            source_kind="first", status="published")
        db.add(item)
        db.flush()
        db.add(SCPublishTask(
            list_item_id=item.id, work_key=work_key, plan_version_id=version_id,
            kind="first", status="published", link_state="active", priority=0,
            scheduled_at=datetime.now(timezone.utc)))
        db.commit()


def _cfg(S, version_id):
    with S() as db:
        ver = db.get(SCSharePlanVersion, version_id)
        return sc2._jload(ver.config_json, {})


def _set_even_plan(S, version_id, items):
    with S() as db:
        ver = db.get(SCSharePlanVersion, version_id)
        cfg = sc2._jload(ver.config_json, {})
        cfg[sc2.EVEN_PLAN_KEY] = {
            "generated_at": "2026-12-07 14:00",
            "base_cap": 5, "cap_source": "周期计划的每小时上限",
            "category_limit": 2, "categories": 2, "hours": len(items),
            "slots_total": sum(sum(v.values()) for v in items.values()),
            "backlog_snapshot": {}, "room_works": {}, "skipped": [],
            "retimed": {}, "borrowed_hours": [], "items": items,
        }
        ver.config_json = sc2._jdump(cfg)
        db.commit()


def _seed(env, *, with_stale_plan=False):
    S, _eng = env
    version_id = _plan(S)
    _category(S, CAT_A, "动作", 9)
    _category(S, CAT_B, "科幻奇幻", 8)
    _category(S, CAT_C, "战争政治", 7)
    bot_id, ch_id = _channel(S)
    wk_a1, lv_a1 = _work(S, "已推一", CAT_A, "f-a1")
    wk_a2, lv_a2 = _work(S, "已推二", CAT_A, "f-a2")
    wk_b, lv_b = _work(S, "有货", CAT_B, "f-b")
    for wk, lv in ((wk_a1, lv_a1), (wk_a2, lv_a2)):
        _push_done(S, work_key=wk, lv_id=lv, category_key=CAT_A,
                   bot_id=bot_id, ch_id=ch_id, version_id=version_id)
    if with_stale_plan:
        hour = datetime.now(sc2.shanghai_tz()).hour
        # 旧方案：整小时额度全给「已经推完」的动作
        _set_even_plan(S, version_id, {str(hour): {CAT_A: 2}})
    return S, version_id


def test_actionable_backlog_excludes_pushed(env):
    S, version_id = _seed(env)
    with S() as db:
        live = sc2._live_work_keys(db)
        got = sc2._category_actionable_backlog(db, live)
    assert got.get(CAT_A, 0) == 0, "已推且链接有效的作品不能算可首推"
    assert got.get(CAT_B, 0) == 1
    assert got.get(CAT_C, 0) == 0


def test_even_plan_allocates_only_to_actionable(env):
    S, version_id = _seed(env)
    with S() as db:
        result = sc2.build_even_plan(db)
    assert result["ok"] is True, result
    with S() as db:
        plan = sc2._jload(db.get(SCSharePlanVersion, version_id).config_json,
                          {}).get(sc2.EVEN_PLAN_KEY, {})
    cats_in_items = {k for row in plan["items"].values() for k in row}
    assert CAT_B in cats_in_items, "有货的分类必须拿到配额"
    assert CAT_A not in cats_in_items, "已推完的分类不该再占额度"
    assert plan["actionable_snapshot"].get(CAT_A) in (None, 0)


def test_stale_plan_rebuilt_and_output_resumes(env):
    S, version_id = _seed(env, with_stale_plan=True)
    with S() as db:
        first = sc2.plan_engine(db)
    assert first["tasks"] == 0, "旧方案把额度给了已推完的分类，本轮应 0 产出"
    cfg = _cfg(S, version_id)
    plan = cfg.get(sc2.EVEN_PLAN_KEY) or {}
    assert plan.get("auto_rebuilt_at"), "脱节方案必须被自动重算"
    assert CAT_B in {k for row in plan["items"].values() for k in row}, \
        "重算后额度应落到有货的分类"

    with S() as db:
        second = sc2.plan_engine(db)
    assert second["tasks"] >= 1, "重算后的下一个调度周期必须恢复出货"
    with S() as db:
        row = db.scalar(select(SCPushListItem).where(
            SCPushListItem.category_key == CAT_B))
    assert row is not None, "出货任务必须落在原先配额为 0 的有货分类"


def test_quota_not_stale_when_any_category_has_stock(env):
    S, _version_id = _seed(env)
    with S() as db:
        live = sc2._live_work_keys(db)
        slots = sc2._SlotIndex(db, live_keys=live)
        channels = list(db.scalars(select(Channel).where(Channel.enabled.is_(True))).all())
        stale = sc2._even_quota_stale_for_hour(
            db, {CAT_A: 2, CAT_B: 1}, slots=slots, channels=channels, live_keys=live)
        all_empty = sc2._even_quota_stale_for_hour(
            db, {CAT_A: 2}, slots=slots, channels=channels, live_keys=live)
    assert stale is False, "配额里只要有一个分类有货，就不是方案脱节"
    assert all_empty is True, "配额里的分类全都没货，才是方案脱节"


def test_rebuild_is_throttled(env):
    S, version_id = _seed(env, with_stale_plan=True)
    with S() as db:
        ver = db.get(SCSharePlanVersion, version_id)
        cfg = sc2._jload(ver.config_json, {})
        assert sc2._rebuild_even_plan_throttled(db, ver, cfg) is True
    with S() as db:
        ver = db.get(SCSharePlanVersion, version_id)
        cfg = sc2._jload(ver.config_json, {})
        assert sc2._rebuild_even_plan_throttled(db, ver, cfg) is False, \
            "10 分钟内不允许重复重算，避免每 5 秒写库"
