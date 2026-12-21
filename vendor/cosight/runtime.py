# -*- coding: utf-8 -*-
"""Bundled Co-Sight Planner + Actor orchestrator (vendored)."""
from __future__ import annotations

import os
import time
from threading import Thread

from vendor.cosight.cosight_app.cosight.agent.actor.instance.actor_agent_instance import (
    create_actor_instance,
)
from vendor.cosight.cosight_app.cosight.agent.actor.task_actor_agent import TaskActorAgent
from vendor.cosight.cosight_app.cosight.agent.planner.instance.planner_agent_instance import (
    create_planner_instance,
)
from vendor.cosight.cosight_app.cosight.agent.planner.task_plannr_agent import TaskPlannerAgent
from vendor.cosight.cosight_app.cosight.task.task_manager import TaskManager
from vendor.cosight.cosight_app.cosight.task.todolist import Plan
from vendor.cosight.cosight_app.cosight.task.time_record_util import time_record
from vendor.cosight.cosight_app.common.logger_util import logger


def _notes_look_deliverable(text: str, *, news: bool, turbo: bool) -> bool:
    """判断一段 step_notes 是否已经构成「可直接交付给用户的正文」。

    收紧历史：旧版只看长度 + 关键词，导致「审计日志片段」「工具报错堆栈」
    这类几百字但毫无交付价值的文本被当成成品，整轮任务提前收敛、后续步骤被跳过。
    现在额外要求：
      - 不能是计划/过程复述（Progress:、Steps:、Notes: 这些是 Plan.format 的形态）
      - 不能是报错堆栈
      - 必须带正文结构（Markdown 标题或列表）或有实质信息密度
    """
    last = (text or "").strip()
    if len(last) < 500:
        return False
    # 失败/拦截备注不当作可交付正文
    fail_hints = ("已跳过", "被拦截", "无法完成", "Execution error", "禁止", "Skip tool")
    if any(h in last for h in fail_hints) and len(last) < 1200:
        return False
    # 计划/过程复述不是成品（Plan.format 的固定头部）
    if "Progress:" in last[:400] or "\nSteps:\n" in last[:800]:
        return False
    # 报错堆栈不是成品
    if "Traceback (most recent call last)" in last:
        return False

    # 正文结构：Markdown 标题 / 列表 / 明确小节
    has_structure = (
        "\n##" in last
        or last.startswith("#")
        or "\n- " in last
        or "\n* " in last
        or "\n1." in last
    )

    if news:
        has_src = "原文" in last or "http://" in last or "https://" in last
        return has_src and len(last) >= 800

    if turbo:
        # 极致模式放宽长度，但必须「有结构」或「有链接/原文」，
        # 避免纯日志片段凭长度蒙混过关。
        return len(last) >= 1200 and (has_structure or "http" in last or "原文" in last)

    return False


def _reuse_completed_notes_as_final(plan: Plan, question: str = "") -> str:
    """优先选用已完成步骤中「可交付」的 Notes，避免被后续 blocked 短备注盖住。"""
    if plan is None:
        return ""
    notes = getattr(plan, "step_notes", None) or {}
    statuses = getattr(plan, "step_statuses", None) or {}
    steps = list(getattr(plan, "steps", None) or [])
    news = (os.environ.get("COSIGHT_NEWS_BRIEF") or "").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )
    turbo = (os.environ.get("TURBO_MODE") or "").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )
    best = ""
    for s in steps:
        # 只看 completed；blocked 的失败文案不当作最终答案
        if statuses.get(s) != "completed":
            continue
        n = (notes.get(s) or "").strip()
        if _notes_look_deliverable(n, news=news, turbo=turbo) and len(n) >= len(best):
            best = n
    return best


def _skip_remaining_steps_if_deliverable(plan: Plan) -> bool:
    """前序步骤 Notes 已可交付时，标记后续未开始步骤为完成，避免空转。

    ⚠️ 安全闸门（历史事故）
    ----------------------
    本函数被 execute() 的主循环调用，用来「已经拿到成品就不要再空跑后续步」。
    旧版在 `not active_threads` 时无条件执行，而主循环是「先 sleep 0.1 再取
    ready_steps 起线程」，多线程 + 依赖 DAG 下存在这个窗口：

        步骤 0 线程结束 → active_threads 被清空 → 本函数把步骤 1 标成 completed
        → 步骤 1 还没被调度就已经「完成」，其工作被永久丢弃

    修复：只有在**所有步骤都已进入终态**（没有 not_started 步骤）时才允许跳过；
    只要还有 not_started 步骤，说明它们本来就会被主循环调度，绝不能提前判负。
    """
    steps = list(getattr(plan, "steps", None) or [])
    statuses = getattr(plan, "step_statuses", None) or {}
    # 还有未开始的步骤 → 它们即将被调度，此时收敛会误杀
    if any(statuses.get(s) == "not_started" for s in steps):
        return False

    ready = _reuse_completed_notes_as_final(plan)
    if not ready:
        return False

    skipped = 0
    for i, step in enumerate(steps):
        if plan.step_statuses.get(step) != "not_started":
            continue
        try:
            plan.mark_step(
                i,
                step_status="completed",
                step_notes="已跳过：前序步骤 Notes 已含可交付正文，无需重复执行。",
            )
            skipped += 1
        except Exception as e:
            logger.warning("Skip remaining step %s failed: %s", i, e)
    if skipped:
        logger.info(
            "Skip %s remaining step(s): prior notes already deliverable (%s chars)",
            skipped,
            len(ready),
        )
        try:
            from vendor.cosight.cosight_app.cosight.task.plan_report_manager import (
                plan_report_event_manager,
            )

            plan_report_event_manager.publish("plan_process", plan)
        except Exception:
            pass
    return skipped > 0


