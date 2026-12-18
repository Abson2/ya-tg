"""v2.1.89：资源库聚合接口首屏加速——v2 分享任务过滤下推到 SQL。

真机 2026-12-12：刷新/进页面要很久才出数据。实测首屏 8 接口里
`library/series` 独占 1.6 秒（其余全部 <10ms）。分段计时：
  - v2 任务预加载 412ms：sc_publish_tasks 共 108469 行，其中 106240 行 skipped
    （12-09 死循环产物），对「已建链/已推送」判定零贡献，却全表拉回 Python 再逐行 if。
  - resources 投影 442ms + 行转 NS 213ms（作品墙必需数据，本版不动）。

修法：把下方 Python 判据的同一条件（有 active 链接 OR published）下推到 SQL WHERE，
真机拉回行数 108469 → 2001；Python 判据原样保留作二次确认，语义逐字不变。

反证：旧口径全表拉取在 10 万 skipped 白耗 400ms；新口径必须靠 SQL 过滤，
且不得漏掉任何「有 active 链接 / published」的任务。
"""
import os
import shutil
import sys
import tempfile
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
MAIN_SRC = (ROOT / "backend/app/main.py").read_text(encoding="utf-8")


@pytest.fixture
def env():
    from app.db import Base
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2188_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'v2188.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng, autoflush=False)
    yield S, eng
    shutil.rmtree(d, ignore_errors=True)


def _res(db, file_id, title):
    from app.models import Resource
    db.add(Resource(file_id=file_id, name=f"{title}.mkv", ext=".mkv", size=1, utime=1,
                    identify_status="identified", media_type="movie", media_title=title,
                    path_hint=f"{title} (2022)", share_dir_name=f"{title} (2022)",
                    share_dir_id=file_id, share_status="not_created"))


def _task(db, work_key, *, status, link_state="", share_url=""):
    from app.models import SCPublishTask
    db.add(SCPublishTask(work_key=work_key, status=status,
                         link_state=link_state, share_url=share_url))


def _series(env):
    from app.main import library_series
    S, _ = env
    with S() as db:
        return {r["key"]: r for r in library_series(db=db)}


def test_active_link_and_published_survive_sql_filter(env):
    """有 active 链接 / published 的任务必须仍然被识别（不得被 SQL 过滤误伤）。"""
    S, _ = env
    with S() as db:
        _res(db, "f1", "甲")
        _res(db, "f2", "乙")
        _res(db, "f3", "丙")
        _task(db, "work:甲", status="submitted", link_state="active",
              share_url="https://www.guangyapan.com/s/a")
        _task(db, "work:乙", status="published", link_state="active",
              share_url="https://www.guangyapan.com/s/b")
        # 丙只有 skipped + 失效链接，不该被判已分享/已推送
        _task(db, "work:丙", status="skipped", link_state="inactive",
              share_url="https://www.guangyapan.com/s/c")
        db.commit()
    rows = _series(env)
    assert rows["work:甲"]["share_status"] == "active"
    assert rows["work:甲"]["share_url"] == "https://www.guangyapan.com/s/a"
    assert rows["work:乙"]["pushed"] is True
    assert rows["work:乙"]["share_status"] == "active"
    assert rows["work:丙"]["share_status"] != "active"
    assert rows["work:丙"]["pushed"] is False


def test_mass_skipped_do_not_leak_into_badges(env):
    """大量 skipped（真机 10 万条）即使带 share_url 也不能让作品显示已建链。"""
    S, _ = env
    with S() as db:
        _res(db, "f1", "甲")
        for i in range(200):
            _task(db, "work:甲", status="skipped", link_state="inactive",
                  share_url=f"https://www.guangyapan.com/s/dead{i}")
        db.commit()
    rows = _series(env)
    g = rows["work:甲"]
    assert g["share_status"] != "active", g
    assert g["pushed"] is False, g


def test_sql_where_downpush_wired():
    """源码级锁：过滤必须在 SQL 层，且保留 Python 二次判据。"""
    assert "_has_active_url = and_(" in MAIN_SRC
    assert ".where(or_(_has_active_url, _SPT.status == \"published\"))" in MAIN_SRC
    # Python 二次确认仍在（防脏值）
    assert 'if url and str(t.link_state or "") == "active":' in MAIN_SRC
    assert 'if str(t.status or "") == "published":' in MAIN_SRC
    assert "from sqlalchemy import and_, case, func, or_, select" in MAIN_SRC
