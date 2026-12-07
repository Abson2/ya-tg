"""v2.1.84 验收：求片/投稿强制 TMDB 关联 + 菜单频道/群跳转链接。

用户口径（2026-12-08）：
  - 必须通过 TMDB 关联提交，一条记录只代表一部作品；
  - 手填 ID 用 TMDB 官方名覆盖；无候选 / 限流 / 超时明确拒绝，不落库；
  - 后台加入监控也必须 TMDB 候选选定；
  - 菜单「官方频道 / 交流群组」点击后跳配置的链接，不是推送目标的 chat_id。
"""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import bot_listener as bl  # noqa: E402
from app import main  # noqa: E402
from app.models import MediaRequest, UserContribution  # noqa: E402

OFFICIAL = {"tmdb_id": 342667, "title": "傲风", "year": "2026",
            "media_type": "tv", "vote_average": 8.0}


@pytest.fixture
def env():
    from app.db import Base
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2184_tmdb_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'd.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    yield sessionmaker(bind=eng, autoflush=False)
    shutil.rmtree(d, ignore_errors=True)


def _no_candidates(db, query, media_type=""):
    async def inner(db, query, media_type=""):
        return []
    return inner(db, query, media_type)


async def _no_candidates_async(db, query, media_type=""):
    return []


async def _one_candidate(db, query, media_type=""):
    return [dict(OFFICIAL)]


async def _official_detail(tmdb_id, preferred="movie", db=None, scenario=None):
    class NotFound(Exception):
        pass
    if int(tmdb_id) == OFFICIAL["tmdb_id"]:
        return {"tmdb_id": OFFICIAL["tmdb_id"], "title": "傲风",
                "year": "2026", "media_type": "tv"}, "tv"
    raise NotFound("no such id")


def test_resolve_by_id_uses_official_title(monkeypatch):
    monkeypatch.setattr(bl.tmdb, "configured", lambda db: True)
    monkeypatch.setattr(bl.tmdb, "detail_by_id_any", _official_detail)
    out = asyncio.run(bl.resolve_official_work(None, tmdb_id=342667,
                                               query="傲风手写乱文本", media_type="tv"))
    assert out and out["tmdb_id"] == 342667
    assert out["official"] == "傲风"
    assert "傲风" in out["title"] and "手写" not in out["title"]


def test_resolve_rejects_missing_and_rate_limited(monkeypatch):
    monkeypatch.setattr(bl.tmdb, "configured", lambda db: True)

    async def none(tmdb_id, preferred="movie", db=None, scenario=None):
        raise RuntimeError("rate limited")

    monkeypatch.setattr(bl.tmdb, "detail_by_id_any", none)
    assert asyncio.run(bl.resolve_official_work(None, tmdb_id=999)) is None

    async def empty(db, q, mt=None, scenario=None):
        return []

    monkeypatch.setattr(bl.tmdb, "search", empty)
    assert asyncio.run(bl.resolve_official_work(None, query="不存在的剧")) is None


def test_resolve_multi_candidates_never_auto_pick(monkeypatch):
    monkeypatch.setattr(bl.tmdb, "configured", lambda db: True)

    async def two(db, q, mt=None, scenario=None):
        return [dict(OFFICIAL),
                {"tmdb_id": 999, "title": "另一部", "year": "2025",
                 "media_type": "tv"}]

    monkeypatch.setattr(bl.tmdb, "search", two)
    assert asyncio.run(bl.resolve_official_work(None, query="傲风")) is None


def test_bot_want_without_candidate_rejected(env, monkeypatch):
    monkeypatch.setattr(bl, "search_candidates", _no_candidates_async)
    with env() as db:
        action, _ = asyncio.run(bl.handle_text(
            db, "/求片 傲风", tg_user_id="u1", tg_username="tester"))
        assert action == "want_no_tmdb"
        assert db.scalars(select(MediaRequest)).all() == []


def test_bot_want_with_id_uses_official_name(env, monkeypatch):
    monkeypatch.setattr(bl, "validate_single_work_title",
                        lambda t: (t, ""))
    monkeypatch.setattr(bl, "resolve_official_work",
                        lambda db, **kw: asyncio.sleep(0, result=dict(
                            tmdb_id=342667, title="傲风（2026）",
                            official="傲风", year="2026",
                            media_type="tv", season=None)))
    with env() as db:
        action, reply = asyncio.run(bl.handle_text(
            db, "/求片 乱写标题 342667 1", tg_user_id="u2", tg_username="tester"))
        assert action == "want"
        row = db.scalars(select(MediaRequest)).one()
        assert row.tmdb_id == 342667
        assert row.title == "傲风（2026）"
        assert "乱写" not in row.title


def test_bot_contribute_link_only_rejected(env, monkeypatch):
    with env() as db:
        action, _ = asyncio.run(bl.handle_text(
            db, "/投稿 https://www.guangyapan.com/s/abc123",
            tg_user_id="u3", tg_username="tester"))
        assert action in ("contribute_no_tmdb", "contribute_bad_title")


def test_admin_requires_tmdb_id(env, monkeypatch):
    from pydantic import ValidationError
    with env() as db:
        # tmdb_id 必填：Pydantic 直接拒绝（更强的准入），或在显式传 0 时由端点拒绝
        with pytest.raises(ValidationError):
            main.MediaRequestInput(**{"title": "傲风"})
        for bad in (0, -1):
            with pytest.raises(HTTPException):
                asyncio.run(main.add_media_request(
                    main.MediaRequestInput(tmdb_id=bad), db))


def test_admin_uses_official_name(env, monkeypatch):
    monkeypatch.setattr(bl, "resolve_official_work",
                        lambda db, **kw: asyncio.sleep(0, result=dict(
                            tmdb_id=342667, title="傲风（2026）",
                            official="傲风", year="2026",
                            media_type="tv", season=None)))
    monkeypatch.setattr(main.tgto, "upsert_keyword",
                        lambda db, **kw: asyncio.sleep(0, result={"ok": False}))
    with env() as db:
        out = asyncio.run(main.add_media_request(
            main.MediaRequestInput(tmdb_id=342667, media_type="tv"), db))
        assert out["ok"] is True
        row = db.scalars(select(MediaRequest)).one()
        assert row.tmdb_id == 342667 and row.title == "傲风（2026）"


def test_menu_channel_link_uses_config(env, monkeypatch):
    """官方频道按钮必须返回配置的跳转链接，不是推送目标 chat_id。"""
    monkeypatch.setattr(bl.runtime_config, "get",
                        lambda db, key: "https://t.me/official_channel"
                        if key == "bot_required_channel_link" else "")
    with env() as db:
        text, keyboard = bl._menu_text(db, bl.CB_CHANNELS)
        assert "https://t.me/official_channel" in text
        urls = [b.get("url") for row in keyboard["inline_keyboard"] for b in row]
        assert "https://t.me/official_channel" in urls
        assert "-100" not in text


def test_menu_group_link_uses_config(env, monkeypatch):
    monkeypatch.setattr(bl.runtime_config, "get",
                        lambda db, key: "@chat_group"
                        if key == "bot_required_group_link" else "")
    with env() as db:
        text, keyboard = bl._menu_text(db, bl.CB_GROUPS)
        assert "https://t.me/chat_group" in text
        urls = [b.get("url") for row in keyboard["inline_keyboard"] for b in row]
        assert "https://t.me/chat_group" in urls
