"""小说生命周期路由 — Phase 5 从 AutopilotDaemon 收拢到 engine/runtime"""
from __future__ import annotations

import logging
from typing import Any

from domain.novel.entities.novel import Novel, NovelStage, AutopilotStatus

from engine.runtime.act_planning_delegate import run_act_planning
from engine.runtime.audit_delegate import run_chapter_audit
from engine.runtime.macro_planning_delegate import run_macro_planning

logger = logging.getLogger(__name__)


def _is_novel_deleted(host: Any, novel: Novel) -> bool:
    """检查小说是否已被删除（用于区分 FK 失败 vs 真正的运行时错误）。"""
    try:
        status = host._read_autopilot_status_ephemeral(novel.novel_id)
        return status is None
    except Exception:
        return False


def _active_invocation_state(novel_id: str) -> dict[str, Any]:
    from application.ai_invocation.autopilot.shared_state import read_autopilot_shared_state

    return read_autopilot_shared_state(novel_id)


def _terminal_invocation_statuses() -> frozenset[str]:
    """与 AutopilotRecoveryPolicy 共用同一套「已终止」判定，避免两处逻辑分叉。"""
    try:
        from application.engine.services.autopilot_recovery_policy import (
            TERMINAL_INVOCATION_STATUSES,
        )

        return frozenset(TERMINAL_INVOCATION_STATUSES)
    except Exception:
        return frozenset({"failed", "cancelled"})


async def _has_persisted_macro_structure(host: Any, novel_id: str) -> bool:
    """Use the story tree as the source of truth for stage advancement."""
    nodes = await host.story_node_repo.get_by_novel(novel_id)
    return any(getattr(getattr(node, "node_type", None), "value", "") == "volume" for node in nodes)


async def _reopen_completed_stage(host: Any, novel: Novel) -> str:
    """``completed`` 阶段的自愈：目标章数未被满足时把阶段拉回可推进状态。

    返回改写后的阶段名；返回空串表示确实已经写完（不需要推进）。
    ``completed`` 在状态机里没有推进分支，一旦目标章数被调大就会永久空转，
    因此这里做一次兜底，避免恢复策略失败时守护进程静默打转。
    """
    try:
        target = int(getattr(novel, "target_chapters", 0) or 0)
    except (TypeError, ValueError):
        target = 0
    if target <= 0:
        return ""
    try:
        completed = int(host._count_completed_chapters(novel.novel_id))
    except Exception:
        logger.debug("[%s] 读取已完成章数失败，跳过 completed 自愈", novel.novel_id, exc_info=True)
        return ""
    if completed >= target:
        return ""

    novel_id = novel.novel_id.value
    if not await _has_persisted_macro_structure(host, novel_id):
        novel.current_stage = NovelStage.MACRO_PLANNING
    else:
        nodes = await host.story_node_repo.get_by_novel(novel_id)
        has_pending_chapter = any(
            getattr(getattr(node, "node_type", None), "value", "") == "chapter"
            and int(getattr(node, "number", 0) or 0) > completed
            for node in nodes
        )
        novel.current_stage = NovelStage.WRITING if has_pending_chapter else NovelStage.ACT_PLANNING

    logger.warning(
        "[%s] completed 但只写了 %s/%s 章，阶段自愈为 %s",
        novel.novel_id,
        completed,
        target,
        novel.current_stage.value,
    )
    host._save_novel_state(novel)
    return novel.current_stage.value


async def process_novel(host: Any, novel: Novel) -> None:
    """处理单个小说（全流程状态机路由）"""
    from application.engine.services.shared_state_repository import daemon_novel_run

    with daemon_novel_run(novel.novel_id.value, novel.autopilot_run_epoch):
        await _process_novel(host, novel)


