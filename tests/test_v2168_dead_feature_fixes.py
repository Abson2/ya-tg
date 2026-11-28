"""v2.1.68 「功能写了却从未执行」bug 修复与决策记录。

真机取证（2026-11-29，容器 v2.1.67）：
  ① `mirror.py:1348` 写 `from .db import include_archived`，但该函数定义在
     `models.py`。每轮幽灵目录清理都 ImportError，被外层 `except Exception`
     吞成「不阻断同步」→ v2.1.67 声称的存量空壳目录清理从未跑过。
  ② `main.py:849/4740` 调裸名 `recompute_version_metadata(...)`，但 main.py
     从未导入它（定义在 share_center_v2）。运行时反射实证：
     `hasattr(main,'recompute_version_metadata')=False`、
     `hasattr(sc2,'recompute_version_metadata')=True`。两处都被 except 吞掉
     → v2.1.57 的作品元数据回填两条链路都没执行过。

这类 bug 的共同点是「调用符号未绑定 + except 吞异常」，单元测试若只测函数
本身（sc2.recompute_version_metadata）永远发现不了——集成链路是断的。
所以这里的测试守两件事：
  A. 源码静态断言：调用点与定义处一致、没有残留的裸名调用/错误 import；
  B. 运行时反射：main 模块能解析到实际调用路径（走 share_center_v2 属性）。
"""
import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP = REPO / "backend" / "app"


def _src(name: str) -> str:
    return (APP / name).read_text(encoding="utf-8")


def _bound_names(pyfile: str) -> set[str]:
    """模块顶层所有 import 绑定的名字（含 from x import y as z）。"""
    tree = ast.parse(_src(pyfile))
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                out.add(a.asname or a.name.split(".")[0])
    return out


# ---------- bug 1：mirror.py 幽灵清理 import ----------
def test_ghost_cleanup_imports_from_models_not_db():
    """用户 2026-11-29 拍板：两个 bug 一起修、一起发。"""
    src = _src("mirror.py")
    assert "from .db import include_archived" not in src, \
        "include_archived 定义在 models.py，从 db 导入必然 ImportError 被吞"
    assert "from .models import include_archived" in src


def test_include_archived_is_defined_in_models():
    # 反证基础：确认函数真在 models，而不在 db（否则测试前提错了）
    from app import models, db
    assert hasattr(models, "include_archived")
    assert not hasattr(db, "include_archived")


# ---------- bug 2：main.py 元数据回填调用 ----------
def test_no_bare_recompute_call_in_main():
    """main.py 里不许再有裸名 recompute_version_metadata(...) 调用。"""
    tree = ast.parse(_src("main.py"))
    bare = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "recompute_version_metadata":
            bare.append(node.lineno)
    assert not bare, f"main.py 仍有未绑定的裸名调用，行号：{bare}"


def test_recompute_calls_are_module_qualified():
    """两处调用都必须走 share_center_v2.recompute_version_metadata。"""
    tree = ast.parse(_src("main.py"))
    qualified = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "recompute_version_metadata" \
                and isinstance(node.func.value, ast.Name) \
                and node.func.value.id == "share_center_v2":
            qualified += 1
    assert qualified == 2, f"应有 2 处模块限定调用，实际 {qualified}"


def test_share_center_v2_is_bound_in_main():
    assert "share_center_v2" in _bound_names("main.py")


def test_runtime_main_resolves_recompute_via_module():
    """运行时反射：main 模块虽无该顶层属性，但经由 share_center_v2 可调用。"""
    from app import main, share_center_v2
    assert hasattr(share_center_v2, "recompute_version_metadata")
    # 关键：源码里的调用形式必须能解析到真函数（防 again 断链）
    call = getattr(share_center_v2, "recompute_version_metadata")
    assert callable(call)
    # main 本身不应再意外绑定裸名（若有人加了 from ... import 也算一种修法，
    # 但本版统一用模块限定，这里只断言两条链路用的模块属性可用）
    assert hasattr(main, "share_center_v2")


# ---------- 等价优化：ensure_defaults 双调用去重 ----------
def test_cycle_thread_does_not_call_ensure_defaults_separately():
    """cycle 线程不再单独调 ensure_defaults——run_cycle 内第一行已幂等调用。

    两次调用紧邻、同一 session、纯幂等，删掉外层那次结果完全一致，
    只省每轮 27+ 次查询（py-spy 2026-11-29 实测两次都在栈上）。
    """
    import inspect
    from app import main
    body = inspect.getsource(main._run_share_center_v2_cycle_in_thread)
    tree = ast.parse(body)
    # 只看真实的 ensure_defaults(...) 调用节点，不被注释里的同名文字误伤
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute)
             and n.func.attr == "ensure_defaults"]
    assert not calls, f"外层仍单独调 ensure_defaults，双调用未去掉：{len(calls)}"


def test_run_cycle_still_calls_ensure_defaults():
    """反证守护：run_cycle 内必须保留唯一那次 ensure_defaults，否则初始化断链。"""
    tree = ast.parse(_src("share_center_v2.py"))
    fn = next(n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
              and n.name == "run_cycle")
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name) and n.func.id == "ensure_defaults"]
    assert len(calls) == 1, f"run_cycle 应保留唯一一次 ensure_defaults，实际 {len(calls)}"
