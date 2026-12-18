"""v2.1.89 验收：分享中心调度周期可配 + 旧队列 sent 的 skipped 空转闭环。

线上事故（2026-12-19，v2.1.88）：
  1. 分享中心调度在 `main.py` lifespan 里**硬编码** `seconds=5`。单轮实跑远超 5 秒
     （建分享/提交是联网操作，整轮硬上限 180 秒），于是每 5 秒被 APScheduler 打一次
     `skipped: maximum number of running instances reached`，容器持续烧满 1 核。
     容器内手工改 60 秒后日志立刻干净、CPU 回落到 2.8%–30.9% —— 但改动只在容器
     可写层，重建即丢，必须落回仓库源码。
  2. 19.1 万条 skipped 发布任务的残余产生源：plan 侧 `_SlotIndex` 与 dispatch 侧
     「已 sent = 永不重发」判据不同源 —— 旧队列行 `sent`、资源分享已非 active（或
     无 share_url）且 v2 侧没有任何失效证据时，plan 判名额空闲 → 建新任务 → dispatch
     判 already_sent → 标 skipped → skipped 不占名额 → 下一轮再建，每周期一条永不收敛。

修法：
  ① `runtime_config.share_center_interval_seconds` 注册（默认 60，下限 10）；
     `_share_center_trigger` / `_schedule_share_center_job`（replace_existing 热更新）；
     保存端点 `/api/queue/schedule` 带 `sc_interval_seconds` 立即生效。
  ② `_legacy_sent_blocked_pairs` 批量算出「dispatch 必 skip」的 (work_key, chat_id)，
     `_SlotIndex` 判为 SLOT_VALID（名额占用）→ plan 不再为注定被 skip 的组合建任务。
     有 v2 失效证据的组合仍走失效回池重推（v2.1.80/v2.1.86 口径不变）。
"""
import os
import shutil
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
MAIN_SRC = (ROOT / "backend/app/main.py").read_text(encoding="utf-8")
SC2_SRC = (ROOT / "backend/app/share_center_v2.py").read_text(encoding="utf-8")
RC_SRC = (ROOT / "backend/app/runtime_config.py").read_text(encoding="utf-8")
APP = (ROOT / "frontend/src/App.vue").read_text(encoding="utf-8")


@pytest.fixture
def env():
    from app.db import Base
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2189_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'v.db')}")
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng, autoflush=False)
    yield S, eng
    eng.dispose()
    shutil.rmtree(d, ignore_errors=True)


def _resource(db, *, file_id="f1", tmdb_id=1, title="Show"):
    from app.models import Resource
    import json
    r = Resource(
        file_id=file_id, name=f"{title}.S01E01.mkv", ext=".mkv", size=100, utime=1,
        identify_status="identified", media_type="tv", tmdb_id=tmdb_id,
        media_title=title, path_hint=f"{title} (2024)",
        share_dir_id=f"dir_{file_id}", share_scope="series_dir", share_dir_name=title,
        genres=json.dumps([{"id": 18, "name": "Drama"}]),
        poster_path="/poster.jpg",
    )
    db.add(r)
    db.commit()
    return r


def _channel(db, chat_id="-1001"):
    from app.models import Bot, Channel
    bot = Bot(name="b", token="enc", enabled=True)
    db.add(bot)
    db.flush()
    ch = Channel(bot_id=bot.id, name="g", chat_id=chat_id, enabled=True, kind="group")
    db.add(ch)
    db.commit()
    return ch


def _queue(db, res, ch, status="sent"):
    from app.models import QueueItem
    q = QueueItem(resource_id=res.id, channel_id=ch.id, status=status)
    db.add(q)
    db.commit()
    return q


def _v2_task(db, *, wk, link_state, task_status="published",
             share_url="", status="planned", chat="-1001", dedup="d"):
    from app.models import SCPublishTask, SCPushListItem
    it = SCPushListItem(list_id=1, work_key=wk, chat_id=chat,
                        dedup_key=dedup, source_kind="first", status=status)
    db.add(it)
    db.flush()
    t = SCPublishTask(list_item_id=it.id, work_key=wk, kind="first",
                      status=task_status, link_state=link_state,
                      share_url=share_url)
    db.add(t)
    db.commit()
    return it, t


def _wkey(res):
    from app import utils
    return utils.work_group_key(res)


# ---------------------------------------------------------------------------
# ① 调度周期：可配 + 热更新（不再硬编码 5 秒）
# ---------------------------------------------------------------------------
def test_default_interval_is_60(env):
    from app import main
    S, _ = env
    with S() as db:
        assert main._share_center_trigger(db) == ("interval", {"seconds": 60})


