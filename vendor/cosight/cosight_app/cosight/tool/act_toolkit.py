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

from typing import Optional

from vendor.cosight.cosight_app.cosight.task.todolist import Plan
from vendor.cosight.cosight_app.common.logger_util import logger

#: 拒绝前缀：Actor 看到后不得结束本步（见 base_agent._process_response）。
MARK_STEP_REJECT_PREFIX = "已拒绝 mark_step"

#: 笔记里出现这些措辞 = 「还能继续做」，禁止用 blocked 当进度条（线上：加框任务
#: 「方案已跑通但成品图未产出，故本步暂标 blocked」→ 依赖步全部卡死 → 验收无文件）。
_PREMATURE_BLOCK_HINTS = (
    "暂标 blocked",
    "待执行",
    "待完成",
    "下次继续",
    "即可置为 completed",
    "方案已跑通",
    "成品图未产出",
    "尚未产出",
    "未产出",
    "进度报告",
    "材料已准备",
    "素材准备（已完成）",
    "已解压",
    "已跑通",
)

_HARD_BLOCK_HINTS = (
    "filenotfounderror",
    "permissionerror",
    "no module named",
    "权限不足",
    "无法安装",
    "沙箱不可用",
    "无法绕过",
    "硬件不支持",
)

#: 加框/标注类任务：笔记只有清点/解压、没有成品路径 → 禁止 completed。
_INVENTORY_ONLY_HINTS = (
    "已解压",
    "namelist",
    "条目清单",
    "文件清单",
    "图片清单",
    "清点",
    "共 26",
    "共 27",
    "材料准备",
    "样式已解析",
    "对照样图",
)
# 注意：勿把裸 ".zip" 当交付——材料包常叫 2.zip，会误放行「只解压」
_DELIVERABLE_HINTS = (
    "_框选",
    "框选.png",
    "框选.jpg",
    "框选.jpeg",
    "boxed",
    "downloads/",
    "workspace/downloads",
    "xu_zhengxing_boxed",
    "标注图.zip",
    "框选.zip",
    "红框已",
    "已画框",
    "可下载",
)


def is_premature_blocked(step_status: Optional[str], step_notes: Optional[str]) -> bool:
    """True = 模型用 blocked 表示「还没做完」，应拒绝并要求继续执行。"""
    status = (step_status or "").strip().lower()
    if status != "blocked":
        return False
    notes = step_notes or ""
    low = notes.lower()
    if any(h in low for h in _HARD_BLOCK_HINTS):
        # 真硬错误：即便夹杂进度描述也允许 blocked
        # 但「FileNotFound 已解决 / 已解压」这类进度句仍视为可继续
        if any(h in notes for h in ("已解压", "方案已跑通", "PIL OK", "PIL_OK", "已可读")):
            return True
        return False
    if any(h in notes for h in _PREMATURE_BLOCK_HINTS):
        return True
    # 大段「已完成准备工作」却没有硬失败关键词 → 也视为过早 blocked
    if ("已完成" in notes or "已准备" in notes) and "无法" not in notes[:80]:
        return True
    return False


def is_premature_completed(step_status: Optional[str], step_notes: Optional[str]) -> bool:
    """True = 模型用 completed 交白卷（只解压/清点、无框选成品路径）。"""
    status = (step_status or "").strip().lower()
    if status != "completed":
        return False
    notes = step_notes or ""
    if not notes.strip():
        return True
    # 已有明确交付路径/成品名 → 放行
    if any(h in notes for h in _DELIVERABLE_HINTS):
        return False
    # 加框/标注语境 + 只有清点措辞
    boxish = any(
        k in notes
        for k in ("加框", "画框", "框选", "红框", "样图", "徐政兴", "姓名", "班级", "标注图")
    )
    inventory = any(h in notes for h in _INVENTORY_ONLY_HINTS)
    if boxish and inventory:
        return True
    if boxish and not any(h in notes for h in _DELIVERABLE_HINTS):
        return True
    return False


def is_mark_step_rejected(result: Optional[str]) -> bool:
    """Actor 用来判断：本次 mark_step 被拒，不得结束本步。"""
    return (result or "").lstrip().startswith(MARK_STEP_REJECT_PREFIX)


class ActToolkit:
    r"""A class representing a toolkit for executing steps in a plan and marking their status."""

    def __init__(self, plan: Optional[Plan] = None):
        self.plan = plan

    def mark_step(self, step_index: int, step_status: str=None, step_notes: str=None, **kwargs) -> str:
        r"""Mark a single step with specific status and notes.

        Args:
            step_index (int): Index of the step to update
            step_status (str): New status for the step, considering:
                - "completed": Step is fully executed AND correctly solved the problem
                - "blocked": Step cannot be completed OR did not correctly solve the problem
            step_notes (str): Additional notes for the step, including:
                - Detailed execution results
                - Problems encountered
                - Suggestions for next steps
                - Dependencies on other steps
                - Absolute file paths of any generated files

        Returns:
            dict: Success to mark step
        """
        # Infer step_status from kwargs if not provided.
        # 注意：拒绝文案里同时含 blocked/completed，禁止从长字符串瞎推断。
        if step_status is None:
            for key, value in kwargs.items():
                if key in ("step_notes", "notes", "step_note"):
                    continue
                if isinstance(value, str):
                    v = value.strip().lower()
                    if v in ("completed", "blocked"):
                        step_status = v
                        break

        # Infer step_notes from kwargs if not provided
        if step_notes is None:
            step_notes = " ".join(f"{k}: {v}" for k, v in kwargs.items() if k not in ["step_status", "step_notes"]) if kwargs else ""

        if is_premature_blocked(step_status, step_notes):
            preview = (step_notes or "").replace("\n", " ")
            if len(preview) > 180:
                preview = preview[:180] + "…"
            msg = (
                f"{MARK_STEP_REJECT_PREFIX}(blocked)：笔记显示任务仍可继续，禁止用 blocked 当进度条 "
                f"（否则后续步骤全部卡死、验收无文件）。请立刻继续 execute_code："
                f"解压→Pillow/OpenCV 画红框→写出标注图 zip 到 downloads，"
                f"成功后再 mark_step(completed) 并写明 zip 路径。笔记摘要：{preview}"
            )
            logger.info(
                "ActToolkit reject premature blocked: step=%s notes=%s",
                step_index,
                preview,
            )
            return msg

        if is_premature_completed(step_status, step_notes):
            preview = (step_notes or "").replace("\n", " ")
            if len(preview) > 180:
                preview = preview[:180] + "…"
            msg = (
                f"{MARK_STEP_REJECT_PREFIX}(completed)：笔记只有清点/解压/样式说明，"
                f"没有标注图 zip 路径（须含 框选 或 downloads/*.zip）。"
                f"禁止把「材料已列出」当成交付完成。请立刻 execute_code 画红框并打包，"
                f"再 mark_step(completed)。笔记摘要：{preview}"
            )
            logger.info(
                "ActToolkit reject premature completed: step=%s notes=%s",
                step_index,
                preview,
            )
            return msg

        self.plan.mark_step(step_index, step_status, step_notes)
        result = f"Step {step_index}: step_status is {step_status}, step_notes is {step_notes} "
        notes_preview = (step_notes or "").replace("\n", " ")
        if len(notes_preview) > 160:
            notes_preview = notes_preview[:160] + "…"
        logger.info(
            "ActToolkit mark_step: step=%s status=%s notes=%s",
            step_index,
            step_status,
            notes_preview,
        )
        return result
