"""v2.1.69 验收：第二轮审计（冗余/低效等价优化 + 死代码清理 + 安全低危收口）。

用户口径：「1、2、3 一起完成后再发版」——
  ① 冗余/低效代码等价优化（8 项审计清单里 7 项真正需要改，1 项已在 v2.1.54 修过）
  ② 10 处全局 0 调用死代码清理
  ③ 安全低危三项（token 明文回显 / str(exc) 直出 / 登录无限流）

本文件守的硬约束：**每一项都必须是等价改造**——不是「看起来更快」，而是
「新旧两条路径的输出必须逐项相同」。因此大部分用例的做法是：
把「旧写法」原样重写一份留在测试里，拿真实数据同时跑新旧两条，断言结果全等。
这样将来谁改了新写法，对比就会当场红，而不是等真机出问题。

覆盖：
  1. publisher 作品键的「实体版 / 四列版」等价（含 dir / tmdb / file 三种分支）
  2. publisher 已发送项预载：JOIN 版与原「逐条 db.get」版映射全等
     （含资源已归档 → 两边都必须丢弃）
  3. `_work_member_index` / `_work_members_by_key` 与「全表实体分组」全等（含成员顺序）
  4. `process_change_events` / `_recheck_gated_push` / `batch_library` 的静态反证：
     全表 `select(Resource)` 不许回来
  5. `_recheck_gated_push` 运行时语义：已入队作品跳过、无海报跳过、合格作品入队一次
  6. `recompute_version_metadata` 只碰最新版本，且 checked 按作品数而非版本数
  7. `mirror_level_detail` 的 files / failed_files 与逐行 count 结果一致
  8. `batch_library` set_finish 多作品一次操作覆盖各自全部成员
  9. `push_gate` 标题兜底仍能命中（投影化不改变命中结果）
 10. 10 个死代码符号在任何模块都取不到
 11. `tg_extra_config_get` 不再回显 bot token
 12. `scrub_secrets` 抹凭据 + 截断
 13. 登录失败限流：5 次错 → 429；成功后清零
"""
import inspect
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
os.environ.setdefault("APP_SECRET", "t" * 40)
os.environ.setdefault("ADMIN_PASSWORD", "testpass")

ROOT = Path(__file__).resolve().parents[1]
MAIN_SRC = (BACKEND / "app" / "main.py").read_text(encoding="utf-8")
PUBLISHER_SRC = (BACKEND / "app" / "publisher.py").read_text(encoding="utf-8")


@pytest.fixture
def env():
    """独立库 + **装了归档过滤器**的 sessionmaker。

    v2.1.11 的归档过滤（`do_orm_execute` + `with_loader_criteria`）只装在
    `db.SessionLocal` / `db.ApiSessionLocal` 上。自建 sessionmaker 不装就等于
    测了一个「没有归档概念」的世界 —— 归档行会漏出来，本文件几条等价性断言
    会得出与生产相反的结论。所以这里显式装上，让夹具与生产同构。
    """
    from app.db import Base, _install_archive_filter
    from app import models  # noqa: F401
    d = tempfile.mkdtemp(prefix="v2169_", dir="/tmp")
    eng = create_engine(f"sqlite:///{os.path.join(d, 'b.db')}",
                        connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng, autoflush=False)
    _install_archive_filter(S)
    yield S, eng, d
    import shutil
    shutil.rmtree(d, ignore_errors=True)


def _res(file_id, name="", **kw):
    from app.models import Resource
    row = Resource(file_id=file_id, name=name or file_id, **kw)
    return row


# ===========================================================================
# 1. publisher 作品键：实体版 vs 四列版
# ===========================================================================
def test_work_group_key_cols_matches_entity_all_branches():
    """三个分支（目录 / TMDB / 文件）与空值、0 值都必须逐字相同。"""
    from app import publisher as pb
    cases = [
        dict(share_dir_id="D1", tmdb_id=11, media_type="tv", id=7),      # 目录优先
        dict(share_dir_id="", tmdb_id=42, media_type="movie", id=8),    # TMDB
        dict(share_dir_id=None, tmdb_id=42, media_type="", id=8),       # TMDB 无类型
        dict(share_dir_id="", tmdb_id=None, media_type="tv", id=9),     # 文件兜底
        dict(share_dir_id=None, tmdb_id=0, media_type="tv", id=10),     # 0 视为空
    ]
    for c in cases:
        obj = SimpleNamespace(**c)
        assert pb._work_group_key(obj) == pb._work_group_key_from_cols(
            c["share_dir_id"], c["tmdb_id"], c["media_type"], c["id"]), c