def test_interval_reads_config_and_clamps(env):
    from app import main, runtime_config
    S, _ = env
    with S() as db:
        runtime_config.set_many(db, {"share_center_interval_seconds": "120"})
        db.commit()
        assert main._share_center_trigger(db) == ("interval", {"seconds": 120})
        # 下限 10：再小就是把「一轮没跑完下一轮又到」的病根留回来
        runtime_config.set_many(db, {"share_center_interval_seconds": "3"})
        db.commit()
        assert main._share_center_trigger(db) == ("interval", {"seconds": 10})
        # 非法值回落默认 60
        runtime_config.set_many(db, {"share_center_interval_seconds": "abc"})
        db.commit()
        assert main._share_center_trigger(db) == ("interval", {"seconds": 60})


def test_default_config_key_registered():
    """默认值必须在 DEFAULTS 注册，否则 set_many 会直接静默忽略这个键。"""
    assert '"share_center_interval_seconds": ("share_center_interval_seconds", "60")' in RC_SRC


def test_no_hardcoded_5_seconds_left():
    """源码锁：硬编码 seconds=5 的分享中心调度必须彻底消失。"""
    assert 'seconds=5, id="share_center"' not in MAIN_SRC
    assert '"interval", seconds=5' not in MAIN_SRC
    assert "_schedule_share_center_job(share_center_trigger)" in MAIN_SRC


def test_schedule_helper_hot_updates_same_job_id():
    from app import main

    class _StubScheduler:
        def __init__(self):
            self.calls = []

        def add_job(self, fn, trigger, **kw):
            self.calls.append((fn, trigger, kw))

    stub = _StubScheduler()
    orig = main.scheduler
    main.scheduler = stub
    try:
        main._schedule_share_center_job(("interval", {"seconds": 45}))
    finally:
        main.scheduler = orig
    assert len(stub.calls) == 1
    fn, trigger, kw = stub.calls[0]
    assert fn is main._job_share_center
    assert trigger == "interval"
    assert kw["seconds"] == 45
    assert kw["id"] == "share_center"
    assert kw["max_instances"] == 1
    assert kw["replace_existing"] is True


def test_schedule_save_writes_and_hot_updates(env, monkeypatch):
    from app import main
    from app.main import QueueScheduleInput
    S, _ = env
    called = {}
    monkeypatch.setattr(main, "_schedule_queue_worker", lambda trig: called.setdefault("q", trig))
    monkeypatch.setattr(main, "_schedule_share_center_job",
                        lambda trig=None: called.setdefault("sc", trig))
    with S() as db:
        main.queue_schedule_save(QueueScheduleInput(
            interval_seconds=30, cron="", send_delay=2, sc_interval_seconds=120), db=db)
        assert main.runtime_config.get(db, "share_center_interval_seconds") == "120"
        assert called.get("sc") == ("interval", {"seconds": 120})
        # GET 同步返回新值
        got = main.queue_schedule_get(db=db)
        assert got["sc_interval_seconds"] == 120
        assert got["sc_default_interval"] == 60


def test_schedule_save_without_sc_key_keeps_existing(env, monkeypatch):
    """旧前端/旧调用方不传 sc_interval_seconds → 不得覆盖已有配置。"""
    from app import main, runtime_config
    from app.main import QueueScheduleInput
    S, _ = env
    called = {}
    monkeypatch.setattr(main, "_schedule_queue_worker", lambda trig: called.setdefault("q", trig))
    monkeypatch.setattr(main, "_schedule_share_center_job",
                        lambda trig=None: called.setdefault("sc", trig))
    with S() as db:
        runtime_config.set_many(db, {"share_center_interval_seconds": "120"})
        db.commit()
        main.queue_schedule_save(QueueScheduleInput(
            interval_seconds=30, cron="", send_delay=2), db=db)
        assert runtime_config.get(db, "share_center_interval_seconds") == "120"
        assert "sc" not in called


def test_frontend_has_sc_interval_field():
    assert "sc_interval_seconds" in APP
    assert "分享中心每" in APP


# ---------------------------------------------------------------------------
# ② 旧队列 sent 且无失效证据 → 名额视同占用，plan 不再空转建注定被 skip 的任务
# ---------------------------------------------------------------------------
def test_old_sent_without_v2_evidence_is_blocked(env):
    from app import share_center_v2 as sc2
    S, _ = env
    with S() as db:
        res = _resource(db)
        ch = _channel(db)
        _queue(db, res, ch, "sent")
        blocked = sc2._legacy_sent_blocked_pairs(db)
        assert (_wkey(res), "-1001") in blocked


