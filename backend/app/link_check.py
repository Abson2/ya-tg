"""v2.1.80：分享链接实际有效性巡检（光鸭真实接口 + 两阶段确认）。

设计口径（用户 2026-12-07 决策）：
  - 每天巡检一次所有「已发布且带链接」的 v2 任务。
  - 用光鸭已取证接口 `/userres/v1/get_share_access_token` 做**实际有效性检测**
    （业务码 200/201/202 = 分享失效；203/209 = 提取码错误，本系统建链不带提取码，
    故 203/209 也视为不可用）。这纠正了 share_link.py 早期「只认本地删除事件、
    不接光鸭实时」的单一条线——用户明确要求加入光鸭实际有效情况检测。
  - 连续 2 次判失效才置 `inactive`；中间任一次有效则回到 active、计数清零。
    用任务自身 link_state 做阶段：active → suspicious（第1次）→ inactive（第2次）。
  - 网络异常 / 鉴权失效 / 限流一律 `unknown`，**绝不判失效**（防误杀、防抖）。
  - 置 inactive 后：`INVALID_LINK_STATES` 认它 → _SlotIndex 判 SLOT_INVALID →
    first_dedup_plan 返回 revive → 作品重新纳入轮巡池，按规则节奏重新建链推送，
    不一次性群推。
  - status=published 保持不动（历史推送事实）；只改 link_state。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import runtime_config
from .contribution_links import parse_share_reference
from .utils import as_utc, utcnow

logger = logging.getLogger(__name__)

LINK_ACTIVE = "active"
LINK_SUSPICIOUS = "suspicious"
LINK_INACTIVE = "inactive"

VERDICT_VALID = "valid"
VERDICT_INVALID = "invalid"
VERDICT_UNKNOWN = "unknown"

# 光鸭 get_share_access_token 明确「分享失效」的业务码（契约见 guangya.share_access_token）
_INVALID_BIZ_CODES = frozenset({200, 201, 202, 203, 209})


async def check_share_valid(api, share_url: str) -> str:
    """用光鸭真实接口检测一条分享链接当前是否有效。

    返回 valid / invalid / unknown。只把明确的「分享失效/提取码错误」业务码判 invalid；
    网络超时、鉴权失效、限流、解析失败等一律 unknown（由调用方跳过，绝不误杀）。
    api 需提供 async `share_access_token(share_id, code)`（GuangYaWebFiles 已实现）。
    """
    share_id, code = parse_share_reference(str(share_url or ""))
    if not share_id:
        return VERDICT_UNKNOWN
    try:
        # share_access_token 成功返回 accessToken；失效时抛 WebFileError(code=biz)
        token = await api.share_access_token(share_id, code)
        return VERDICT_VALID if token else VERDICT_UNKNOWN
    except Exception as exc:
        biz = getattr(exc, "code", None)
        if biz is not None:
            try:
                if int(biz) in _INVALID_BIZ_CODES:
                    return VERDICT_INVALID
            except (TypeError, ValueError):
                pass
        # 网络/鉴权/限流/未知业务码 → 不作失效判定
        logger.debug("[link_check] 检测未能定论（不判失效）：%s: %s", type(exc).__name__, str(exc)[:120])
        return VERDICT_UNKNOWN


def apply_verdict(db: Session, task, verdict: str, *, now: datetime | None = None,
                  hold_suspicious: bool = False) -> dict:
    """把一次检测结果落到任务的 link_state（两阶段确认）。

    - valid  → 回 active（清疑似）；只有当前是 suspicious 才需要清回。
    - invalid→ suspicious（第1次）/ inactive（第2次，触发轮巡复活）。
    - unknown→ 完全不动。
    hold_suspicious=True 时，第2次失效也停在 suspicious 不升 inactive
    （用于每日复活名额用尽时顺延，避免一次检测把大批作品同时放回推送池）。
    返回 {"changed": bool, "state": str, "revived": bool}。
    """
    now = now or utcnow()
    state = str(getattr(task, "link_state", "") or LINK_ACTIVE)
    if verdict == VERDICT_UNKNOWN:
        return {"changed": False, "state": state, "revived": False}
    if verdict == VERDICT_VALID:
        if state == LINK_SUSPICIOUS:
            task.link_state = LINK_ACTIVE
            task.updated_at = now
            return {"changed": True, "state": LINK_ACTIVE, "revived": False}
        return {"changed": False, "state": state, "revived": False}
    # invalid：两阶段
    if state == LINK_INACTIVE:
        return {"changed": False, "state": LINK_INACTIVE, "revived": False}
    if state == LINK_SUSPICIOUS:
        if hold_suspicious:
            # 名额用尽：保持 suspicious，但刷新时间到 now —— 这样间隔从本轮重新起算，
            # 不会每次巡检都把它算作「到期」反复尝试；下一轮 interval 后再放。
            task.updated_at = now
            return {"changed": False, "state": LINK_SUSPICIOUS, "revived": False}
        task.link_state = LINK_INACTIVE
        task.updated_at = now
        return {"changed": True, "state": LINK_INACTIVE, "revived": True}
    # active / unknown / 其它 → 第一次失效，置疑似
    task.link_state = LINK_SUSPICIOUS
    task.updated_at = now
    return {"changed": True, "state": LINK_SUSPICIOUS, "revived": False}


def should_hold_suspicious(verdict: str, state: str, revived_today: int, cap: int) -> bool:
    """本轮复活名额用尽时，第二次失效也只停在 suspicious 顺延。

    只对「第二次失效」生效（state 已是 suspicious），第一次失效照常置 suspicious
    记录信号；避免一次检测把大批作品同时塞回推送池。
    """
    return (verdict == VERDICT_INVALID
            and str(state or LINK_ACTIVE) == LINK_SUSPICIOUS
            and int(revived_today) >= int(cap))


def mark_v2_inactive_by_work_key(db: Session, work_key: str, *,
                                 now: datetime | None = None,
                                 share_ids: set[str] | None = None) -> int:
    """B 库删除/移出事件 → 该作品所有「有链接的已发布 v2 任务」直接置 inactive。

    删除事件是确定性失效信号（文件真没了），不走两阶段确认，一次即置 inactive。
    若给了 share_ids，则只置 share_url 里 shareId 命中这些 id 的任务（精准）；
    否则按 work_key 全置。返回改动行数。
    """
    now = now or utcnow()
    from .models import SCPublishTask

    rows = db.scalars(
        select(SCPublishTask).where(
            SCPublishTask.work_key == str(work_key or ""),
            SCPublishTask.status == "published",
            SCPublishTask.share_url.isnot(None),
            SCPublishTask.share_url != "",
            SCPublishTask.link_state.in_((LINK_ACTIVE, LINK_SUSPICIOUS)),
        )
    ).all()
    changed = 0
    for t in rows:
        if share_ids:
            sid, _code = parse_share_reference(str(t.share_url or ""))
            if sid not in share_ids:
                continue
        t.link_state = LINK_INACTIVE
        t.updated_at = now
        changed += 1
    return changed


def check_interval_days(db: Session) -> int:
    """巡检间隔（天），默认 1；可配 runtime_config.link_check_interval_days。"""
    try:
        return max(1, int(runtime_config.get(db, "link_check_interval_days") or 1))
    except (TypeError, ValueError):
        return 1


def due_tasks(db: Session, *, now: datetime | None, limit: int) -> list:
    """选出到期的巡检任务：已发布、有链接、非归档态。

    到期判据：link_state=suspicious 的作品上次检测距今天数 ≥ 间隔；
    active 的用 published_at 作为起点（首次巡检）。简单实现：按 published_at
    的「日」与今天日差 ≥ 间隔，suspicious 因每天推进也自然满足。
    """
    now = now or utcnow()
    from .models import SCPublishTask

    rows = db.scalars(
        select(SCPublishTask).where(
            SCPublishTask.status == "published",
            SCPublishTask.share_url.isnot(None),
            SCPublishTask.share_url != "",
            SCPublishTask.link_state.in_((LINK_ACTIVE, LINK_SUSPICIOUS)),
        ).order_by(SCPublishTask.id).limit(limit)
    ).all()
    interval = check_interval_days(db)
    out = []
    for t in rows:
        state = str(getattr(t, "link_state", "") or LINK_ACTIVE)
        # active：从 published_at 起算；suspicious（第1次失效）从 updated_at 起算，
        # 保证「连续2次」之间也隔满 interval，不会同一天被连判两次。
        base = as_utc(t.updated_at if state == LINK_SUSPICIOUS
                      else (t.published_at or t.created_at))
        if not base:
            continue
        if (now - base) >= timedelta(days=interval):
            out.append(t)
    return out
