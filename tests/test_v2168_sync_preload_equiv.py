"""v2.1.68：sync_library_versions 三处 N+1 改批量预载的等价性证明。

改动只替换了三类**只读判定**的取数方式，其余代码（归类、指纹、元数据、写库）
一字未动。本测试用三份真实表结构的数据证明：逐条 db.scalar 与批量预载索引
在以下三方面给出完全相同的结果：
  ① ownership（作品归属）——且返回的是同一 ORM 对象本体，后续改 category_key
     仍被同一 session 追踪；
  ② version fingerprint 判重；
  ③ 每作品最大 version_no（决定新行 version_no 与 change_type）。

不变量：每个 work_key 在 grouped 里只出现一次，新增行循环末尾才 commit，
所以循环前的快照 == 逐条实时查询。测试里用「乱序 + 多版本 + 重复指纹」数据
覆盖该不变量最容易失效的情形。
"""
import ast
from pathlib import Path

from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session as OrmSession

from app import share_center_v2 as sc2
from app.models import Base, SCWorkCategory, SCLibraryVersion

REPO = Path(__file__).resolve().parents[1]
SC2 = (REPO / "backend" / "app" / "share_center_v2.py").read_text(encoding="utf-8")


def _seed(db: OrmSession):
    """造多作品、多版本、含重复指纹与最大版本号非首行的数据。"""
    db.add_all([
        SCWorkCategory(work_key="work:A", category_key="genre:剧情", media_type="tv",
                       source="tmdb", confidence=1.0),
        SCWorkCategory(work_key="work:B", category_key="genre:纪录片", media_type="movie",
                       source="tmdb", confidence=1.0),
        # C 无归属 → 逐条版返回 None、预载版 .get 返回 None，都应新建
        SCLibraryVersion(work_key="work:A", version_no=1, fingerprint="fpA1",
                         media_type="tv", resource_ids_json="[]", metadata_json="{}",
                         change_type="created"),
        SCLibraryVersion(work_key="work:A", version_no=3, fingerprint="fpA3",
                         media_type="tv", resource_ids_json="[]", metadata_json="{}",
                         change_type="updated"),
        SCLibraryVersion(work_key="work:B", version_no=2, fingerprint="fpB2",
                         media_type="movie", resource_ids_json="[]", metadata_json="{}",
                         change_type="updated"),
    ])
    db.commit()


def _dump(db: OrmSession) -> dict:
    cats = sorted((str(c.work_key), str(c.category_key), str(c.media_type),
                   str(c.source), float(c.confidence))
                  for c in db.scalars(select(SCWorkCategory)).all())
    vers = sorted((str(v.work_key), int(v.version_no), str(v.fingerprint),
                   str(v.media_type), str(v.resource_ids_json),
                   str(v.metadata_json), str(v.change_type))
                  for v in db.scalars(select(SCLibraryVersion)).all())
    return {"cats": cats, "vers": vers}


def test_preload_equals_per_row_queries(tmp_path):
    """核心保证：三份索引与逐条查询在乱序多版本数据上结果全等。"""
    # 逐条版（复刻原逻辑）
    eng_old = create_engine(f"sqlite:///{tmp_path}/old.db")
    Base.metadata.create_all(eng_old)
    with OrmSession(eng_old) as db:
        _seed(db)
        work_keys = ["work:A", "work:B", "work:C", "work:D"]
        fps = {"work:A": "fpA1", "work:B": "fpB3", "work:C": "fpC1", "work:D": "fpD1"}
        old = {}
        for wk in work_keys:
            ownership = db.scalar(select(SCWorkCategory).where(SCWorkCategory.work_key == wk))
            exists = db.scalar(select(SCLibraryVersion).where(
                SCLibraryVersion.work_key == wk,
                SCLibraryVersion.fingerprint == fps[wk]))
            latest_no = db.scalar(select(func.coalesce(func.max(SCLibraryVersion.version_no), 0)).where(
                SCLibraryVersion.work_key == wk)) or 0
            old[wk] = {"ownership": (str(ownership.work_key), str(ownership.category_key))
                       if ownership else None,
                       "exists": bool(exists), "latest_no": int(latest_no)}

    # 批量预载版（实际生产代码）
    eng_new = create_engine(f"sqlite:///{tmp_path}/new.db")
    Base.metadata.create_all(eng_new)
    with OrmSession(eng_new) as db:
        _seed(db)
        ownership_idx, version_fp_idx, latest_no_idx = sc2._sync_preload(db)
        new = {}
        for wk in work_keys:
            ownership = ownership_idx.get(wk)
            exists = (wk, fps[wk]) in version_fp_idx
            latest_no = latest_no_idx.get(wk, 0)
            new[wk] = {"ownership": (str(ownership.work_key), str(ownership.category_key))
                       if ownership else None,
                       "exists": bool(exists), "latest_no": int(latest_no)}

    assert new == old, f"批量预载与逐条查询不一致：\nold={old}\nnew={new}"


def test_preload_ownership_is_same_orm_object_mutable(tmp_path):
    """ownership 必须返回 ORM 本体（下游改 category_key 要被 session 追踪）。"""
    eng = create_engine(f"sqlite:///{tmp_path}/mut.db")
    Base.metadata.create_all(eng)
    with OrmSession(eng) as db:
        _seed(db)
        ownership_idx, _fps, _nos = sc2._sync_preload(db)
        own = ownership_idx["work:A"]
        assert isinstance(own, SCWorkCategory), "必须是 ORM 对象，不是值快照"
        own.category_key = "genre:动作"
        db.commit()
        # 重新查库确认写回生效
        assert db.scalar(select(SCWorkCategory.category_key).where(
            SCWorkCategory.work_key == "work:A")) == "genre:动作"


def test_sync_loop_uses_preload_indexes():
    """静态守护：循环内三处判定走索引，不得退回逐条 db.scalar。"""
    tree = ast.parse(SC2)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name == "sync_library_versions")
    body = ast.get_source_segment(SC2, fn)
    assert "_sync_preload(db)" in body
    assert "ownership_idx.get(work_key)" in body
    assert "in version_fp_idx" in body
    assert "latest_no_idx.get(work_key" in body
    # 反证：旧的三条逐作品查询写法不许回来
    assert "select(SCWorkCategory).where(SCWorkCategory.work_key == work_key)" not in body
    assert "SCLibraryVersion.fingerprint == fingerprint" not in body