# ===========================================================================
# 2. publisher 已发送项预载：新 JOIN 版 == 旧「逐条 db.get」版
# ===========================================================================
def _old_sent_keys(db, chans):
    """旧写法原文重写：查已发送项 → 逐条 db.get(Resource) 算键。"""
    from app import publisher as pb
    from app.models import QueueItem, Resource
    out: dict[int, dict[str, int]] = {}
    for sid, sch, srid in db.execute(
        select(QueueItem.id, QueueItem.channel_id, QueueItem.resource_id).where(
            QueueItem.status == "sent", QueueItem.channel_id.in_(chans))
    ).all():
        sres = db.get(Resource, srid)
        if sres:
            out.setdefault(int(sch), {})[pb._work_group_key(sres)] = int(sid)
    return out


def _new_sent_keys(db, chans):
    """新写法原文重写：一次 JOIN 取四列后算键。"""
    from app import publisher as pb
    from app.models import QueueItem, Resource
    out: dict[int, dict[str, int]] = {}
    for sid, sch, srid, sdir, tid, mtype in db.execute(
        select(QueueItem.id, QueueItem.channel_id, QueueItem.resource_id,
               Resource.share_dir_id, Resource.tmdb_id, Resource.media_type)
        .join(Resource, Resource.id == QueueItem.resource_id)
        .where(QueueItem.status == "sent", QueueItem.channel_id.in_(chans))
    ).all():
        out.setdefault(int(sch), {})[pb._work_group_key_from_cols(
            sdir, tid, mtype, srid)] = int(sid)
    return out


def test_sent_key_preload_join_equals_per_row_get(env):
    from app.models import Bot, Channel, QueueItem
    S, _eng, _d = env
    with S() as db:
        bot = Bot(name="b", token="1:x", enabled=True)
        db.add(bot)
        db.flush()
        ch = Channel(name="c", chat_id="@c", bot_id=bot.id, enabled=True)
        db.add(ch)
        db.flush()
        ch2 = Channel(name="c2", chat_id="@c2", bot_id=bot.id, enabled=True)
        db.add(ch2)
        db.flush()
        # 三种键形态各一条 + 一条已归档（归档行两边都必须被丢弃）
        rows = [
            _res("f-dir", share_dir_id="D9", clean_state=None),
            _res("f-tmdb", tmdb_id=77, media_type="tv", clean_state=None),
            _res("f-file", clean_state=None),
            _res("f-archived", share_dir_id="D-OLD", clean_state="cleaned"),
        ]
        db.add_all(rows)
        db.flush()
        db.add(QueueItem(resource_id=rows[0].id, channel_id=ch.id, status="sent"))
        db.add(QueueItem(resource_id=rows[1].id, channel_id=ch.id, status="sent"))
        db.add(QueueItem(resource_id=rows[2].id, channel_id=ch2.id, status="sent"))
        db.add(QueueItem(resource_id=rows[3].id, channel_id=ch2.id, status="sent"))
        db.commit()
        chans = {int(ch.id), int(ch2.id)}

    # 关键：必须换一个**全新会话**再比。
    # 同一会话里 `db.get()` 会命中 identity map 直接返回对象、根本不发 SELECT，
    # 归档过滤也就不会生效——那是测试假象。生产里每轮推送都是新会话，
    # 只有在新会话下「逐条 db.get」才是真实行为（归档行 → None → 被丢弃）。
    with S() as db:
        old = _old_sent_keys(db, chans)
        new = _new_sent_keys(db, chans)
        assert old == new, f"新旧预载结果不一致：old={old} new={new}"
        # 反证：归档行确实两边都没进去（否则「等价」是假等价）
        keys = {k for m in new.values() for k in m}
        assert "dir:D-OLD" not in keys, f"归档资源不该进预载映射：{keys}"
        assert "dir:D9" in keys and any(k.startswith("tmdb:tv:") for k in keys)
        assert any(k.startswith("file:") for k in keys)


