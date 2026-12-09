"""v2.1.86 验收：失效回池作品不再每 5 秒 revive→skip 空转死循环。

线上事故（2026-12-09，v2.1.85）：
  今日 31096 条任务 100% 是 skipped，0 发布；全是仙逆/大主宰两部各 ~1.5 万条。
  根因是两条口径打架：
    · plan 侧 `_SlotIndex` 把「链接失效(inactive/cleaned)」判 SLOT_INVALID → revive
      建新 planned 任务（v2.1.80 失效回池口径）；
    · dispatch 侧 `already_sent` 只看旧表 `push_queue.status=='sent'`（失效时从不
      回写该行）→ skip（v2.1.6 防双推口径）；
    · skipped 不在 ACTIVE_TASK_STATUS、不占名额 → 下一轮又判 SLOT_INVALID → 再 revive
      → 每 5 秒一条，配合 `_SlotIndex._build()` 全量实体化 8 万+ 行 → 61% CPU 卡死。

修法三处（本文件逐条锁死 + 反证）：
  ① `_work_has_invalid_share_evidence()`：只有 v2 明确判失效且无有效链接才算失效证据。
  ② dispatch 建链前 / submit 两处 already_sent 凭失效证据放行，否则照旧 skip。
  ③ `_SlotIndex._build()` join 层排除零贡献终态（skipped/cancelled/cleaned）。

红线：泰迪熊2双推不能复发——链接**仍有效**或无 v2 链接记录时照旧 skip。
"""
import os
import shutil
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
SC2_SRC = (ROOT / "backend/app/share_center_v2.py").read_text(encoding="utf-8")


@pytest.fixture
def env():
    from app.db import Base
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2186_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'v.db')}")
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng, autoflush=False)
    yield S, eng
    eng.dispose()
    shutil.rmtree(d, ignore_errors=True)


def _task(S, *, wk, link_state, task_status="published",
          status="planned", share_url="", chat="-1001", tag=""):
    """造一条 first 来源的 v2 任务；tag 用于让同 work_key 多条的 dedup_key 不撞。"""
    from app.models import SCPublishTask, SCPushListItem
    with S() as db:
        it = SCPushListItem(list_id=1, work_key=wk, chat_id=chat,
                            dedup_key=f"revived:{wk}:{link_state}:{tag}",
                            source_kind="first", status=status)
        db.add(it)
        db.flush()
        t = SCPublishTask(list_item_id=it.id, work_key=wk, kind="first",
                          status=task_status, link_state=link_state,
                          share_url=share_url)
        db.add(t)
        db.commit()
        return it.id, t.id


# ---------------------------------------------------------------------------
# ① 判据函数：只在「v2 明确判失效且无有效链接」时为 True
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("state,expected", [
    ("active", False),         # 有效链接 → 真已推送 → 无失效证据 → 照旧 skip
    ("suspicious", False),     # 第1次失效未确认，仍算有效（防抖）
    ("inactive", True),        # 光鸭实测失效 → 有失效证据 → 放行重建
    ("cleaned", True),         # 清理作废 → 有失效证据
    ("invalid", True),         # 无效推送 → 有失效证据
])
def test_invalid_evidence_matches_link_ok(env, state, expected):
    """判据与 link_ok 同源：只有 INVALID_LINK_STATES 才算失效证据。"""
    from app import share_center_v2 as sc2
    S, _ = env
    wk = "work:测试A"
    _task(S, wk=wk, link_state=state, share_url="https://x/s/1")
    with S() as db:
        assert sc2._work_has_invalid_share_evidence(db, wk) is expected


def test_no_v2_task_is_not_invalid_evidence(env):
    """反证（泰迪熊2红线）：老库无 v2 链接任务 → 无失效证据 → 照旧 skip。"""
    from app import share_center_v2 as sc2
    S, _ = env
    with S() as db:
        assert sc2._work_has_invalid_share_evidence(db, "work:泰迪熊2") is False


def test_mixed_valid_and_invalid_is_not_evidence(env):
    """混着一条有效链接时名额仍被占（SLOT_VALID）→ 不算失效证据，不重推。"""
    from app import share_center_v2 as sc2
    S, _ = env
    wk = "work:混合"
    _task(S, wk=wk, link_state="inactive", share_url="https://x/s/old", tag="a")
    _task(S, wk=wk, link_state="active", share_url="https://x/s/new", tag="b")
    with S() as db:
        assert sc2._work_has_invalid_share_evidence(db, wk) is False


