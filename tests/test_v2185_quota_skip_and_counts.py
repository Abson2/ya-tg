"""v2.1.85 验收：跳过任务不占额度，但去重判定仍视 skipped 为已处理。

线上根因（2026-12-08 08:34 容器内只读实测）：
活动版本 day_max=500；今日新建任务 500 条，其中 14 条真实推送（7 部 × 2 渠道），
486 条 `skipped`（390 条已 sent 去重、96 条被同作品同渠道成功任务顶掉）。
旧口径把 skipped 算进「已用额度」，14+486=500 正好触顶，排期误报
「今日推送部数已达发布规则上限」。
"""
import pytest
from datetime import datetime, timedelta, timezone
from sqlalchemy import delete, select

from app import share_center_v2 as sc2
from app.db import SessionLocal, migrate
from app.models import SCPublishTask

from test_v2146_even_schedule import CAT_A, WIPED, _plan
from test_v2147_quota_void_and_even_refine import _push_rows, _this_hour  # noqa: F401


@pytest.fixture(autouse=True)
def _fresh():
    migrate()
    for _ in range(2):
        with SessionLocal() as db:
            for model in WIPED:
                db.execute(delete(model))
            db.commit()
    yield


def test_quota_exclusion_set_includes_skipped_but_not_dedup_set():
    assert sc2.QUOTA_VOID_TASK_STATUSES == sc2.VOID_TASK_STATUSES | {"skipped"}
    assert "skipped" in sc2.QUOTA_VOID_TASK_STATUSES
    # 反证：去重判据不能跟着变，否则被顶掉的任务会回到池子重复投递。
    assert "skipped" not in sc2.VOID_TASK_STATUSES


def test_day_quota_ignores_skipped_tasks():
    with SessionLocal() as db:
        _plan(db)
        _push_rows(db, 4, "skipped")
        _push_rows(db, 4, "published")
        blocked, reason = sc2._cycle_quota_gate(db, {"day_max": 6})

        # 反证：把 4 条跳过改回「已推」，8 ≥ 6 必须拦——门禁本身仍然有效。
        for task in db.scalars(select(SCPublishTask).where(
                SCPublishTask.status == "skipped")).all():
            task.status = "published"
        db.commit()
        blocked_old, reason_old = sc2._cycle_quota_gate(db, {"day_max": 6})

    assert (blocked, reason) == (False, ""), "跳过任务不该吃当日额度"
    assert blocked_old is True and reason_old == "day_quota"


def test_day_quota_still_blocks_when_real_tasks_hit_cap():
    with SessionLocal() as db:
        _plan(db)
        _push_rows(db, 5, "published")
        _push_rows(db, 5, "skipped")
        blocked, reason = sc2._cycle_quota_gate(db, {"day_max": 5})
    assert blocked is True and reason == "day_quota"


def test_category_day_count_ignores_skipped():
    with SessionLocal() as db:
        _plan(db)
        _push_rows(db, 3, "skipped", cat=CAT_A)
        _push_rows(db, 1, "published", cat=CAT_A)
        got = sc2._category_today_count(db, CAT_A)
    assert got == 1


def test_hour_counts_ignore_skipped():
    from datetime import datetime, timedelta, timezone

    with SessionLocal() as db:
        _plan(db)
        _push_rows(db, 3, "skipped", cat=CAT_A)
        _push_rows(db, 1, "planned", cat=CAT_A, work_key="在排的作品")
        got = sc2._category_hour_counts(
            db, datetime.now(timezone(timedelta(hours=8))).replace(
                minute=0, second=0, microsecond=0))
    assert got.get(CAT_A, 0) == 1


def test_source_uses_quota_exclusion_in_all_quota_counts():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1]
           / "backend/app/share_center_v2.py").read_text(encoding="utf-8")
    assert src.count("status.notin_(QUOTA_VOID_TASK_STATUSES)") == 5
    assert "status.notin_(VOID_TASK_STATUSES)" not in src


def _stamp_tasks(tasks, when):
    for task in tasks:
        task.scheduled_at = when
        task.created_at = when


def test_pending_list_aligns_with_today_queue_and_stuck_is_separate():
    """待推送清单只认今日在途；跨天在途单列卡住，失败不混进来。"""
    with SessionLocal() as db:
        _plan(db)
        _push_rows(db, 2, "planned", work_key="work:今日")
        old = _push_rows(db, 2, "submitted", work_key="work:跨天")
        failed = _push_rows(db, 1, "failed", work_key="work:失败")
        three_days_ago = datetime.now(timezone.utc) - timedelta(days=3)
        _stamp_tasks(old, three_days_ago)
        _stamp_tasks(failed, three_days_ago)
        db.commit()
        ov = sc2.api_overview(db)

    kpi = ov["kpi"]
    assert kpi["pending_list"] == 2, "只算今日在途任务，与推送队列同集合"
    assert kpi["stuck_pending"] == 1, "跨天在途按作品去重"
    assert kpi["stuck_pending_items"] == 2, "跨天在途条数另给，计数可点开明细"
    # 反证：旧的「跨天 + failed 都算待推送」口径会让这里变成 5。
    assert kpi["pending_list"] != 5


def test_task_filters_use_the_same_queue_predicate():
    """KPI 点开后的明细筛选，必须和计数用同一谓词。"""
    with SessionLocal() as db:
        _plan(db)
        _push_rows(db, 1, "planned", work_key="work:今日")
        old = _push_rows(db, 2, "submitted", work_key="work:跨天")
        _stamp_tasks(old, datetime.now(timezone.utc) - timedelta(days=2))
        db.commit()

        today_rows = sc2.api_tasks("today_queue", 200, False, db)["items"]
        stuck_rows = sc2.api_tasks("stuck", 200, False, db)["items"]
        all_rows = sc2.api_tasks(db=db)["items"]

    assert [r["work_key"] for r in today_rows] == ["work:今日"]
    assert [r["work_key"] for r in stuck_rows] == ["work:跨天", "work:跨天"]
    flags = {r["work_key"]: (r["is_today_queue"], r["is_stuck"]) for r in all_rows}
    assert flags["work:今日"] == (True, False)
    assert flags["work:跨天"] == (False, True)


def test_frontend_filters_point_to_backend_predicate():
    from pathlib import Path

    app = (Path(__file__).resolve().parents[1]
           / "frontend/src/App.vue").read_text(encoding="utf-8")
    assert "scFilterQueue('today_queue')" in app
    assert "f === 'stuck'" in app
    assert "r.is_today_queue" in app
    assert "r.is_stuck" in app
