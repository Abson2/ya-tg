"""v2.1.83 单作品提交治本回归。

线上根因（2026-12-07 23:05）：用户把手机里整段网盘目录复制发进 /求片，
Bot 原样当成一部作品落库，后台表格撑成十几行；采纳时整段文本还会写进白名单。
本文件锁住「求片 / 投稿 / 后台加入监控」三个入口都只收一部作品。
"""
import asyncio
import os
import shutil
import tempfile
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in str(__import__("sys").path):
    __import__("sys").path.insert(0, str(BACKEND))

from app import bot_listener as bl  # noqa: E402
from app.models import MediaRequest, UserContribution  # noqa: E402


@pytest.fixture
def env():
    from app.db import Base
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2183_submit_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'd.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    yield sessionmaker(bind=eng, autoflush=False)
    shutil.rmtree(d, ignore_errors=True)

# 线上 media_requests id=2 的 title 原文（只读实测 2026-12-07 23:05，341–379 字）
BULK_TITLE = (
    "22:12 11.3 KB/s 4G 4G 31 < 国产动漫 云盘〉更新整理>动漫〉国产动漫 更新时间 Y 00 "
    "傲风(2026){tmdb-342667} 2026-12-06 21:41 牧神记(2024){tmdb-236534} 2026-12-06 18:50 "
    "仙逆(2023){tmdb-223911} 2026-12-06 18:48 火旺(2026){tmdb-261305} 2026-12-06 17:03 "
    "凡人修仙传(2020){tmdb-106449} 2026-12-05 11:16 择日飞升(2026){tmdb-326695}"
)


def test_normal_single_work_titles_pass():
    for raw in ('傲风', '与君初相识·恰似故人归', 'The Blue Whisper', '仙逆 第3季'):
        title, err = bl.validate_single_work_title(raw)
        assert not err, (raw, err)
        assert title == raw


def test_online_bulk_text_is_rejected():
    title, err = bl.validate_single_work_title(BULK_TITLE)
    assert err, '线上整段网盘目录必须被拒绝'
    assert '一次只提交一部作品' in err


@pytest.mark.parametrize('raw', [
    '傲风 牧神记 仙逆',                       # 多个中文作品名挤一条
    '傲风(tmdb-342667)',                     # 系统内部标识
    '傲风 2026-12-06 21:41',                 # 网盘更新时间
    '22:12 11.3 KB/s 4G 4G 31',              # 手机状态栏
    '< 国产动漫 云盘〉更新整理>动漫',          # 路径面包屑
    '国产动漫 更新时间',                      # 列表表头
    '傲风' * 31,                             # 超长标题
])
def test_bulk_features_are_rejected(raw):
    _, err = bl.validate_single_work_title(raw)
    assert err, raw


def test_blank_title_passes_validator_but_entry_rejects_link_only():
    # 校验函数仍放行空标题（供非空标题复用），但 v2.1.84 入口已拒绝「只给链接」的投稿。
    title, err = bl.validate_single_work_title('   ')
    assert title == '' and err == ''


def test_bot_want_rejects_bulk_and_does_not_store(env):
    uid = 'v2183_want_bulk'
    with env() as db:
        before = db.scalars(select(
            MediaRequest.id).where(MediaRequest.tg_user_id == uid)).all()
        action, reply = asyncio.run(bl.handle_text(
            db, '/求片 ' + BULK_TITLE, tg_user_id=uid, tg_username='tester'))
        assert action == 'want_invalid', (action, reply)
        assert '一次只提交一部作品' in reply
        after = db.scalars(select(
            MediaRequest.id).where(MediaRequest.tg_user_id == uid)).all()
        assert after == before, '被拒绝的求片绝不能落库'
        db.rollback()


def test_bot_contribute_rejects_bulk_and_does_not_store(env):
    uid = 'v2183_contribute_bulk'
    text = '/投稿 ' + BULK_TITLE + ' https://www.guangyapan.com/s/abc123'
    with env() as db:
        before = db.scalars(select(
            UserContribution.id).where(UserContribution.tg_user_id == uid)).all()
        action, reply = asyncio.run(bl.handle_text(
            db, text, tg_user_id=uid, tg_username='tester'))
        assert action == 'contribute_bad_title', (action, reply)
        assert '一次只提交一部作品' in reply
        after = db.scalars(select(
            UserContribution.id).where(UserContribution.tg_user_id == uid)).all()
        assert after == before, '被拒绝的投稿绝不能落库'
        db.rollback()


def test_admin_add_want_rejects_bulk(env, monkeypatch):
    """v2.1.84：后台缺 tmdb_id 被模型拒绝；带 tmdb_id 时标题只认 TMDB 官方名。"""
    from pydantic import ValidationError
    from app import main
    from app.main import MediaRequestInput, add_media_request
    with env() as db:
        with pytest.raises(ValidationError):
            MediaRequestInput(title=BULK_TITLE)
        for bad in (0, -1):
            with pytest.raises(HTTPException) as raised:
                asyncio.run(add_media_request(MediaRequestInput(tmdb_id=bad), db))
            assert raised.value.status_code == 400
            assert 'TMDB' in str(raised.value.detail)

        monkeypatch.setattr(bl, 'resolve_official_work',
                            lambda db, **kw: asyncio.sleep(0, result=dict(
                                tmdb_id=342667, title='傲风（2026）',
                                official='傲风', year='2026',
                                media_type='tv', season=None)))
        monkeypatch.setattr(main.tgto, 'upsert_keyword',
                            lambda db, **kw: asyncio.sleep(0, result={'ok': False}))
        asyncio.run(add_media_request(
            MediaRequestInput(tmdb_id=342667, title=BULK_TITLE), db))
        row = db.scalars(select(MediaRequest)).one()
        assert row.tmdb_id == 342667 and row.title == '傲风（2026）'
        assert '网盘' not in row.title and BULK_TITLE[:10] not in row.title
        db.rollback()


def test_counterproof_db_accepts_bulk_without_guard(env):
    """反证：门禁一旦撤掉，底层 upsert 会把整段文本原样当成一部作品落库。"""
    uid = 'v2183_counterproof'
    with env() as db:
        row, created = bl.upsert_media_request(
            db, tg_user_id=uid, tg_username='tester', title=BULK_TITLE)
        db.flush()
        assert created and row.tmdb_id is None
        got = db.scalars(select(MediaRequest.title).where(
            MediaRequest.tg_user_id == uid)).one()
        assert got == BULK_TITLE, '底层确实会收整段文本，入口 TMDB 门禁不可撤'
        db.rollback()
