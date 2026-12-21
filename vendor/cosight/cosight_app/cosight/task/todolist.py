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

import re
from typing import List, Optional, Dict, Tuple
import os
import platform
from pathlib import PureWindowsPath, PurePosixPath

from vendor.cosight.cosight_app.common.logger_util import logger


# 文件清单扫描的保护参数。
# 历史事故：extract_and_replace_paths 每次 mark_step 都无条件 os.walk 整个工作区，
# 在项目根目录（含 .git / vendor / __pycache__）下目录条目数十万，
# 实测 120s 都走不完 → 表现为「智能体执行到某一步就永久卡死」。
# 这里给深度/条目/目录三重上限，并跳过 VCS 与缓存目录。
_SCAN_SKIP_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", ".idea", ".vscode", ".pytest_cache",
        "__pycache__", "node_modules", ".mypy_cache", ".ruff_cache",
        ".tox", ".venv", "venv", ".eggs", ".cache", "dist-info",
    }
)
_SCAN_MAX_DEPTH = int(os.environ.get("COSIGHT_SCAN_MAX_DEPTH", "4") or 4)
_SCAN_MAX_ENTRIES = int(os.environ.get("COSIGHT_SCAN_MAX_ENTRIES", "800") or 800)

# 在文件开头添加全局字典
folder_files_map: Dict[str, List[str]] = {}
subfolder_files_map: Dict[str, List[str]] = {}
# 工作区文件清单缓存：{(folder_name, abs_workspace): files}
_workspace_files_cache: Dict[Tuple[str, str], List[Dict[str, str]]] = {}


