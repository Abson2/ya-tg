"""v2.1.79 验收：历史 pending_visible「B 库已改名、DB 未回写」自愈。

真机事故（2026-11-24 / 11-26，百炼成神 / 纳妾记）：文件在 B 库早已按英文名
改名成功，但 `mirror_files.target_name` 为空、`rename_status=pending_visible`，
镜像同步页长期挂 3 条「待改名」假待办。

根因：rename_mirror_files 只用 `_lookup_b_file()` 按 target_name / 中文 file_name
在 B 库列目录里找；B 库文件已改英文名，中文原名自然找不到 → 被提前标 pending_visible，
永远走不到下面「B 库当前已是目标英文名 → _mark_rename_done 自愈」的分支。

修复：可见性判定加入按 `target_file_id` 命中 B 库实列；命中后交给已有的
「cur == 目标名 → 只回写状态、不重复调 rename」分支收敛为 done。

本文件锁死：
  ① 按 fileId 命中已改名文件 → 自愈为 done，target_name 回写目标英文名，不发 rename；
  ② fileId 不在 B 库实列、名字也找不到 → 仍标 pending_visible（真不可见不能瞎改）；
  ③ B 库文件仍是中文名（真没改名）→ 按 fileId 命中后照常发 rename，不能误判 done；
  ④ 目标名被别的文件占用 → 不能因为 fileId 命中就把别的文件认成自己的。
"""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
os.environ.setdefault("APP_SECRET", "t" * 40)
os.environ.setdefault("ADMIN_PASSWORD", "testpass")

ROOT = Path(__file__).resolve().parents[1]
A_ROOT, B_ROOT = "A_ROOT", "B_ROOT"
A_WORK, B_WORK = "A_WORK", "B_WORK"
WORK = "百炼成神 (2022) {tmdb-213791}"
ZH_NAME = "百炼成神.2022.S01E42.第42集.2160p.WEB-DL.SDR.H.265.10-bit.25fps.AAC 2.0-DDHDTV.mp4"
ENG = "Apotheosis"
EN_NAME = "Apotheosis.2022.S01E42.第42集.2160p.WEB-DL.SDR.H.265.10-bit.25fps.AAC 2.0-DDHDTV.mp4"
B_FILE = "BF1"


@pytest.fixture
def env():
    from app.db import Base
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2179_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'd.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng, autoflush=False)
    yield S, eng
    shutil.rmtree(d, ignore_errors=True)


class FakeAPI:
    """假光鸭客户端：B 库实列由 b_files 决定；rename_file 记录调用。"""

    b_files: list = []
    rename_calls: list = []

    def __init__(self, db):
        # rename_mirror_files 内部执行 api = GuangYaWebFiles(db)，patch 后需接住 db
        self.db = db

    @classmethod
    def reset(cls, files=None):
        cls.b_files = [dict(f) for f in (files or [])]
        cls.rename_calls = []

    async def list_files(self, parent_id="", page=0, page_size=50):
        if page == 0:
            return {"list": [dict(f) for f in self.b_files],
                    "total": len(self.b_files)}
        return {"list": [], "total": len(self.b_files)}

    async def rename_file(self, file_id, new_name):
        type(self).rename_calls.append((file_id, new_name))
        for f in type(self).b_files:
            if str(f.get("fileId")) == str(file_id):
                f["fileName"] = new_name
        return None


def _noop_sleep():
    async def _sleep(*_a, **_kw):
        return None
    return _sleep


def _seed(db, *, file_name=ZH_NAME, target_name="", target_file_id=B_FILE,
          rename_status="pending_visible", size=1024):
    from app.models import MirrorFile, MirrorMedia, MirrorRule
    from app.utils import normalize_work_name
    rule = MirrorRule(name="v2179", source_root_id=A_ROOT, target_root_id=B_ROOT,
                      enabled=True, star_naming=True, auto_identify=False,
                      rename_files=True, file_idle_seconds=0.5, auto_create_dirs=True)
    db.add(rule)
    db.commit()
    media = MirrorMedia(rule_id=rule.id,
                        work_key="work:" + normalize_work_name(WORK),
                        title_standard=WORK, title_mirror="百·炼·成·神 (2022) {tmdb-213791}",
                        source_dir_id=A_WORK, target_dir_id=B_WORK,
                        english_title=ENG, english_source="tmdb", status="synced")
    db.add(media)
    db.commit()
    row = MirrorFile(media_id=media.id, rule_id=rule.id,
                     identity="tmdb:213791:tv:1:42", source_file_id="AF1",
                     target_file_id=target_file_id, file_name=file_name,
                     target_name=target_name, size=size, utime=1,
                     fingerprint=f"{size}:1", status="synced",
                     rename_status=rename_status,
                     rename_error="B 库列目录暂未命中该文件（可能尚未可见），下一轮自动重试",
                     error="")
    db.add(row)
    db.commit()
    return rule, media, row