async def _process_novel(host: Any, novel: Novel) -> None:
    try:
        try:
            from application.engine.services.autopilot_recovery_policy import AutopilotRecoveryPolicy
            from application.engine.services.chapter_generation_workspace import ChapterGenerationWorkspace

            policy = AutopilotRecoveryPolicy(workspace=ChapterGenerationWorkspace())
            decision = policy.decide_on_daemon_tick(novel)
            policy.apply_transient_cleanup(decision)
            if decision.next_stage and decision.next_stage != novel.current_stage.value:
                try:
                    novel.current_stage = NovelStage(decision.next_stage)
                    host._update_shared_state(
                        novel.novel_id.value,
                        current_stage=decision.next_stage,
                        autopilot_recovery_reason=decision.reason,
                    )
                    host._save_novel_state(novel)
                    logger.info("[%s] 恢复策略修正阶段为 %s：%s", novel.novel_id, decision.next_stage, decision.reason)
                except ValueError:
                    logger.debug("[%s] 恢复策略返回未知阶段: %s", novel.novel_id, decision.next_stage)
            elif decision.reason:
                host._update_shared_state(
                    novel.novel_id.value,
                    autopilot_recovery_reason=decision.reason,
                )
            if decision.clear_pending_invocation:
                host._update_shared_state(
                    novel.novel_id.value,
                    active_invocation_session_id="",
                    active_invocation_operation="",
                    active_invocation_node_key="",
                    active_invocation_status="",
                    active_invocation_policy="",
                    has_active_invocation=False,
                    requires_ai_review=False,
                    autopilot_pause_reason="",
                )
        except Exception as recovery_error:
            logger.debug("[%s] 恢复策略执行失败（继续原流程）: %s", novel.novel_id, recovery_error)

        try:
            from application.engine.services.novel_stop_signal import is_novel_stopped, clear_local_novel_stop

            if is_novel_stopped(novel.novel_id.value):
                db_status = host._read_autopilot_status_ephemeral(novel.novel_id)
                if db_status == AutopilotStatus.RUNNING:
                    clear_local_novel_stop(novel.novel_id.value)
                    logger.info("[%s] process_novel: 清除残留停止信号", novel.novel_id)
        except Exception:
            pass

        if not host._is_still_running(novel):
            logger.info("[%s] 用户已停止自动驾驶，跳过本轮", novel.novel_id)
            return

        stage_name = novel.current_stage.value
        logger.debug("[%s] 当前阶段: %s", novel.novel_id, stage_name)

        if novel.current_stage in (NovelStage.PLANNING, NovelStage.MACRO_PLANNING):
            if novel.current_stage == NovelStage.PLANNING:
                logger.info("[%s] 旧版 planning 阶段归一为 macro_planning", novel.novel_id)
                novel.current_stage = NovelStage.MACRO_PLANNING
                try:
                    host._save_novel_state(novel)
                except Exception:
                    logger.debug("[%s] planning 阶段归一落库失败，将继续执行宏观规划", novel.novel_id, exc_info=True)
            logger.info("[%s] 开始宏观规划", novel.novel_id)
            await run_macro_planning(host, novel)
        elif novel.current_stage == NovelStage.ACT_PLANNING:
            logger.info("[%s] 开始幕级规划 (第 %s 幕)", novel.novel_id, novel.current_act + 1)
            await run_act_planning(host, novel)
        elif novel.current_stage == NovelStage.WRITING:
            logger.info("[%s] 开始写作 (第 %s 幕)", novel.novel_id, novel.current_act + 1)
            from engine.runtime.writing_delegate import run_writing

            await run_writing(host, novel)
        elif novel.current_stage == NovelStage.AUDITING:
            logger.info("[%s] 开始审计", novel.novel_id)
            await run_chapter_audit(host, novel)
        elif novel.current_stage == NovelStage.PAUSED_FOR_REVIEW:
            from application.engine.services.audit_snapshot import requires_style_review

            if requires_style_review(getattr(novel, "generation_prefs", None), getattr(novel, "last_audit_issues", [])):
                return
            if getattr(novel, "auto_approve_mode", False):
                shared = _active_invocation_state(novel.novel_id.value)
                active_status = str(shared.get("active_invocation_status") or "").strip().lower()
                # ``failed`` / ``cancelled`` 是已经跑完的状态，不能当成「还在跑」。
                # 否则守护进程会永远卡在审阅闸门上（2026-12-06 卡 1 天、
                # 2026-12-12 卡 9 小时）。重试还是跳过由 AutopilotRecoveryPolicy 决定，
                # 这里只负责不让一次失败的调用被误判成进行中。
                if shared.get("has_active_invocation") and active_status not in _terminal_invocation_statuses():
                    logger.info(
                        "[%s] 全自动模式：invocation 尚未完成，保持等待 status=%s session=%s",
                        novel.novel_id,
                        shared.get("active_invocation_status") or "unknown",
                        shared.get("active_invocation_session_id") or "",
                    )
                    return
                if not await _has_persisted_macro_structure(host, novel.novel_id.value):
                    logger.warning("[%s] 全自动模式：宏观结构尚未落库，返回宏观规划", novel.novel_id)
                    novel.current_stage = NovelStage.MACRO_PLANNING
                    host._save_novel_state(novel)
                    return
                logger.info("[%s] 全自动模式：宏观结构已落库，跳过人工审阅", novel.novel_id)
                novel.current_stage = NovelStage.ACT_PLANNING
                host._save_novel_state(novel)
                return
            logger.debug("[%s] 等待人工审阅", novel.novel_id)
            return
        elif novel.current_stage == NovelStage.COMPLETED:
            # completed 不是终态：目标章数上调后必须能继续写（见 _reopen_completed_stage）
            try:
                target = int(getattr(novel, "target_chapters", 0) or 0)
                completed = int(host._count_completed_chapters(novel.novel_id))
                if target > 0 and completed < target:
                    await _reopen_completed_stage(host, novel)
                    return
                if target > 0 and completed >= target:
                    return
            except Exception:
                logger.debug("[%s] 无法按目标章数判定 completed 状态，改用叙事闭包守卫", novel.novel_id)
            # 无法判定完成章数时，按上游叙事闭包守卫重新校验（legacy completed 自愈）
            from engine.runtime.narrative_progress_guard import enforce_progress
            await enforce_progress(host, novel, writing=True)
            return

        host._merge_autopilot_status_from_db(novel)
        if novel.autopilot_status == AutopilotStatus.RUNNING:
            if host.circuit_breaker:
                host.circuit_breaker.record_success()
            novel.consecutive_error_count = 0
        else:
            logger.info("[%s] 本轮结束（用户已停止，不再计成功/重置熔断）", novel.novel_id)
        host._save_novel_state(novel)
        logger.debug("[%s] 状态已保存", novel.novel_id)

    except Exception as e:
        logger.error("[%s] 处理失败: %s", novel.novel_id, e, exc_info=True)

        if _is_novel_deleted(host, novel):
            logger.warning("[%s] 小说已被删除，放弃本轮处理（不累计错误）", novel.novel_id)
            return

        host._merge_autopilot_status_from_db(novel)
        if novel.autopilot_status != AutopilotStatus.RUNNING:
            logger.info("[%s] 处理异常但用户已停止，不累计熔断/失败次数", novel.novel_id)
            host._save_novel_state(novel)
            return

        if host.circuit_breaker:
            host.circuit_breaker.record_failure()
        novel.consecutive_error_count = (novel.consecutive_error_count or 0) + 1

        if novel.consecutive_error_count >= 3:
            logger.error("[%s] 连续失败 %s 次，挂起等待急救", novel.novel_id, novel.consecutive_error_count)
            novel.autopilot_status = AutopilotStatus.ERROR
        else:
            logger.warning("[%s] 连续失败 %s/3 次", novel.novel_id, novel.consecutive_error_count)
        host._save_novel_state(novel)