class Plan:
    """Represents a single plan with steps, statuses, and execution details as a DAG."""

    def __init__(self, title: str = "", steps: List[str] = None, dependencies: Dict[int, List[int]] = None, work_space_path: str = ""):
        self.title = title
        self.steps = steps if steps else []
        # 使用步骤内容（中文）作为key存储状态、备注和详细信息
        self.step_statuses = {step: "not_started" for step in self.steps}
        self.step_notes = {step: "" for step in self.steps}
        self.step_details = {step: "" for step in self.steps}
        self.step_files = {step: "" for step in self.steps}
        # 存储每个步骤的工具调用信息
        self.step_tool_calls = {step: [] for step in self.steps}
        # 使用邻接表表示依赖关系
        if dependencies:
            self.dependencies = self._normalize_dependencies(dependencies)
        else:
            self.dependencies = {i: [i - 1] for i in range(1, len(self.steps))} if len(self.steps) > 1 else {}
        self.result = ""
        self.work_space_path = work_space_path if work_space_path else os.environ.get("WORKSPACE_PATH") or os.getcwd()

    def set_plan_result(self, plan_result):
        self.result = plan_result

    def get_plan_result(self):
        return self.result

    def get_ready_steps(self) -> List[int]:
        """获取所有前置依赖都已完成的步骤索引

        返回:
            List[int]: 可立即执行的步骤索引列表（返回所有符合条件的步骤）
        """
        logger.debug(f"get_ready_steps dependencies: {self.dependencies}")
        ready_steps = []
        for step_index in range(len(self.steps)):
            # 获取该步骤的所有依赖
            dependencies = self.dependencies.get(step_index, [])

            # 仅当依赖步骤已完成时才放行；blocked 不算完成（否则会空跑后续步）
            if all(
                self.step_statuses.get(self.steps[int(dep)]) == "completed"
                for dep in dependencies
            ):
                # 检查步骤本身是否未开始
                if self.step_statuses.get(self.steps[step_index]) == "not_started":
                    ready_steps.append(step_index)

        return ready_steps

    def update(self, title: Optional[str] = None, steps: Optional[List[str]] = None,
               dependencies: Optional[Dict[int, List[int]]] = None) -> None:
        """Update the plan with new title, steps, or dependencies while preserving completed steps."""
        if title:
            self.title = title
        if type(steps) == str:
            tmep_str = str(steps)
            steps = tmep_str.split("\n")
        if steps:
            # Preserve all existing steps and their statuses
            new_steps = []
            new_statuses = {}
            new_notes = {}
            new_details = {}
            new_tool_calls = {}

            # First, process all steps in the input order
            for step in steps:
                # If step exists in current steps and is started, preserve it
                if step in self.steps and self.step_statuses.get(step) != "not_started":
                    new_steps.append(step)
                    new_statuses[step] = self.step_statuses.get(step)
                    new_notes[step] = self.step_notes.get(step)
                    new_details[step] = self.step_details.get(step)
                    new_tool_calls[step] = self.step_tool_calls.get(step, [])
                # If step exists in current steps and is not started, preserve as not_started
                elif step in self.steps:
                    new_steps.append(step)
                    new_statuses[step] = "not_started"
                    new_notes[step] = self.step_notes.get(step)
                    new_details[step] = self.step_details.get(step)
                    new_tool_calls[step] = self.step_tool_calls.get(step, [])
                # If step is new, add as not_started
                else:
                    new_steps.append(step)
                    new_statuses[step] = "not_started"
                    new_notes[step] = ""
                    new_details[step] = ""
                    new_tool_calls[step] = []

            self.steps = new_steps
            self.step_statuses = new_statuses
            self.step_notes = new_notes
            self.step_details = new_details
            self.step_tool_calls = new_tool_calls
        logger.info(f"before update dependencies: {self.dependencies}")
        if dependencies:
            self.dependencies.clear()
            dependencies = self._normalize_dependencies(dependencies)
            self.dependencies.update(dependencies)
        else:
            # steps 可能为 None（只改标题/依赖的场景），此时按当前步骤数生成顺序依赖，
            # 不能直接 len(steps) —— 历史事故：NoneType 无 len() 直接抛 TypeError，
            # 导致「只改标题」的重新规划整轮失败。
            n_steps = len(steps) if steps else len(self.steps)
            self.dependencies = {i: [i - 1] for i in range(1, n_steps)} if n_steps > 1 else {}
        logger.info(f"after update dependencies: {self.dependencies}")

    def mark_step(self, step_index: int, step_status: Optional[str] = None, step_notes: Optional[str] = None) -> None:
        """Mark a single step with specific statuses, notes, and details.

        Args:
            step_index (int): Index of the step to update
            step_status (Optional[str]): New status for the step
            step_notes (Optional[str]): Notes for the step
        """
        # Validate step index
        if step_index < 0 or step_index >= len(self.steps):
            raise ValueError(f"Invalid step_index: {step_index}. Valid indices range from 0 to {len(self.steps) - 1}.")
        _notes_preview = ""
        if step_notes is not None:
            _s = str(step_notes).replace("\n", " ")
            _notes_preview = (_s[:240] + "…") if len(_s) > 240 else _s
        logger.info(
            "step_index: %s, step_status is %s, step_notes preview (%s chars): %s",
            step_index,
            step_status,
            len(str(step_notes)) if step_notes is not None else 0,
            _notes_preview,
        )
        step = self.steps[step_index]

        # Update step status
        if step_status is not None:
            self.step_statuses[step] = step_status

        # Update step notes
        if step_notes is not None:
            step_notes, file_path_info = process_text_with_workspace(step_notes, self.work_space_path)
            self.step_notes[step] = step_notes
            self.step_files[step] = file_path_info

        # Validate status if marking as completed
        if step_status == "completed":
            # Check if all dependencies are completed
            if not all(self.step_statuses[self.steps[int(dep)]] == "completed" for dep in
                       self.dependencies.get(step_index, [])):
                raise ValueError(f"Cannot complete step {step_index} before its dependencies are completed")

    def add_tool_call(self, step_index: int, tool_name: str, tool_args: str, tool_result: str = None) -> None:
        """Add tool call information to a specific step.

        Args:
            step_index (int): Index of the step (-1 for global/MCP tools)
            tool_name (str): Name of the tool called
            tool_args (str): Arguments passed to the tool
            tool_result (str): Result returned by the tool (deprecated, will be ignored)
        """
        # Handle global tools (MCP tools) with step_index = -1
        if step_index == -1:
            # Store global tools under a special key
            global_key = "__global_tools__"
            if global_key not in self.step_tool_calls:
                self.step_tool_calls[global_key] = []
            
            tool_call_info = {
                "tool_name": tool_name,
                "tool_args": tool_args,
                "tool_result": tool_result,
                "timestamp": self._get_current_timestamp()
            }
            self.step_tool_calls[global_key].append(tool_call_info)
            logger.info(f"Added global tool call: {tool_name}")
            return
        
        # Handle step-specific tools
        if step_index < 0 or step_index >= len(self.steps):
            raise ValueError(f"Invalid step_index: {step_index}. Valid indices range from 0 to {len(self.steps) - 1}.")
        
        step = self.steps[step_index]
        tool_call_info = {
            "tool_name": tool_name,
            "tool_args": tool_args,
            "tool_result": tool_result,
            "timestamp": self._get_current_timestamp()
        }
        
        if step not in self.step_tool_calls:
            self.step_tool_calls[step] = []
        self.step_tool_calls[step].append(tool_call_info)
        logger.info(f"Added tool call for step {step_index}: {tool_name}")

    def _get_current_timestamp(self) -> str:
        """Get current timestamp string."""
        from datetime import datetime
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _normalize_dependencies(self, dependencies: Dict[int, List[int]]) -> Dict[int, List[int]]:
        """将可能为 1 基编号的依赖转换为 0 基编号。

        处理要点：
        - 接受 JSON 传入时的字符串 key，统一转 int
        - 判断是否需要整体减 1：若 keys 与其值均不包含 0，且最小值 >= 1，则视为 1 基编号
        - 仅在满足上述条件时进行转换，否则原样返回
        """
        try:
            deps_int: Dict[int, List[int]] = {int(k): v for k, v in dependencies.items()}
        except Exception:
            deps_int = dependencies  # 已经是 int key
        # 统一将值也转为 int
        deps_int = {k: [int(d) for d in v] for k, v in deps_int.items()}
        if not deps_int:
            return deps_int
        keys = list(deps_int.keys())
        values = [d for v in deps_int.values() for d in v]
        # 若已包含 0，则认为是 0 基编号
        if 0 in keys or any(d == 0 for d in values):
            return deps_int
        # 若最小 key 和所有依赖值都 >=1，则视为 1 基编号，整体减 1
        if min(keys) >= 1 and (not values or min(values) >= 1):
            return {k - 1: [d - 1 for d in v] for k, v in deps_int.items()}
        return deps_int


    def get_progress(self) -> Dict[str, int]:
        """Get progress statistics of the plan."""
        return {
            "total": len(self.steps),
            "completed": sum(1 for status in self.step_statuses.values() if status == "completed"),
            "in_progress": sum(1 for status in self.step_statuses.values() if status == "in_progress"),
            "blocked": sum(1 for status in self.step_statuses.values() if status == "blocked"),
            "not_started": sum(1 for status in self.step_statuses.values() if status == "not_started")
        }

    def format(self, with_detail: bool = False, max_note_chars: Optional[int] = None) -> str:
        """Format the plan for display.

        Args:
            with_detail: include step_details when True
            max_note_chars: if set, truncate each step's notes to this many chars
                (last-step prompts must stay under LLM timeouts)
        """
        output = f"Plan: {self.title}\n"
        output += "=" * len(output) + "\n\n"

        progress = self.get_progress()
        output += f"Progress: {progress['completed']}/{progress['total']} steps completed "
        if progress['total'] > 0:
            percentage = (progress['completed'] / progress['total']) * 100
            output += f"({percentage:.1f}%)\n"
        else:
            output += "(0%)\n"

        output += f"Status: {progress['completed']} completed, {progress['in_progress']} in progress, "
        output += f"{progress['blocked']} blocked, {progress['not_started']} not started\n\n"
        output += "Steps:\n"

        for i, step in enumerate(self.steps):
            status_symbol = {
                "not_started": "[ ]",
                "in_progress": "[→]",
                "completed": "[✓]",
                "blocked": "[!]",
            }.get(self.step_statuses.get(step), "[ ]")

            # 显示依赖关系
            deps = self.dependencies.get(i, [])
            dep_str = f" (depends on: {', '.join(map(str, deps))})" if deps else ""
            output += f"Step{i} :{status_symbol} {step}{dep_str}\n"
            notes = self.step_notes.get(step) or ""
            if notes and max_note_chars and len(notes) > max_note_chars:
                notes = notes[:max_note_chars].rstrip() + f"\n…(notes 已截断，原 {len(self.step_notes.get(step) or '')} 字)"
            if notes:
                if with_detail:
                    output += f"   Notes: {notes}\nDetails: {self.step_details.get(step)}\n"
                else:
                    output += f"   Notes: {notes}\n"

        return output

    def has_blocked_steps(self) -> bool:
        """Check if there are any blocked steps in the plan.
        
        Returns:
            bool: True if any step is blocked, False otherwise
        """
        return any(status == "blocked" for status in self.step_statuses.values())


