"""v2.1.89 第二处：分享中心总览趋势聚合首屏加速。

真机 2026-12-12：api_overview 独占 3649ms，其中 _aggregate_trend 2649ms。
根因：`select(SCPublishTask)` 全表实体化 10.8 万行（其中 106240 行 skipped），
再在 Python 里逐行看 status 要不要——而趋势只要 published/failed 两态、4 个时间列。

修法：status 过滤 + 4 列投影下推到 SQL（10.8 万 → 约 2 千行），不再建 ORM 实体。
分桶口径（时区 / day 视窗 / moment 三字段 fallback）逐字不变。

反证：旧口径会把 skipped 也实体化（白耗 2.6 秒）；新口径必须只取两态，
且 published/failed 的计数与分桶一个不差。
"""
import os
import shutil
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
os.environ.setdefault("APP_SECRET", "t" * 40)
os.environ.setdefault("ADMIN_PASSWORD", "testpass")

ROOT = Path(__file__).resolve().parents[1]
SC_SRC = (ROOT / "backend/app/share_center_v2.py").read_text(encoding="utf-8")


@pytest.fixture
def env():
    from app.db import Base
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2188t_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'v2188t.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng, autoflush=False)
    yield S, eng
    shutil.rmtree(d, ignore_errors=True)


def _task(db, status, *, published_at=None, updated_at=None):
    from app.models import SCPublishTask
    from app.utils import utcnow
    db.add(SCPublishTask(work_key="work:趋势测试", status=status,
                         published_at=published_at, updated_at=updated_at or utcnow(),
                         created_at=utcnow()))


def test_trend_counts_only_published_and_failed(env):
    S, _ = env
    from app.utils import utcnow
    from app.share_center_v2 import _aggregate_trend
    now = utcnow()
    with S() as db:
        for i in range(20):
            _task(db, "skipped")
        _task(db, "published", published_at=now)
        _task(db, "failed")
        db.commit()
    with S() as db:
        t = _aggregate_trend(db, period="day")
    total = sum(b["total"] for b in t["series"])
    pub = sum(b["published"] for b in t["series"])
    fail = sum(b["failed"] for b in t["series"])
    assert total == 2, t          # 20 条 skipped 一律不进趋势
    assert pub == 1 and fail == 1, t


def test_trend_sql_downpush_wired():
    """源码级锁：过滤+投影在 SQL 层，不再全表实体化。"""
    assert "for t in db.execute(select(" in SC_SRC
    assert "SCPublishTask.status, SCPublishTask.published_at," in SC_SRC
    assert ".where(SCPublishTask.status.in_(sorted(_trend_statuses)))" in SC_SRC
    assert "_trend_statuses = {\"published\"} | set(TREND_FAILED_STATUSES)" in SC_SRC
    assert "m = t._mapping" in SC_SRC
    # 反证：旧的全表实体化句式不得残留
    assert "for t in db.scalars(select(SCPublishTask)).all():" not in SC_SRC