def test_sent_with_invalid_evidence_is_not_blocked(env):
    """有 v2 失效证据 → 走失效回池重推，不能被拦死（v2.1.80/v2.1.86 口径）。"""
    from app import share_center_v2 as sc2
    S, _ = env
    with S() as db:
        res = _resource(db)
        ch = _channel(db)
        _queue(db, res, ch, "sent")
        _v2_task(db, wk=_wkey(res), link_state="inactive",
                 task_status="published", share_url="https://x/s/old", dedup="inv")
        assert (_wkey(res), "-1001") not in sc2._legacy_sent_blocked_pairs(db)


def test_valid_link_overrides_invalid_evidence(env):
    """混着一条仍有效链接 → 不算失效证据 → 照旧占名额（与 dispatch 判据同源）。"""
    from app import share_center_v2 as sc2
    S, _ = env
    with S() as db:
        res = _resource(db)
        ch = _channel(db)
        _queue(db, res, ch, "sent")
        wk = _wkey(res)
        _v2_task(db, wk=wk, link_state="inactive",
                 task_status="published", share_url="https://x/s/old", dedup="inv")
        _v2_task(db, wk=wk, link_state="active",
                 task_status="published", share_url="https://x/s/new", dedup="ok")
        assert (wk, "-1001") in sc2._legacy_sent_blocked_pairs(db)


def test_pending_queue_not_blocked(env):
    from app import share_center_v2 as sc2
    S, _ = env
    with S() as db:
        res = _resource(db)
        ch = _channel(db)
        _queue(db, res, ch, "pending")
        assert sc2._legacy_sent_blocked_pairs(db) == set()


def test_slot_index_blocks_revive_loop(env):
    """核心回归：item + 全 skipped 任务 + 旧队列 sent 无证据。

    旧行为（不传 blocked_pairs 视同旧口径）判 SLOT_INVALID → plan revive 建新任务 →
    dispatch skip → 下一轮再来，永不收敛；新行为判 SLOT_VALID → plan 直接跳过。
    """
    from app import share_center_v2 as sc2
    from app.models import SCPublishTask
    S, _ = env
    with S() as db:
        res = _resource(db)
        ch = _channel(db)
        _queue(db, res, ch, "sent")
        wk = _wkey(res)
        it, t = _v2_task(db, wk=wk, link_state="unknown", task_status="skipped",
                         share_url="", dedup=f"{wk}:1:first")
        # 再堆一条历史 skipped，模拟已空转多轮
        db.add(SCPublishTask(list_item_id=it.id, work_key=wk, kind="first",
                             status="skipped", link_state="unknown"))
        db.commit()
        live = {wk}
        # 新口径：blocked_pairs 自动算出 → 名额占用
        idx = sc2._SlotIndex(db, live_keys=live)
        assert idx.state(wk, "-1001")[0] == sc2.SLOT_VALID
        action, _reuse = sc2.first_dedup_plan(
            db, work_key=wk, chat_id="-1001", dedup=f"{wk}:1:first", index=idx)
        assert action == "skip"
        # 反证：把 blocked_pairs 关掉（= 旧口径）立刻退回 SLOT_INVALID → revive 空转
        idx_old = sc2._SlotIndex(db, live_keys=live, blocked_pairs=set())
        assert idx_old.state(wk, "-1001")[0] == sc2.SLOT_INVALID
        action_old, _ = sc2.first_dedup_plan(
            db, work_key=wk, chat_id="-1001", dedup=f"{wk}:1:first", index=idx_old)
        assert action_old == "revive"


def test_revivable_pair_still_revives(env):
    """反向护栏：有失效证据的组合仍能被 plan 复活重排（不能把失效回池一起堵死）。"""
    from app import share_center_v2 as sc2
    S, _ = env
    with S() as db:
        res = _resource(db)
        ch = _channel(db)
        _queue(db, res, ch, "sent")
        wk = _wkey(res)
        it, _t = _v2_task(db, wk=wk, link_state="inactive", task_status="published",
                          share_url="https://x/s/old", dedup=f"{wk}:1:first")
        idx = sc2._SlotIndex(db, live_keys={wk})
        # 快照 item 的 chat_id 必须与渠道 chat_id 对齐（_v2_task 默认 -1001）
        assert idx.state(wk, "-1001")[0] in (sc2.SLOT_INVALID, sc2.SLOT_NONE)
        action, _ = sc2.first_dedup_plan(
            db, work_key=wk, chat_id="-1001", dedup=f"{wk}:1:first", index=idx)
        assert action in ("revive", "create")


def test_slot_index_wires_blocked_pairs_in_source():
    """源码锁：blocked_pairs 必须在 state() 里参与判定，且默认自动计算。"""
    assert "self.blocked_pairs = (" in SC2_SRC
    assert "if key in self.blocked_pairs:" in SC2_SRC
    assert "_legacy_sent_blocked_pairs(db)" in SC2_SRC
