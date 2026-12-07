"""v2.1.83 批量清理验收：清理只删 ya-tg 本地记录，删除才联动。

用户口径（2026-12-07 23:30）：
  清理 = 只清本项目记录，不碰 TgtoDrive 白名单、不连带转存记录；
  删除 = 保留原有联动语义（求片移除白名单、投稿连带转存记录）。
"""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import main  # noqa: E402
from app.models import AuditLog, MediaRequest, UserContribution, UserFeedback  # noqa: E402


@pytest.fixture
def env():
    from app.db import Base
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2184_clean_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'd.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    yield sessionmaker(bind=eng, autoflush=False)
    shutil.rmtree(d, ignore_errors=True)


def _wants(db, n=3, status="synced"):
    rows = []
    for i in range(n):
        r = MediaRequest(title=f"作品{i}", status=status,
                         tg_user_id="u1", tg_username="tester")
        db.add(r)
        rows.append(r)
    db.commit()
    return rows


def test_batch_ids_dedup_invalid_and_cap():
    out = main._batch_ids(list(range(1, 130)) + [3, -1, 0])
    assert len(out) == 100
    assert out[:3] == [1, 2, 3]
    assert out[-1] == 100


def test_batch_clean_wants_only_local_records(env, monkeypatch):
    called = []

    async def fake_remove(db, **kw):
        called.append(kw)
        return {"changed": True}

    monkeypatch.setattr(main.tgto, "remove_keyword", fake_remove)
    with env() as db:
        ids = [r.id for r in _wants(db)]
        out = main.batch_clean_media_requests(main.BatchIdsInput(ids=ids), db)
        assert out == {"ok": True, "cleaned": 3}
        assert not db.scalars(select(MediaRequest).where(MediaRequest.id.in_(ids))).all()
        assert called == [], "批量清理绝不能调用白名单联动"
        acts = db.scalars(select(AuditLog.action).where(
            AuditLog.action == "media_request_cleaned")).all()
        assert len(acts) == 3


def test_single_delete_still_removes_keyword(env, monkeypatch):
    """反证：单条「删除」仍保留白名单联动，与「清理」明确区分。"""
    called = []

    async def fake_remove(db, **kw):
        called.append(kw)
        return {"changed": True}

    monkeypatch.setattr(main.tgto, "remove_keyword", fake_remove)
    with env() as db:
        row = _wants(db, 1)[0]
        out = asyncio.run(main.delete_media_request(row.id, db))
        assert out["keyword_removed"] is True
        assert len(called) == 1


def test_batch_clean_contributions_does_not_touch_restore(env, monkeypatch):
    calls = []

    def spy(db, cid):
        calls.append(cid)
        return None

    monkeypatch.setattr(main.contribution_restore, "restore_for", spy)
    with env() as db:
        c = UserContribution(title="作品", content="", share_url="",
                             tg_user_id="u1", tg_username="tester")
        db.add(c)
        db.commit()
        out = main.batch_clean_contributions(main.BatchIdsInput(ids=[c.id]), db)
        assert out == {"ok": True, "cleaned": 1}
        assert db.get(UserContribution, c.id) is None
        assert calls == [], "批量清理不得连带删转存记录"


def test_batch_clean_feedbacks(env):
    with env() as db:
        f = UserFeedback(content="留言", tg_user_id="u1", tg_username="tester")
        db.add(f)
        db.commit()
        out = main.batch_clean_feedbacks(main.BatchIdsInput(ids=[f.id]), db)
        assert out == {"ok": True, "cleaned": 1}
        assert db.get(UserFeedback, f.id) is None
        acts = db.scalars(select(AuditLog.action).where(
            AuditLog.action == "feedback_cleaned")).all()
        assert len(acts) == 1


def test_batch_clean_ignores_missing_ids(env):
    with env() as db:
        out = main.batch_clean_media_requests(
            main.BatchIdsInput(ids=[999999, -1, 0]), db)
        assert out == {"ok": True, "cleaned": 0}