# ===========================================================================
# 3. 作品成员索引：与「全表实体分组」全等（含成员顺序）
# ===========================================================================
def test_work_member_index_equals_full_entity_grouping(env):
    from app import main
    from app.models import Resource
    S, _eng, _d = env
    with S() as db:
        db.add_all([
            _res("a-e1", share_dir_name="作品甲"),
            _res("a-e2", share_dir_name="作品甲"),
            _res("a-e3", share_dir_name="作品甲"),
            _res("b-e1", share_dir_name="作品乙"),
            _res("b-e2", share_dir_name="作品乙"),
            _res("c-e1", tmdb_id=900, media_type="movie"),
            _res("z-arch", share_dir_name="已归档作品", clean_state="cleaned"),
        ])
        db.commit()

        # 参考实现：原写法（全表实体 + 分组）
        ref: dict[str, list[int]] = {}
        for r in db.scalars(select(Resource)).all():
            ref.setdefault(main.work_group_key(r), []).append(int(r.id))

        idx = main._work_member_index(db)
        assert idx == ref, "索引分组必须与全表实体分组完全一致"
        # 成员顺序必须逐项相同（代表资源「取第一个满足条件的成员」依赖它）
        for key, ids in ref.items():
            got = [int(r.id) for r in main._work_members_by_key(db, idx, key)]
            assert got == ids, f"{key} 成员顺序不一致：{got} != {ids}"
        # 归档作品不进索引（与 select(Resource) 的归档过滤同口径）
        assert all("已归档作品" not in k for k in idx)


# ===========================================================================
# 4. 静态反证：三处全表实体化不许回来
# ===========================================================================
def _ast_of(target):
    """取函数模块的 AST（去缩进）。用 AST 而不是字符串匹配：注释与 docstring 里
    提到旧写法不该造成假红，真正被删掉的必须是**可执行的调用节点**。"""
    import ast
    import textwrap
    return ast.parse(textwrap.dedent(inspect.getsource(target)))


def _has_full_entity_scan(target) -> bool:
    """是否存在 `db.scalars(select(Resource))` / `db.execute(select(Resource))`。

    只认「select(Resource) 后面没有任何 .where/.join 等修饰」的形态——带谓词的
    成员查询是正常写法，不算全表实体化。
    """
    import ast
    for node in ast.walk(_ast_of(target)):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if not (isinstance(fn, ast.Attribute) and fn.attr in ("scalars", "execute")):
            continue
        if len(node.args) != 1:
            continue
        arg = node.args[0]
        if (isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name)
                and arg.func.id == "select" and len(arg.args) == 1
                and isinstance(arg.args[0], ast.Name) and arg.args[0].id == "Resource"):
            return True
    return False


def test_no_full_entity_scan_in_three_hotspots():
    from app import main
    for func in (main.process_change_events, main._recheck_gated_push,
                 main.batch_library, main._work_member_index):
        assert not _has_full_entity_scan(func), \
            f"{func.__name__} 里全表实体化又回来了"
    # 正向：两段式的 helper 必须真的被用上
    for func in (main.process_change_events, main._recheck_gated_push,
                 main.batch_library):
        src = inspect.getsource(func)
        assert "_work_member_index" in src, f"{func.__name__} 没走投影索引"


# ===========================================================================
# 5. _recheck_gated_push 运行时语义
# ===========================================================================
def test_recheck_gated_push_skips_queued_and_enqueues_eligible(env, monkeypatch):
    from app import main, runtime_config
    from app.models import Channel, QueueItem, Bot
    S, _eng, _d = env
    with S() as db:
        bot = Bot(name="b", token="1:x", enabled=True)
        db.add(bot)
        db.flush()
        ch = Channel(name="c", chat_id="@c", bot_id=bot.id, enabled=True)
        db.add(ch)
        db.flush()
        # 甲：合格（已识别 + 有海报），无队列项 → 应入队
        a1 = _res("g-a1", share_dir_name="甲", identify_status="identified",
                  poster_path="/p1.jpg", media_title="甲")
        # 乙：合格但已有队列项 → 跳过
        b1 = _res("g-b1", share_dir_name="乙", identify_status="identified",
                  poster_path="/p2.jpg", media_title="乙")
        # 丙：已识别但无海报 → 跳过
        c1 = _res("g-c1", share_dir_name="丙", identify_status="identified",
                  poster_path="", media_title="丙")
        db.add_all([a1, b1, c1])
        db.flush()
        db.add(QueueItem(resource_id=b1.id, channel_id=ch.id, status="pending"))
        db.commit()

        monkeypatch.setattr(runtime_config, "get",
                            lambda db_, key, default=None: "false")
        called: list[int] = []

        def fake_enqueue(db_, rep):
            called.append(int(rep.id))
            return 1

        monkeypatch.setattr(main, "_enqueue_after_identify", fake_enqueue)
        n = main._recheck_gated_push(db)
        assert n == 1
        assert called == [int(a1.id)], f"只该补偿甲，实际 {called}"