def get_last_folder_name(workspace_path: str) -> str:
    workspace_path = workspace_path if workspace_path else os.environ.get("WORKSPACE_PATH")
    if not workspace_path or not os.path.exists(workspace_path):
        raise ValueError(f"{workspace_path} 工作空间路径未设置。")

    current_os = platform.system()
    if current_os == 'Windows':
        path_obj = PureWindowsPath(workspace_path)
    else:
        path_obj = PurePosixPath(workspace_path)

    return path_obj.name


def extract_and_replace_paths(text: str, folder_name: str, workspace_path: str) -> Tuple[str, List[Dict[str, str]]]:
    # 支持的文件扩展名
    valid_extensions = r"(txt|md|pdf|docx|xlsx|csv|json|xml|html|png|jpg|jpeg|svg|py)"

    # ✅ Linux/macOS 风格: /xxx/yyy/zzz/file.ext
    # ✅ Windows 风格: C:\xxx\yyy\file.ext （或 UNC 网络路径 \\Server\Share\file.ext）
    path_file_pattern = rf'([a-zA-Z]:\\[^\s《》`]+?\.{valid_extensions}|/(?!downloads/)[^\s《》`]+?\.{valid_extensions})'

    # ✅ 中文书名号引用的文件名（不区分平台）
    quoted_file_pattern = rf'《([^《》\s]+?\.{valid_extensions})》'

    result_list: List[Dict[str, str]] = []

    # 初始化该文件夹的文件列表（如果不存在）
    if folder_name not in folder_files_map:
        folder_files_map[folder_name] = []

    def replace_path_file(match):
        full_path = match.group(1)
        # 已是面向用户的相对下载路径，勿改写（否则 workspace/downloads/x → workspacerun_xxx/x）
        low = full_path.replace("\\", "/").lower()
        if "workspace/downloads/" in low or low.startswith("downloads/"):
            return full_path
        # 已是 run_*/file 形态时，统一改成 downloads，避免对话里出现内部 run 目录
        base = os.path.basename(full_path.replace("\\", "/"))
        if re.match(r"(?i)run_\d{8}_\d{6}_\d+$", folder_name or ""):
            return f"workspace/downloads/{base}"
        filename = os.path.basename(full_path.replace("\\", "/"))
        return f"{folder_name}/{filename}"

    def replace_quoted_file(match):
        filename = match.group(1)
        if re.match(r"(?i)run_\d{8}_\d{6}_\d+$", folder_name or ""):
            return f"workspace/downloads/{filename}"
        return f"{folder_name}/{filename}"

    # 保护 `workspace/downloads/...` 不被 Unix 路径规则吃掉前缀
    protected: List[str] = []

    def _protect_dl(m):
        protected.append(m.group(0))
        return f"\x00DL{len(protected)-1}\x00"

    text_protected = re.sub(
        r"`?workspace/downloads/[^\s`]+`?",
        _protect_dl,
        text or "",
        flags=re.I,
    )

    new_text = re.sub(path_file_pattern, replace_path_file, text_protected)
    new_text = re.sub(quoted_file_pattern, replace_quoted_file, new_text)

    for i, raw in enumerate(protected):
        new_text = new_text.replace(f"\x00DL{i}\x00", raw)

    workspace_path = workspace_path if workspace_path else os.environ.get("WORKSPACE_PATH")
    logger.info(f"extract and replace paths >>>>>>>>>>>>>>>>>>>>>>>>>>>> work_space_path: {workspace_path}")
    # 再次读取工作空间目录下的所有文件（受深度/条目/跳过目录三重限制）
    if workspace_path:
        try:
            base_depth = os.path.abspath(workspace_path).rstrip(os.sep).count(os.sep)
            entries = 0
            truncated = False

            def _prune(_dirpath, dirnames, _dirfiles):
                """就地剔除过滤目录，os.walk 便不会进入（省掉大部分开销）。"""
                dirnames[:] = [d for d in dirnames if d not in _SCAN_SKIP_DIRS]

            for root, dirs, files in os.walk(workspace_path):
                _prune(root, dirs, files)
                depth = os.path.abspath(root).rstrip(os.sep).count(os.sep) - base_depth
                if depth > _SCAN_MAX_DEPTH:
                    dirs[:] = []
                    continue

                rel_path = os.path.relpath(root, workspace_path)

                if rel_path == ".":
                    for filename in files:
                        if entries >= _SCAN_MAX_ENTRIES:
                            truncated = True
                            break
                        if filename not in folder_files_map[folder_name]:
                            folder_files_map[folder_name].append(filename)
                            result_list.append({"name": filename, "path": f"{folder_name}/{filename}"})
                            entries += 1
                else:
                    folder_key = f"{folder_name}/{rel_path}"
                    if folder_key not in subfolder_files_map:
                        subfolder_files_map[folder_key] = []
                    for filename in files:
                        if entries >= _SCAN_MAX_ENTRIES:
                            truncated = True
                            break
                        if filename not in subfolder_files_map[folder_key]:
                            subfolder_files_map[folder_key].append(filename)
                            full_rel_path = f"{folder_name}/{rel_path}/{filename}"
                            result_list.append({"name": filename, "path": full_rel_path})
                            entries += 1

                if truncated:
                    logger.warning(
                        "workspace scan truncated at %s entries (depth<=%s): %s",
                        _SCAN_MAX_ENTRIES,
                        _SCAN_MAX_DEPTH,
                        workspace_path,
                    )
                    break
        except Exception as e:
            logger.error(f"Error reading workspace directory: {str(e)}", exc_info=True)

    return new_text, result_list


def process_text_with_workspace(text: str, work_space_path: str) -> Tuple[str, List[Dict[str, str]]]:
    """把文本里的绝对路径改写为工作区相对路径，并附带工作区文件清单。

    ⚠️ 性能：mark_step 每步会调用多次，而底层 extract_and_replace_paths 要扫目录。
    这里按「工作区路径」做一次进程内缓存，避免同一次任务里反复全盘遍历
    （历史事故：项目根目录作工作区时，每步扫描数十万条目，任务直接卡死）。
    目录清单对同一任务足够稳定；跨任务由 folder_name/工作区变化自然区分。
    """
    folder_name = get_last_folder_name(work_space_path)
    key = (folder_name, os.path.abspath(work_space_path) if work_space_path else "")
    cached = _workspace_files_cache.get(key)

    if cached is not None:
        # 缓存命中：只做纯文本路径改写（传入空工作区跳过目录扫描），复用完整清单
        text_out, _ = extract_and_replace_paths(text, folder_name, "")
        return text_out, cached

    text_out, files = extract_and_replace_paths(text, folder_name, work_space_path)
    _workspace_files_cache[key] = files
    return text_out, files