def test_exclude_task_id_used_in_submit_stage(env):
    """submit 阶段必须排除当前任务自己，否则刚建的新链会被误认成有效链接。"""
    from app import share_center_v2 as sc2
    S, _ = env
    wk = "work:重建中"
    _task(S, wk=wk, link_state="inactive", share_url="https://x/s/old", tag="a")
    new_task_id = _task(S, wk=wk, link_state="active",
                        share_url="https://x/s/new", tag="b")[1]

    with S() as db:
        # 不排除 → 看到新链 → 误判无失效证据 → 会 skip（漏推）
        assert sc2._work_has_invalid_share_evidence(db, wk) is False
        # 排除当前任务 → 只剩 inactive 旧链 → 有失效证据 → 放行重推
        assert sc2._work_has_invalid_share_evidence(
            db, wk, exclude_task_id=new_task_id) is True


# ---------------------------------------------------------------------------
# ② dispatch 两处 already_sent 判据已改为失效证据（源码级锁死）
# ---------------------------------------------------------------------------
def test_dispatch_uses_revived_guard():
    """建链前 already_sent 必须叠加失效证据判据。"""
    assert "sent_but_revived" in SC2_SRC
    assert "_work_has_invalid_share_evidence(" in SC2_SRC


def test_submit_guard_excludes_current_task():
    """submit 阶段并发兜底必须 exclude 当前任务，否则重推被误 skip。"""
    block = SC2_SRC[SC2_SRC.index("队列行复用：同一"):SC2_SRC.index('q.status = "pending"',
                                                              SC2_SRC.index("队列行复用：同一"))]
    assert "exclude_task_id=int(task.id or 0)" in block
    assert "_work_has_invalid_share_evidence" in block


def test_counterproof_old_logic_would_skip_revived():
    """反证：旧口径（只看 push_queue.status==sent）确实会把失效回池判成 skip。"""
    assert 'and str(existing_q.status or "") == "sent"' in SC2_SRC
    assert "and not sent_but_revived" in SC2_SRC


# ---------------------------------------------------------------------------
# ③ _SlotIndex join 层过滤零贡献终态
# ---------------------------------------------------------------------------
def test_low_signal_statuses_defined():
    from app import share_center_v2 as sc2
    assert {"skipped", "cancelled"}.issubset(sc2.LOW_SIGNAL_TASK_STATUSES)
    assert sc2.CLEANED_TASK_STATUS in sc2.LOW_SIGNAL_TASK_STATUSES
    assert sc2.INVALID_TASK_STATUS not in sc2.LOW_SIGNAL_TASK_STATUSES


def test_slot_index_ignores_mass_skipped(env):
    """堆积的 skipped 不改变槽位判定，且索引根本不加载它们。"""
    from app import share_center_v2 as sc2
    from app.models import SCPublishTask, SCPushListItem
    S, _ = env
    wk = "work:海量跳过"
    with S() as db:
        it = SCPushListItem(list_id=1, work_key=wk, chat_id="-1001",
                            dedup_key="x", source_kind="first", status="planned")
        db.add(it)
        db.flush()
        for _ in range(50):
            db.add(SCPublishTask(list_item_id=it.id, work_key=wk, kind="first",
                                 status="skipped", link_state="unknown"))
        db.commit()
    with S() as db:
        idx = sc2._SlotIndex(db, live_keys={wk})
        state, reuse = idx.state(wk, "-1001")
        assert state == sc2.SLOT_INVALID
        assert reuse is not None
        assert all(s != "skipped" for states in idx._states.values()
                   for (s, _link, _retry) in states)


def test_slot_index_still_sees_active_task(env):
    """过滤不能误伤在途任务——planned 仍要判 SLOT_ACTIVE 占位。"""
    from app import share_center_v2 as sc2
    S, _ = env
    wk = "work:在途"
    _task(S, wk=wk, link_state="unknown", task_status="planned")
    with S() as db:
        idx = sc2._SlotIndex(db, live_keys={wk})
        assert idx.state(wk, "-1001")[0] == sc2.SLOT_ACTIVE