def test_recheck_gated_push_returns_zero_when_decoupled(env, monkeypatch):
    """解耦开关（v2 链）开启时直接 0，连索引都不该建。"""
    from app import main, runtime_config
    S, _eng, _d = env
    with S() as db:
        monkeypatch.setattr(runtime_config, "get",
                            lambda db_, key, default=None: "true")
        monkeypatch.setattr(main, "_work_member_index",
                            lambda db_: pytest.fail("解耦模式下不该建索引"))
        assert main._recheck_gated_push(db) == 0


# ===========================================================================
# 6. recompute_version_metadata：只碰最新版本
# ===========================================================================
def test_recompute_version_metadata_only_latest_and_counts_works(env):
    """只碰最新版本，且**不许把整表 metadata_json 拉出来**。

    这条用例的第一版写错了：原来断言 `checked == 2`（作品数），但旧实现
    `select(SCLibraryVersion)` 逐条更新 `latest` 之后 `len(latest)` 同样是作品的
    数量 —— 新旧都会得 2，**区分不出优劣**，属于假反证（实测把代码改回旧写法后
    仍然全绿）。现在改为直接看真实 SQL：凡是查 `sc_library_versions` 且带
    `metadata_json`（大文本列）的语句，**必须带 WHERE**。旧的整表实体加载
    没有 WHERE，一改回去立刻报红。
    """
    from sqlalchemy import event as sa_event
    from app import main, share_center_v2 as sc2
    from app.models import Resource, SCLibraryVersion
    S, eng, _d = env

    with S() as db:
        r1 = _res("m-a1", share_dir_name="甲", media_title="甲 (2020)")
        r2 = _res("m-b1", share_dir_name="乙", media_title="乙 (2021)")
        db.add_all([r1, r2])
        db.commit()
        keys = [main.work_group_key(r1), main.work_group_key(r2)]
        assert keys[0] != keys[1]

        # 每部作品 3 个历史版本，metadata_json 全是过期标题
        for wk in keys:
            for vno in (1, 2, 3):
                db.add(SCLibraryVersion(work_key=wk, version_no=vno,
                                        fingerprint=f"{wk}-{vno}",
                                        metadata_json='{"title": "旧标题"}'))
        db.commit()

        sql_seen: list[str] = []

        def _capture(conn, cursor, statement, params, ctx, many):
            if "sc_library_versions" in statement:
                sql_seen.append(" ".join(statement.split()))

        sa_event.listen(eng, "before_cursor_execute", _capture)
        try:
            out = sc2.recompute_version_metadata(db, dry_run=True)
        finally:
            sa_event.remove(eng, "before_cursor_execute", _capture)

        assert out["checked"] == 2, out
        assert out["fixed"] == 2, out
        assert out["dry_run"] is True
        assert sql_seen, "没抓到任何版本表查询，用例本身失效"
        heavy = [q for q in sql_seen if "metadata_json" in q]
        assert heavy, f"版本实体必须被读出来才能改：{sql_seen}"
        bad = [q for q in heavy if " WHERE " not in q.upper()]
        assert not bad, f"整表大文本列被无条件拉出来了（旧写法回归）：{bad}"

        # dry_run 不落库；真跑只改最新版本
        out2 = sc2.recompute_version_metadata(db, dry_run=False)
        assert out2["fixed"] == 2
        rows = list(db.scalars(select(SCLibraryVersion)).all())
        for r in rows:
            if int(r.version_no) == 3:
                assert "旧标题" not in r.metadata_json, "最新版本应被修正"
            else:
                assert "旧标题" in r.metadata_json, f"历史 v{r.version_no} 不该被改"


