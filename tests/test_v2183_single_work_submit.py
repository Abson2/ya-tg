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


def test_blank_title_passes_for_link_only_contribution():
    # 只给光鸭链接的投稿靠 share_url 当标题，校验函数把空标题放行给调用方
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


def test_admin_add_want_rejects_bulk(env):
    from app.main import MediaRequestInput, add_media_request
    with env() as db:
        with pytest.raises(HTTPException) as raised:
            asyncio.run(add_media_request(MediaRequestInput(title=BULK_TITLE), db))
        assert raised.value.status_code == 400
        assert '一次只提交一部作品' in str(raised.value.detail)
        db.rollback()


def test_counterproof_old_logic_would_store_bulk(env, monkeypatch):
    """反证：把校验退回「永远通过」，同一段文本会照旧落库。"""
    async def no_candidates(db, query, media_type=''):
        return []

    monkeypatch.setattr(bl, 'validate_single_work_title', lambda t: (t, ''))
    monkeypatch.setattr(bl, 'search_candidates', no_candidates)
    uid = 'v2183_counterproof'
    with env() as db:
        action, _ = asyncio.run(bl.handle_text(
            db, '/求片 ' + BULK_TITLE, tg_user_id=uid, tg_username='tester'))
        assert action == 'want', action
        rows = db.scalars(select(
            MediaRequest.id).where(MediaRequest.tg_user_id == uid)).all()
        assert rows, '旧逻辑下整段文本确实会被当成一部作品落库'
        db.rollback()
