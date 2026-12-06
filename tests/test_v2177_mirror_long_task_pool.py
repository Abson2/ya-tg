"""v2.1.77 验收：镜像长任务端点改走 job 池，不再占 API 池连接。

真机事故（2026-12-06 17:40 CST，只读实测）：
  - `POST /api/mirror/run` 触发 `QueuePool limit of size 10 overflow 20 reached`：
    诊断日志 `pool={'job': {'checkedout': 1}, 'api': {'checkedout': 20, 'overflow': 20}}`
    —— job 池几乎空闲，API 池 20 条全满。
  - 随后一连串 `/api/sc/*` 页面请求全部 checkedout=19/overflow=19 → 503。
  - 根因：手动镜像长任务（几十分钟联网）用 `Depends(get_db)`（API 池），
    整轮持有 API 池连接；前端一次 load 的 20+ 并发请求抢同一池 → 打满。
  - 定时镜像 `_scheduled_mirror` 本就用 `SessionLocal()`（job 池），不受影响。

本版改法：新增 `get_job_db()`（bind job 池），把 6 个持 `_mirror_guard()` 的
镜像长任务端点（run / retry files / retry dirs / rename / poll / cleanup）
从 `Depends(get_db)` 改成 `Depends(get_job_db)`；短查询端点保持 `get_db`（API 池）。

本文件断言在改前应当红：get_job_db 不存在 / 长任务端点仍用 get_db。
"""
import inspect

from app import db as dbmod
from app import main as mainmod
from app.db import SessionLocal, api_engine, engine


# ---------------------------------------------------------------------------
# A. get_job_db 走 job 池，且与 get_db 分工明确（3 项）
# ---------------------------------------------------------------------------
def test_get_job_db_exists_and_uses_job_pool():
    """新增的依赖必须 bind 到 job 池（SessionLocal/engine），不是 API 池。"""
    assert hasattr(dbmod, "get_job_db"), "get_job_db 不存在 —— 长任务仍会用 API 池"
    gen = dbmod.get_job_db()
    session = next(gen)
    try:
        assert session.get_bind() is engine
        assert session.get_bind() is not api_engine
    finally:
        gen.close()


def test_get_job_db_closes_session_on_exit(monkeypatch):
    """依赖退出必须 close，否则长任务端点会泄漏 job 池连接。"""
    closed = []

    class _FakeSession:
        def close(self):
            closed.append(1)

    monkeypatch.setattr(dbmod, "SessionLocal", _FakeSession)
    gen = dbmod.get_job_db()
    next(gen)
    assert closed == []
    try:
        gen.close()
    except StopIteration:
        pass
    assert closed == [1], "get_job_db 退出未 close session（连接会泄漏回不了池）"


def test_get_db_still_uses_api_pool():
    """红线（v2.1.54）：短查询的 get_db 必须仍在 API 池 —— 不许为了修长任务把全站挪走。"""
    gen = dbmod.get_db()
    session = next(gen)
    try:
        assert session.get_bind() is api_engine
        assert session.get_bind() is not engine
    finally:
        gen.close()


# ---------------------------------------------------------------------------
# B. 6 个镜像长任务端点全部用 get_job_db（行为级：直接读 FastAPI 依赖签名）
# ---------------------------------------------------------------------------
LONG_TASK_ENDPOINTS = [
    "mirror_run",
    "mirror_retry_files",
    "mirror_retry_dirs",
    "mirror_rename_files",
    "mirror_poll_tasks",
    "mirror_cleanup",
]


def test_all_mirror_long_task_endpoints_use_job_pool():
    """每个持锁的镜像长任务端点，db 依赖都必须是 get_job_db。"""
    for name in LONG_TASK_ENDPOINTS:
        fn = getattr(mainmod, name)
        params = inspect.signature(fn).parameters
        assert "db" in params, f"{name} 没有 db 参数"
        dep = params["db"].default
        assert dep is not inspect.Parameter.empty, f"{name} 的 db 缺少 Depends"
        # FastAPI Depends 实例：其 dependency 属性指向真正的依赖函数
        dep_fn = getattr(dep, "dependency", None)
        assert dep_fn is dbmod.get_job_db, (
            f"{name} 的 db 依赖不是 get_job_db（got {dep_fn}）—— "
            "长任务占 API 池会重现连接池耗尽"
        )


def test_short_query_endpoints_still_use_api_pool():
    """守门：状态/看板这类短查询端点必须保持 get_db（API 池），otherwise 调度性能退化。"""
    for name in ("mirror_status", "mirror_batch_status", "mirror_config_get", "overview"):
        fn = getattr(mainmod, name)
        dep = inspect.signature(fn).parameters["db"].default
        dep_fn = getattr(dep, "dependency", None)
        assert dep_fn is dbmod.get_db, f"{name} 不应改用 job 池"


# ---------------------------------------------------------------------------
# C. 静态守门：源码里长任务区无 get_db 残留、get_job_db 已导入
# ---------------------------------------------------------------------------
def test_main_imports_get_job_db():
    # 真正的行为保证上面已覆盖；这里确认符号确实从 db 导入进了 main 命名空间
    assert hasattr(mainmod, "get_job_db")
    assert mainmod.get_job_db is dbmod.get_job_db


def test_six_long_endpoints_count_matches_guard():
    """改动完整性：6 个 get_job_db 依赖 == 6 处 _mirror_guard 长任务闸门。"""
    src = inspect.getsource(mainmod)
    assert src.count("Depends(get_job_db)") == 6