# ===========================================================================
# 7. mirror_level_detail：files / failed_files 与逐行 count 一致
# ===========================================================================
def test_mirror_level_detail_files_count_same_as_per_row_count(env):
    from app import main
    from app.models import MirrorFile, MirrorMedia, MirrorRule
    S, _eng, _d = env
    with S() as db:
        rule = MirrorRule(name="r", source_root_id="R", target_root_id="B",
                          interval_minutes=60, enabled=True)
        db.add(rule)
        db.flush()
        m1 = MirrorMedia(rule_id=rule.id, source_dir_id="S1", work_key="work:甲",
                         title_standard="甲", status="synced")
        m2 = MirrorMedia(rule_id=rule.id, source_dir_id="S2", work_key="work:乙",
                         title_standard="乙", status="synced")
        db.add_all([m1, m2])
        db.flush()
        db.add_all([
            MirrorFile(rule_id=rule.id, media_id=m1.id, source_file_id="sf-a",
                       file_name="a.mkv", status="synced"),
            MirrorFile(rule_id=rule.id, media_id=m1.id, source_file_id="sf-b",
                       file_name="b.mkv", status="failed"),
            MirrorFile(rule_id=rule.id, media_id=m1.id, source_file_id="sf-c",
                       file_name="c.mkv", status="failed"),
            MirrorFile(rule_id=rule.id, media_id=m2.id, source_file_id="sf-d",
                       file_name="d.mkv", status="synced"),
        ])
        db.commit()

        # 参考：逐行 count（旧写法）
        ref = {int(m.id): (db.query(MirrorFile).filter(
            MirrorFile.media_id == m.id).count(), db.query(MirrorFile).filter(
            MirrorFile.media_id == m.id, MirrorFile.status == "failed").count())
            for m in (m1, m2)}

        out = main.mirror_level_detail("work", "all", 200, db)
        got = {int(r["id"]): (r["files"], r["failed_files"]) for r in out["rows"]}
        assert got == ref, f"文件计数不一致：got={got} ref={ref}"
        assert got[int(m1.id)] == (3, 2) and got[int(m2.id)] == (1, 0)
        # 反证：逐行 count 不许回来
        assert "query(MirrorFile)" not in inspect.getsource(main.mirror_level_detail)


# ===========================================================================
# 8. batch_library set_finish 多作品
# ===========================================================================
def test_batch_set_finish_covers_all_members_of_each_work(env):
    import asyncio
    from app import main
    from app.models import Resource
    S, _eng, _d = env
    with S() as db:
        rows = [
            _res("s-a1", share_dir_name="甲"), _res("s-a2", share_dir_name="甲"),
            _res("s-b1", share_dir_name="乙"), _res("s-b2", share_dir_name="乙"),
        ]
        db.add_all(rows)
        db.commit()
        ids = [rows[0].id, rows[2].id]
        out = asyncio.run(main.batch_library(
            main.BatchLibraryInput(ids=ids, action="set_finish", finish="ended"), db=db))
        assert out["succeeded"] == 2, out
        allres = list(db.scalars(select(Resource)).all())
        assert len(allres) == 4
        assert all(r.finish_status == "ended" and r.finish_locked for r in allres), \
            "两部作品各自的全部成员都必须被同步"
        # 二次调用（恢复自动）同样覆盖全部成员
        asyncio.run(main.batch_library(
            main.BatchLibraryInput(ids=ids, action="set_finish", finish="auto"), db=db))
        allres = list(db.scalars(select(Resource)).all())
        assert all(r.finish_status == "" and not r.finish_locked for r in allres)


# ===========================================================================
# 9. push_gate 标题兜底：投影化后命中结果不变
# ===========================================================================
def test_push_gate_title_fallback_still_hits(env):
    from app import push_gate
    from app.models import MirrorMedia, MirrorRule
    S, _eng, _d = env
    with S() as db:
        rule = MirrorRule(name="r", source_root_id="R", target_root_id="B",
                          interval_minutes=60, enabled=True)
        db.add(rule)
        db.flush()
        db.add(MirrorMedia(rule_id=rule.id, source_dir_id="SX",
                           work_key="work:别的键", title_standard="黑豹2 (2022)",
                           status="synced"))
        db.commit()

        res = SimpleNamespace(tmdb_id=None, media_title="黑豹2 (2022)")
        rows = push_gate.find_mirror_media(db, work_key="work:不存在的键", resources=[res])
        assert len(rows) == 1 and rows[0].title_standard == "黑豹2 (2022)"
        assert isinstance(rows[0], MirrorMedia), "返回值类型必须仍是实体"
        # 不匹配时必须返回空，不能因为投影化而误命中
        assert push_gate.find_mirror_media(
            db, work_key="work:不存在的键",
            resources=[SimpleNamespace(tmdb_id=None, media_title="完全无关的片名")]) == []