def _run_rename(db, rule, *, only_pending=False):
    from app import mirror
    tmdb_mock = AsyncMock(return_value="")
    ai_mock = AsyncMock(return_value={"ok": False, "titles": {}, "queries": []})
    with patch("app.mirror.GuangYaWebFiles", FakeAPI), \
            patch("app.mirror.tmdb.english_title", new=tmdb_mock), \
            patch("app.mirror.ai_assist.translate_title", new=ai_mock), \
            patch("app.mirror.asyncio.sleep", new=_noop_sleep()):
        return asyncio.run(mirror.rename_mirror_files(
            db, rule, only_pending=only_pending, max_media=5))


def test_name_lookup_alone_misses_renamed_file():
    """反证前置：中文原名在英文 B 库列目录里按名字确实找不到。"""
    from app import mirror
    candidates = mirror._candidates_from_items([
        {"fileId": B_FILE, "fileName": EN_NAME, "fileSize": 1024, "resType": 1}])
    # 用最小对象模拟行：目标名为空、file_name 是中文原名
    class Row:
        target_name = ""
        file_name = ZH_NAME
        size = 1024
    assert mirror._lookup_b_file(candidates, Row()) == ""
    assert str(B_FILE) in set(candidates.values()), "fileId 必须在候选映射值域里（治本判据的前提）"


def test_pending_visible_by_file_id_self_heals_done(env):
    """① B 库已按英文名改名、fileId 命中 → 自愈 done，不重复发 rename。"""
    S, _ = env
    from app.models import MirrorFile
    with S() as db:
        rule, _media, row = _seed(db)
        FakeAPI.reset([{"fileId": B_FILE, "fileName": EN_NAME,
                        "fileSize": 1024, "resType": 1}])
        out = _run_rename(db, rule, only_pending=True)

        db.expire_all()
        fresh = db.get(MirrorFile, row.id)
        assert fresh.rename_status == "done", (fresh.rename_status, out)
        assert fresh.target_name == EN_NAME, fresh.target_name
        assert fresh.rename_error == "" and fresh.error == ""
        assert FakeAPI.rename_calls == [], "已改名文件不得重复 rename"
        assert out["waiting_visible"] == 0, out


def test_file_id_not_in_listing_stays_pending(env):
    """② fileId 不在 B 库实列、名字也找不到 → 仍 pending_visible。"""
    S, _ = env
    from app.models import MirrorFile
    with S() as db:
        rule, _media, row = _seed(db)
        # B 库列目录为空：fileId 与名字都命中不了
        FakeAPI.reset([])
        out = _run_rename(db, rule, only_pending=True)

        db.expire_all()
        fresh = db.get(MirrorFile, row.id)
        assert fresh.rename_status == "pending_visible", fresh.rename_status
        assert out["waiting_visible"] >= 1, out
        assert FakeAPI.rename_calls == []


def test_file_id_hit_but_still_chinese_renames_normally(env):
    """③ fileId 命中但 B 库仍是中文名 → 照常发 rename，不误判 done。"""
    S, _ = env
    from app.models import MirrorFile
    with S() as db:
        rule, _media, row = _seed(db)
        FakeAPI.reset([{"fileId": B_FILE, "fileName": ZH_NAME,
                        "fileSize": 1024, "resType": 1}])
        out = _run_rename(db, rule, only_pending=True)

        db.expire_all()
        fresh = db.get(MirrorFile, row.id)
        assert FakeAPI.rename_calls == [(B_FILE, EN_NAME)], FakeAPI.rename_calls
        assert fresh.rename_status == "done", (fresh.rename_status, out)
        assert fresh.target_name == EN_NAME


def test_file_id_hit_does_not_steal_other_files_name(env):
    """④ 目标英文名已被另一个 fileId 占用 → 不把别人认成自己，走冲突后缀。"""
    S, _ = env
    from app.models import MirrorFile
    with S() as db:
        rule, _media, row = _seed(db)
        FakeAPI.reset([
            {"fileId": B_FILE, "fileName": ZH_NAME, "fileSize": 1024, "resType": 1},
            {"fileId": "BF2", "fileName": EN_NAME, "fileSize": 999, "resType": 1},
        ])
        _run_rename(db, rule, only_pending=True)

        assert FakeAPI.rename_calls and FakeAPI.rename_calls[0][0] == B_FILE
        assert FakeAPI.rename_calls[0][1] != EN_NAME, "目标名被占应加后缀，不能覆盖"