class CoSight:
    def __init__(
        self,
        plan_llm,
        act_llm,
        tool_llm,
        vision_llm,
        work_space_path: str = None,
        message_uuid: str | None = None,
    ):
        self.work_space_path = work_space_path or os.getenv("WORKSPACE_PATH") or os.getcwd()
        self.plan_id = message_uuid if message_uuid else f"plan_{int(time.time())}"
        self.plan = Plan()
        TaskManager.set_plan(self.plan_id, self.plan)

        plan_llm.set_trace_context(
            trace_id=None,
            session_id=self.plan_id,
            tags=["planning"],
            metadata={"agent_type": "planner", "plan_id": self.plan_id},
        )
        act_llm.set_trace_context(
            trace_id=None,
            session_id=self.plan_id,
            tags=["execution"],
            metadata={"agent_type": "actor", "plan_id": self.plan_id},
        )
        tool_llm.set_trace_context(
            trace_id=None,
            session_id=self.plan_id,
            tags=["tool"],
            metadata={"agent_type": "tool", "plan_id": self.plan_id},
        )
        vision_llm.set_trace_context(
            trace_id=None,
            session_id=self.plan_id,
            tags=["vision"],
            metadata={"agent_type": "vision", "plan_id": self.plan_id},
        )

        self.task_planner_agent = TaskPlannerAgent(
            create_planner_instance("task_planner_agent"), plan_llm, self.plan_id
        )
        self.act_llm = act_llm
        self.tool_llm = tool_llm
        self.vision_llm = vision_llm

    @time_record
    def execute(self, question, output_format=""):
        task_metadata = {
            "task_question": question[:200] if len(question) > 200 else question,
            "plan_id": self.plan_id,
        }

        for llm in [self.task_planner_agent.llm, self.act_llm, self.tool_llm, self.vision_llm]:
            if hasattr(llm, "current_metadata"):
                llm.current_metadata.update(task_metadata)

        create_task = question
        retry_count = 0
        while not self.plan.get_ready_steps() and retry_count < 3:
            create_result = self.task_planner_agent.create_plan(create_task, output_format)
            create_task += (
                f"\nThe plan creation result is: {create_result}\n"
                "Creation failed, please carefully review the plan creation rules "
                "and select the create_plan tool to create the plan"
            )
            retry_count += 1

        active_threads = {}

        while True:
            # 收敛判定只在「没有线程在跑」时尝试，且函数内部还有第二道闸门
            # （存在 not_started 步骤就拒绝跳过），两者叠加才不会误杀待调度步骤。
            if not active_threads:
                _skip_remaining_steps_if_deliverable(self.plan)

            ready_steps = self.plan.get_ready_steps()

            for step_index in ready_steps:
                if step_index not in active_threads:
                    logger.info(f"Starting new step {step_index}")
                    thread = Thread(target=self._execute_single_step, args=(question, step_index))
                    thread.daemon = True
                    thread.start()
                    active_threads[step_index] = thread

            completed_steps = []
            for step_index, thread in active_threads.items():
                if not thread.is_alive():
                    completed_steps.append(step_index)

            for step_index in completed_steps:
                del active_threads[step_index]
                logger.info(f"Step {step_index} completed and thread removed")

            if not active_threads and not ready_steps:
                # 收尾前再判一次：可能最后一批步骤刚跑完，需要把「仍有 not_started
                # 但依赖已满足」的步骤补上（正常路径下 ready_steps 已为空，此调用
                # 只在存在被判定为可交付的成品时才真正跳过任何步骤）。
                if _skip_remaining_steps_if_deliverable(self.plan):
                    continue
                logger.info("No more ready steps to execute and no active threads")
                break

            time.sleep(0.1)

        ready_reply = _reuse_completed_notes_as_final(self.plan, question)
        if ready_reply:
            logger.info("Skip finalize_plan: reuse completed step notes (%s chars)", len(ready_reply))
            try:
                self.plan.result = ready_reply
            except Exception:
                pass
            return ready_reply
        return self.task_planner_agent.finalize_plan(question, output_format)

    def _execute_single_step(self, question, step_index):
        try:
            logger.info(f"Starting execution of step {step_index}")
            task_actor_agent = TaskActorAgent(
                create_actor_instance(f"actor_for_step_{step_index}", self.work_space_path),
                self.act_llm,
                self.vision_llm,
                self.tool_llm,
                self.plan_id,
                work_space_path=self.work_space_path,
            )
            result = task_actor_agent.act(question=question, step_index=step_index)
            logger.info(f"Completed execution of step {step_index} with result: {result}")
        except Exception as e:
            logger.error(f"Error executing step {step_index}: {e}", exc_info=True)

    def execute_steps(self, question, ready_steps):
        from threading import Semaphore
        from queue import Queue

        results = {}
        result_queue = Queue()
        semaphore = Semaphore(min(5, len(ready_steps)))

        def execute_step(step_index):
            semaphore.acquire()
            try:
                logger.info(f"Starting execution of step {step_index}")
                task_actor_agent = TaskActorAgent(
                    create_actor_instance(f"actor_for_step_{step_index}", self.work_space_path),
                    self.act_llm,
                    self.vision_llm,
                    self.tool_llm,
                    self.plan_id,
                    work_space_path=self.work_space_path,
                )
                result = task_actor_agent.act(question=question, step_index=step_index)
                logger.info(f"Completed execution of step {step_index} with result: {result}")
                result_queue.put((step_index, result))
            finally:
                semaphore.release()

        threads = []
        for step_index in ready_steps:
            thread = Thread(target=execute_step, args=(step_index,))
            thread.start()
            threads.append(thread)

        for thread in threads:
            thread.join()

        while not result_queue.empty():
            step_index, result = result_queue.get()
            results[step_index] = result

        return results