# ===========================================================================
# 10. 死代码：10 个符号都必须取不到
# ===========================================================================
def test_dead_symbols_are_gone():
    import importlib
    cases = {
        "app.db": ["rowdict"],
        "app.mirror": ["_resolve_b_dir", "_work_dir_of"],
        "app.share_center_v2": ["_fallback_window", "_assign_peak_windows"],
        "app.tmdb": ["genre_label", "identify_by_filename"],
        "app.share_link": ["mark_manual_review"],
        "app.main": ["_normalize_work_name"],
        "app.tg_stats": ["close_client"],
    }
    alive = []
    for mod_name, names in cases.items():
        mod = importlib.import_module(mod_name)
        for n in names:
            if hasattr(mod, n):
                alive.append(f"{mod_name}.{n}")
    assert not alive, f"这些死代码还在：{alive}"


# ===========================================================================
# 11. 安全：tg_extra_config 不回显 token
# ===========================================================================
def test_tg_extra_config_never_echoes_bot_token(env):
    from app import main, runtime_config
    S, _eng, _d = env
    with S() as db:
        runtime_config.set_many(db, {"tg_custom_bot_token": "123456789:AAsecrettoken"})
        db.commit()
        got = main.tg_extra_config_get(db)
        assert got["custom_bot_token"] == "", "bot token 不许明文回显"
        assert got["custom_bot_token_set"] is True, "要能看出历史上配过"
        assert "secrettoken" not in repr(got)


# ===========================================================================
# 12. 安全：错误文本抹凭据
# ===========================================================================
def test_scrub_secrets_masks_credentials_and_truncates():
    from app.utils import scrub_secrets
    raw = "请求失败 GET https://api.x.com/v1/list?access_token=ABC123SECRET&x=1"
    out = scrub_secrets(raw)
    assert "ABC123SECRET" not in out
    assert "access_token=***" in out
    assert "api_key=***" in scrub_secrets("bad key api_key=ZZZ999 oops")
    assert scrub_secrets("Authorization: Bearer sk-abcdef123456") != "Authorization: Bearer sk-abcdef123456"
    long = scrub_secrets("x" * 500, limit=100)
    assert len(long) == 101 and long.endswith("…")
    # 不含凭据的正常文案必须原样保留（不许把可读信息一并抹掉）
    assert scrub_secrets("影片目录尚未按命名约定整理") == "影片目录尚未按命名约定整理"


def test_safe_error_text_keeps_readable_part():
    from app import main
    out = main._safe_error_text(Exception("网页端连接失败：token=SEKRET 超时"))
    assert "SEKRET" not in out and "超时" in out


# ===========================================================================
# 13. 安全：登录失败限流
# ===========================================================================
def test_login_throttle_locks_and_resets():
    from app import main
    key = "unit-test-ip"
    main._login_throttle_reset(key)
    for _ in range(main._LOGIN_FAIL_MAX):
        main._login_throttle_check(key)  # 还没到上限，不抛
        main._login_throttle_fail(key)
    with pytest.raises(HTTPException) as ei:
        main._login_throttle_check(key)
    assert ei.value.status_code == 429
    assert "秒后再试" in ei.value.detail
    # 成功登录必须立刻解锁（正常用户不受影响）
    main._login_throttle_reset(key)
    main._login_throttle_check(key)
    # 不同来源互不影响
    main._login_throttle_reset(key)


def test_login_throttle_key_uses_forwarded_ip():
    from app import main
    req = SimpleNamespace(headers={"x-forwarded-for": " 9.9.9.9 , 10.0.0.1"},
                          client=SimpleNamespace(host="172.17.0.1"))
    assert main._login_client_key(req) == "9.9.9.9"
    req2 = SimpleNamespace(headers={}, client=SimpleNamespace(host="172.17.0.2"))
    assert main._login_client_key(req2) == "172.17.0.2"


# ===========================================================================
# 14. 静态守护：新写法不许被「优化掉」
# ===========================================================================
def test_publisher_preload_no_per_row_db_get():
    """反证：已发送项预载不许退回「逐条 db.get(Resource, srid) 再算键」。"""
    import ast
    from app import publisher
    bad = 0
    for node in ast.walk(_ast_of(publisher._process_queue_core)):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get" and len(node.args) >= 2
                and isinstance(node.args[0], ast.Name) and node.args[0].id == "Resource"
                and isinstance(node.args[1], ast.Name) and node.args[1].id == "srid"):
            bad += 1
    assert bad == 0, "逐条 db.get(Resource, srid) 又回来了"
    src = inspect.getsource(publisher._process_queue_core)
    assert "_work_group_key_from_cols" in src
    assert ".join(Resource" in src, "预载必须走 JOIN，而不是两次查询"
