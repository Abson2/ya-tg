"""v2.1.80 验收：分享链接实际有效性巡检 + 失效回轮巡池。

口径（用户 2026-12-07）：每天巡检、连续2次判失效才置 inactive、
失效作品重新定义为未分享纳入轮巡池、不一次性群推。
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
os.environ.setdefault("APP_SECRET", "t" * 40)
os.environ.setdefault("ADMIN_PASSWORD", "testpass")

from app import link_check  # noqa: E402
from app.utils import as_utc, utcnow  # noqa: E402

URL = "https://www.guangyapan.com/s/1973606512617029648_aey8CVbCzY9joZbY"


class _WebErr(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


class FakeAPI:
    """share_access_token 的行为由 mode 决定。"""
    def __init__(self, mode="valid"):
        self.mode = mode
        self.calls = []

    async def share_access_token(self, share_id, code=""):
        self.calls.append((share_id, code))
        if self.mode == "valid":
            return "tok"
        if self.mode == "invalid":
            raise _WebErr("分享已失效", 200)
        if self.mode == "code_err":
            raise _WebErr("提取码错误", 203)
        if self.mode == "network":
            raise _WebErr("rpc timeout")
        if self.mode == "auth":
            raise _WebErr("未登录", 401)
        raise AssertionError(self.mode)


@pytest.mark.parametrize("mode,expect", [
    ("valid", "valid"), ("invalid", "invalid"), ("code_err", "invalid"),
    ("network", "unknown"), ("auth", "unknown"),
])
def test_check_share_valid(mode, expect):
    assert asyncio.run(link_check.check_share_valid(FakeAPI(mode), URL)) == expect


def test_check_share_valid_non_guangya_url_is_unknown():
    assert asyncio.run(link_check.check_share_valid(FakeAPI("invalid"), "https://x.com/1")) == "unknown"


@pytest.fixture
def env():
    from app.db import Base
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2180lc_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'd.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    yield sessionmaker(bind=eng, autoflush=False), eng
    shutil.rmtree(d, ignore_errors=True)


def _task(db, state="active", age_days=2, status="published", share_url=URL, work_key="work:仙逆"):
    from app.models import SCPublishTask
    now = utcnow()
    t = SCPublishTask(work_key=work_key, status=status, link_state=state,
                      share_url=share_url, created_at=now - timedelta(days=age_days),
                      published_at=now - timedelta(days=age_days),
                      updated_at=now - timedelta(days=age_days))
    db.add(t)
    db.commit()
    return t


def test_apply_verdict_two_stage(env):
    """连续2次失效才 inactive；中间有效回 active。"""
    S, _ = env
    from app.models import SCPublishTask
    with S() as db:
        t = _task(db)
        out1 = link_check.apply_verdict(db, t, "invalid")
        assert out1["state"] == "suspicious" and not out1["revived"]
        out2 = link_check.apply_verdict(db, t, "invalid")
        assert out2["state"] == "inactive" and out2["revived"]
        assert t.link_state == "inactive" and t.status == "published"

        t2 = _task(db, work_key="work:有效剧")
        link_check.apply_verdict(db, t2, "invalid")
        link_check.apply_verdict(db, t2, "valid")
        assert t2.link_state == "active"


def test_apply_verdict_unknown_never_changes(env):
    S, _ = env
    from app.models import SCPublishTask
    with S() as db:
        t = _task(db, state="suspicious")
        before = t.link_state
        out = link_check.apply_verdict(db, t, "unknown")
        assert not out["changed"] and t.link_state == before


def test_mark_v2_inactive_by_share_ids(env):
    """删除事件按 share_ids 精准置失效，不误伤别的作品。"""
    S, _ = env
    from app.models import SCPublishTask
    with S() as db:
        t1 = _task(db, work_key="work:仙逆", share_url=URL)
        t2 = _task(db, work_key="work:仙逆", share_url="https://www.guangyapan.com/s/OTHER_xxx")
        t3 = _task(db, work_key="work:别的", share_url=URL)
        n = link_check.mark_v2_inactive_by_work_key(db, "work:仙逆", share_ids={"1973606512617029648_aey8CVbCzY9joZbY"})
        assert n == 1
        assert t1.link_state == "inactive"
        assert t2.link_state == "active"
        assert t3.link_state == "active"


def test_due_tasks_respect_interval(env):
    S, _ = env
    with S() as db:
        old = _task(db, age_days=2)
        fresh = _task(db, work_key="work:新", age_days=0)
        # 默认 interval=1，2天前的到期、今天的不到期
        out = link_check.due_tasks(db, now=utcnow(), limit=50)
        assert old.id in [t.id for t in out]
        assert fresh.id not in [t.id for t in out]


def test_inactive_in_invalid_link_states():
    """inactive 必须被 v2 失效门禁认出（否则不回轮巡池）。"""
    from app.share_center_v2 import INVALID_LINK_STATES
    assert "inactive" in INVALID_LINK_STATES
    assert "cleaned" in INVALID_LINK_STATES and "invalid" in INVALID_LINK_STATES
    assert "suspicious" not in INVALID_LINK_STATES  # 第1次不重推，避免抖动


def test_inactive_published_item_revives_into_rotation(env):
    """核心：已发布但链接失效(inactive)的作品不再占名额，revive 回轮巡池重推。"""
    from app import share_center_v2 as scv2
    from app.models import SCPushListItem, SCPublishTask
    S, _ = env
    with S() as db:
        it = SCPushListItem(list_id=1, work_key="work:仙逆", chat_id="-100123",
                            dedup_key="work:仙逆:1:first", source_kind="first",
                            status="planned")
        db.add(it); db.flush()
        t = SCPublishTask(list_item_id=it.id, work_key="work:仙逆", kind="first",
                          status="published", link_state="inactive", share_url=URL)
        db.add(t); db.flush()
        action, reuse = scv2.first_dedup_plan(
            db, work_key="work:仙逆", chat_id="-100123", dedup="work:仙逆:1:first")
        assert action == "revive", action
        assert reuse is not None and reuse.id == it.id
        # 对照：active 的仍占名额、skip
        t.link_state = "active"; db.flush()
        assert scv2.first_dedup_plan(
            db, work_key="work:仙逆", chat_id="-100123",
            dedup="work:仙逆:1:first") == ("skip", None)


def test_should_hold_suspicious_only_for_second_invalid_over_cap():
    """名额判定：只对『已是 suspicious 的第2次失效』且名额用尽才顺延。"""
    h = link_check.should_hold_suspicious
    assert h("invalid", "active", 20, 20) is False      # 第一次失效照常记录
    assert h("invalid", "suspicious", 0, 20) is False   # 名额未满照常转 inactive
    assert h("invalid", "suspicious", 19, 20) is False
    assert h("invalid", "suspicious", 20, 20) is True   # 名额用尽才顺延
    assert h("valid", "suspicious", 99, 20) is False
    assert h("unknown", "suspicious", 99, 20) is False


def test_apply_verdict_hold_suspicious_defers_and_refreshes_clock(env):
    """顺延时停在 suspicious、不复活，但刷新时间让间隔从本轮重新起算。"""
    S, _ = env
    with S() as db:
        t = _task(db, state="suspicious", age_days=3)
        old_updated = t.updated_at
        now = utcnow()
        out = link_check.apply_verdict(db, t, "invalid", now=now, hold_suspicious=True)
        assert out == {"changed": False, "state": "suspicious", "revived": False}
        assert t.link_state == "suspicious"
        # SQLite 读回是 naive datetime，统一转 UTC 再比
        assert as_utc(t.updated_at) >= as_utc(old_updated)
        # 名额释放后下一次失效才真正 inactive
        out2 = link_check.apply_verdict(db, t, "invalid", now=now)
        assert out2["state"] == "inactive" and out2["revived"] is True


def test_held_suspicious_item_does_not_revive_into_rotation(env):
    """顺延中的作品不算失效、不提前回轮巡池；名额释放后才 revive。"""
    from app import share_center_v2 as scv2
    from app.models import SCPushListItem, SCPublishTask
    S, _ = env
    with S() as db:
        it = SCPushListItem(list_id=1, work_key="work:仙逆", chat_id="-100123",
                            dedup_key="work:仙逆:1:first", source_kind="first",
                            status="planned")
        db.add(it); db.flush()
        t = SCPublishTask(list_item_id=it.id, work_key="work:仙逆", kind="first",
                          status="published", link_state="suspicious", share_url=URL)
        db.add(t); db.flush()
        assert scv2.first_dedup_plan(
            db, work_key="work:仙逆", chat_id="-100123",
            dedup="work:仙逆:1:first") == ("skip", None)  # suspicious 不是失效态

        hold = link_check.should_hold_suspicious("invalid", t.link_state, 20, 20)
        out = link_check.apply_verdict(db, t, "invalid", hold_suspicious=hold)
        assert out["state"] == "suspicious" and not out["revived"]
        assert scv2.first_dedup_plan(
            db, work_key="work:仙逆", chat_id="-100123",
            dedup="work:仙逆:1:first") == ("skip", None)  # 顺延仍不回池

        out2 = link_check.apply_verdict(db, t, "invalid", hold_suspicious=False)
        assert out2["revived"] and t.link_state == "inactive"
        action, reuse = scv2.first_dedup_plan(
            db, work_key="work:仙逆", chat_id="-100123",
            dedup="work:仙逆:1:first")
        assert action == "revive" and reuse is not None


def test_daily_cap_batches_revivals_instead_of_one_shot(env):
    """25 条连续失效：本轮只放 20 条回池，其余 5 条顺延到下一轮。"""
    S, _ = env
    cap = 20
    with S() as db:
        tasks = [_task(db, state="suspicious", work_key=f"work:剧{i}")
                 for i in range(cap + 5)]
        revived = 0
        deferred = 0
        for t in tasks:
            hold = link_check.should_hold_suspicious(
                "invalid", t.link_state, revived, cap)
            out = link_check.apply_verdict(db, t, "invalid", hold_suspicious=hold)
            if out.get("revived"):
                revived += 1
            elif hold:
                deferred += 1
        assert revived == cap
        assert deferred == 5
        assert sum(1 for t in tasks if t.link_state == "inactive") == cap
        assert sum(1 for t in tasks if t.link_state == "suspicious") == 5
