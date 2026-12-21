# Copyright 2025 ZTE Corporation.
# All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

import ast
from typing import List, Optional, Dict

from vendor.cosight.cosight_app.cosight.agent.planner.plan_validation import (
    validate_plan_payload,
    validate_plan_steps as validate_plan_steps_only,
)
from vendor.cosight.cosight_app.cosight.task.plan_report_manager import plan_report_event_manager
from vendor.cosight.cosight_app.cosight.task.todolist import Plan
from vendor.cosight.cosight_app.common.logger_util import logger


class PlanToolkit:
    r"""A class representing a toolkit for creating and managing a single plan."""

    def __init__(self, plan: Optional[Plan] = None):
        self.plan = plan

    def create_plan(self, title: str, steps: List[str], dependencies: Optional[Dict[int, List[int]]] = None) -> str:
        r"""Create a new plan with the given title, steps, and dependencies.

        Args:
            title (str): Title for the plan
            steps (List[str]): List of steps for the plan
            dependencies (Optional[Dict[int, List[int]]]): Dictionary of step dependencies
                e.g., {1: [0]} means step 1 depends on step 0. If None, steps will be sequential.

        Returns:
            str: Success message with plan details
        """
        logger.info(
            f"create plan, title is {title}, steps is {steps}, dependencies({type(dependencies)}) is {dependencies}")

        if dependencies and isinstance(dependencies, str):
            try:
                dependencies = ast.literal_eval(dependencies)
            except Exception as e:
                logger.error(f"Plan Warning: not literal_eval('{dependencies}') to dict, raise error: {str(e)}",
                             exc_info=True)
                dependencies = None

        # ---- 计划质量闸门：不合格就不落库，把原因回灌给 Planner 重新规划 ----
        clean_steps, clean_deps, err = validate_plan_payload(steps, dependencies)
        if err:
            logger.warning("create_plan rejected: %s | steps=%s", err, steps)
            return (
                f"Plan rejected\n\n"
                f"原因：{err}\n\n"
                "请修正后重新调用 create_plan（标题 + 步骤列表 + 依赖项索引从 0）。"
            )
        steps = clean_steps
        dependencies = clean_deps

        # Generate sequential dependencies if None
        if dependencies is None and len(steps) > 1:
            dependencies = {i: [i - 1] for i in range(1, len(steps))}

        self.plan.update(title, steps, dependencies)
        result = f"Plan created successfully\n\n{self.plan.format()}"
        plan_report_event_manager.publish("plan_created", self.plan)
        logger.info(result)
        return result

    def update_plan(self, title: Optional[str] = None, steps: Optional[List[str]] = None,
                    dependencies: Optional[Dict[int, List[int]]] = None) -> str:
        r"""Update the existing plan with new title, steps, or dependencies while preserving completed steps.

        Args:
            title (Optional[str]): New title for the plan
            steps (Optional[List[str]]): New list of steps for the plan
            dependencies (Optional[Dict[int, List[int]]]): New dependencies between steps

        Returns:
            str: Success message with updated plan details
        """
        if self.plan is None:
            return "No plan exists. Create a plan with the 'create' command."

        logger.info(
            f"update plan, title is {title}, steps is {steps}, dependencies({type(dependencies)}) is {dependencies}")

        if dependencies and isinstance(dependencies, str):
            try:
                dependencies = ast.literal_eval(dependencies)
            except Exception as e:
                logger.error(f"Plan Warning: not literal_eval('{dependencies}') to dict, raise error: {str(e)}",
                             exc_info=True)
                dependencies = None

        # ---- 计划质量闸门（update 同样不能落非法计划）----
        # steps 为 None 表示「只改标题/依赖」，此时沿用现有步骤列表做依赖校验；
        # 注意：check_steps 只用于校验，绝不能回填给 plan.update，
        # 否则会把「保留已完成步骤」的既有语义改成「整表覆盖」。
        if steps is None:
            check_steps = list(getattr(self.plan, "steps", None) or [])
        else:
            check_steps, s_err = validate_plan_steps_only(steps)
            if s_err:
                logger.warning("update_plan rejected: %s | steps=%s", s_err, steps)
                return f"Plan rejected\n\n原因：{s_err}\n\n请修正后重新调用 update_plan。"

        _, clean_deps, err = validate_plan_payload(check_steps, dependencies)
        if err:
            logger.warning("update_plan rejected: %s | steps=%s deps=%s", err, steps, dependencies)
            return f"Plan rejected\n\n原因：{err}\n\n请修正后重新调用 update_plan。"

        if steps is not None:
            steps = check_steps
        dependencies = clean_deps

        self.plan.update(title, steps, dependencies)
        result = f"Plan updated successfully\n\n{self.plan.format()}"
        plan_report_event_manager.publish("plan_updated", self.plan)
        logger.info(f"update result is {result}")
        return result
