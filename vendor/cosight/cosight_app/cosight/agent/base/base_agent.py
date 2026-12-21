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

import inspect
import json
import os
import sys
import time
from typing import List, Dict, Any, Optional

import asyncio
from concurrent.futures import ThreadPoolExecutor
from vendor.cosight.cosight_app.agent_dispatcher.domain.plan.action.skill.mcp.engine import MCPEngine
from vendor.cosight.cosight_app.agent_dispatcher.infrastructure.entity.AgentInstance import AgentInstance
from vendor.cosight.cosight_app.cosight.agent.base.skill_to_tool import convert_skill_to_tool,get_mcp_tools,convert_mcp_tools
from vendor.cosight.cosight_app.cosight.llm.chat_llm import ChatLLM
from vendor.cosight.cosight_app.cosight.task.time_record_util import time_record
from vendor.cosight.cosight_app.cosight.tool.tool_result_processor import ToolResultProcessor
from vendor.cosight.cosight_app.cosight.task.plan_report_manager import plan_report_event_manager
from vendor.cosight.cosight_app.common.logger_util import logger
from vendor.cosight.cosight_app.cosight.agent.base.tool_arg_mapping import FUNCTION_ARG_MAPPING
from vendor.cosight.cosight_config.config import get_turbo_mode

_SEARCH_TOOL_NAMES = {
    "deep_search",
    "deepseek_search",
    "tavily_search",
    "get_today_news",
    "search_baidu",
    "search_google",
    "search_duckgo",
    "search_wiki",
    "fetch_webpage",
}
_EXPORT_TOOL_NAMES = {"file_saver", "markdown_to_word", "create_html_report"}


def _env_flag(name: str) -> bool:
    return (os.environ.get(name) or "0").strip().lower() in ("1", "true", "yes", "on", "enabled")


def _primary_search_tool(names: List[str]) -> str:
    deep_on = _env_flag("COSIGHT_DEEP_SEARCH") or _env_flag("COSIGHT_ENABLE_DEEP_SEARCH")
    news = _env_flag("COSIGHT_NEWS_BRIEF")
    if news:
        # 新闻简报：只用 get_today_news，禁止广搜落到汇总页
        order = (
            "get_today_news",
        )
    elif deep_on:
        order = (
            "deep_search",
            "deepseek_search",
            "tavily_search",
            "get_today_news",
            "search_baidu",
            "search_google",
            "search_duckgo",
        )
    else:
        order = (
            "get_today_news",
            "deepseek_search",
            "tavily_search",
            "search_baidu",
            "search_google",
            "search_duckgo",
        )
    present = [n for n in names if n in _SEARCH_TOOL_NAMES]
    for cand in order:
        if cand in present:
            return cand
    return present[0] if present else ""


class BaseAgent:
    def __init__(self, agent_instance: AgentInstance, llm: ChatLLM, functions: {}, plan_id: str = None):
        self.agent_instance = agent_instance
        self.llm = llm
        self.tools = []
        self.mcp_tools = []
        self.mcp_tools = get_mcp_tools(self.agent_instance.template.skills)
        for skill in self.agent_instance.template.skills:
            self.tools.extend(convert_skill_to_tool(skill.model_dump(), 'en'))
        self.tools.extend(convert_mcp_tools(self.mcp_tools))
        self.functions = functions
        self.history = []
        self.plan_id = plan_id
        self._tool_event_sequence = 0  # 工具事件序列号
        self._file_saver_call_count = {}  # 记录每个步骤的file_saver调用次数
        # Only set plan to None if it hasn't been set by subclass
        if not hasattr(self, 'plan'):
            self.plan = None  # Will be set by subclasses that have access to Plan

    @staticmethod
    def _coalesce_execute_code_args(args_dict: Dict[str, Any], raw: str) -> Dict[str, Any]:
        """Recover execute_code payload when LLM omits the 'code' key or sends raw Python."""
        if not isinstance(args_dict, dict):
            args_dict = {}

        if isinstance(args_dict.get("code"), str) and args_dict["code"].strip():
            return args_dict

        for key in ("script", "source", "python", "py", "content", "text"):
            val = args_dict.get(key)
            if isinstance(val, str) and val.strip():
                return {"code": val}

        if len(args_dict) == 1:
            val = next(iter(args_dict.values()))
            if isinstance(val, str) and val.strip():
                return {"code": val}

        raw = (raw or "").strip()
        if raw and not raw.startswith("{"):
            code = raw
            if code.startswith("```"):
                code = code.strip("`")
                if "\n" in code:
                    first, rest = code.split("\n", 1)
                    if first.strip().lower() in ("py", "python", "python3"):
                        code = rest
                    else:
                        code = first + "\n" + rest if rest else first
                code = code.rstrip("`").strip()
                if code.endswith("```"):
                    code = code[:-3].strip()
            if code:
                return {"code": code}

        return args_dict

    def _normalize_tool_args(self, function_to_call, raw_args: Dict[str, Any], function_name: str = "") -> Dict[str, Any]:
        """
        将LLM生成的可能不规范的参数键统一映射为工具函数真实参数名。

        规则：
        - 基于目标函数签名的参数集合，仅对存在于签名的参数进行填充
        - 使用通用别名表进行匹配（如 file->filename, filepath->filename, text->content 等）
        - 支持无下划线/大小写不敏感匹配
        - 只保留工具所需的参数，移除所有不在工具定义中的参数（如 save_mode）
        """
        try:
            signature = inspect.signature(function_to_call)
            has_var_keyword = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()
            )
            # 不含 *args/**kwargs 的具名参数
            param_names = {
                name
                for name, p in signature.parameters.items()
                if p.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.KEYWORD_ONLY,
                )
            }

            # 尝试从工具定义中获取参数 schema
            tool_schema_params = set()
            if hasattr(self, 'tools') and self.tools:
                for tool in self.tools:
                    if isinstance(tool, dict) and tool.get('function', {}).get('name') == function_name:
                        params_schema = tool.get('function', {}).get('parameters', {})
                        if isinstance(params_schema, dict) and 'properties' in params_schema:
                            tool_schema_params = set(params_schema['properties'].keys())
                            break

            # **kwargs 包装器（如项目工具适配）签名里没有真实参数名，必须用 schema / 原参数
            if has_var_keyword and not param_names:
                valid_param_names = tool_schema_params or set(
                    (raw_args or {}).keys() if isinstance(raw_args, dict) else []
                )
            elif param_names:
                valid_param_names = param_names | tool_schema_params if tool_schema_params else param_names
            else:
                valid_param_names = tool_schema_params

            def normalize_key(k: str) -> str:
                return (k or '').replace('_', '').lower()

            # 仅函数名级映射：alias(lower)->canonical
            alias_reverse = {}
            fn_key = (function_name or '').lower()
            mapping_cfg = FUNCTION_ARG_MAPPING.get(fn_key, {})
            aliases_cfg = mapping_cfg.get('aliases', {})
            for canonical, aliases in aliases_cfg.items():
                alias_reverse[normalize_key(canonical)] = canonical
                for a in aliases:
                    alias_reverse[normalize_key(a)] = canonical

            normalized_args: Dict[str, Any] = dict(raw_args) if isinstance(raw_args, dict) else {}

            # 将别名键映射到签名中的canonical键；只保留有效参数
            produced: Dict[str, Any] = {}
            used_keys = set()

            for key, val in list(normalized_args.items()):
                key_norm = normalize_key(key)

                # 如果原键就在签名里，直接使用
                if key in valid_param_names:
                    produced[key] = val
                    used_keys.add(key)
                    continue

                # 尝试用别名反查canonical
                if key_norm in alias_reverse:
                    canonical = alias_reverse[key_norm]
                    if canonical in valid_param_names and canonical not in produced:
                        produced[canonical] = val
                        used_keys.add(key)
                        logger.info(f"Tool args normalized: {key} -> {canonical}")
                        continue

                # 尝试模糊：将签名参数做无下划线匹配
                for p in valid_param_names:
                    if normalize_key(p) == key_norm and p not in produced:
                        produced[p] = val
                        used_keys.add(key)
                        logger.info(f"Tool args normalized (fuzzy): {key} -> {p}")
                        break

            # 不再保留未映射的键，只保留工具所需的参数
            # 这样可以避免 LLM 生成的额外字段（如 save_mode）被传递到工具函数

            # 必填项校验（若配置了 required）
            required = mapping_cfg.get('required', [])
            missing = [r for r in required if r in valid_param_names and r not in produced]
            if missing:
                logger.warning(f"Missing required args for {function_name}: {missing}")

            # 记录被移除的参数（用于调试）
            removed_keys = set(normalized_args.keys()) - used_keys
            if removed_keys:
                logger.info(f"Removed invalid args for {function_name}: {removed_keys}")

            return produced
        except Exception as e:
            logger.warning(f"args normalization failed: {e}")
            return raw_args

    @staticmethod
    def _clip_tool_result_text(function_name: str, result: Any) -> str:
        """限制工具返回写入对话的长度，防止 PDF 全文拖垮下一轮 LLM。"""
        text = str(result)
        default_limit = int(os.environ.get("MAX_TOOL_CONTENT_LENGTH", "50000") or 50000)
        doc_limit = int(os.environ.get("MAX_DOC_TOOL_CONTENT_LENGTH", "20000") or 20000)
        # 知识整理模式：进一步压短，避免 Actor 上下文膨胀超时
        if (os.environ.get("COSIGHT_KNOWLEDGE_ORGANIZE") or "").strip().lower() in (
            "1", "true", "yes", "on", "enabled",
        ):
            doc_limit = min(doc_limit, int(os.environ.get("MAX_KO_DOC_TOOL_CONTENT_LENGTH", "8000") or 8000))
        heavy = {
            "extract_document_content",
            "file_read",
            "fetch_website_content",
            "fetch_website_content_with_images",
            "organize_knowledge",
            "fetch_webpage",
            "deepseek_fetch",
        }
        searchish = {
            "web_search",
            "tavily_search",
            "deepseek_search",
            "search_google",
            "search_duckduckgo",
            "search_wiki",
            "deep_search",
        }
        # organize 成功时保留完整 message/下载路径即可，正文摘要已在 text 字段
        if function_name == "organize_knowledge":
            doc_limit = min(doc_limit, 6000)
        if function_name in searchish:
            # 搜索列表已在工具侧压缩；再保险截断，避免异常大包
            search_limit = int(os.environ.get("MAX_SEARCH_TOOL_CONTENT_LENGTH", "8000") or 8000)
            limit = min(default_limit, max(2000, search_limit))
        elif function_name in heavy:
            limit = min(default_limit, doc_limit)
        else:
            limit = default_limit
        if len(text) <= limit:
            return text
        logger.info(
            "Clip tool result %s: %s -> %s chars",
            function_name,
            len(text),
            limit,
        )
        return (
            text[:limit]
            + f"\n\n[内容已截断：原始长度 {len(text)} 字符，已截断至 {limit} 字符。"
            "请基于以上摘要继续；勿再次全文抽取同一文档。]"
        )

    def find_mcp_tool(self, tool_name):
        for tool in self.mcp_tools:
            for func in tool['mcp_tools']:
                if func.name == tool_name:
                    return tool, func.name
        return None

    def _push_tool_event(self, event_type: str, tool_name: str, tool_args: str = "", 
                        tool_result: str = "", step_index: int = None, duration: float = None, 
                        error: str = None):
        """
        推送工具执行事件到队列
        
        Args:
            event_type: 事件类型 ('tool_start', 'tool_complete', 'tool_error')
            tool_name: 工具名称
            tool_args: 工具参数
            tool_result: 工具结果
            step_index: 步骤索引
            duration: 执行耗时（秒）
            error: 错误信息
        """
        try:
            # 放宽早退条件：只要有 plan_id 即可上报；若无 plan_id 则不发布
            if not getattr(self, 'plan_id', None):
                return
            
            # 过滤MCP工具事件：不发送step_index=-1的MCP工具事件到前端
            if step_index == -1:
                logger.debug(f"跳过MCP工具事件发送到前端: {event_type} for {tool_name}")
                return
            
            # 增加序列号确保事件顺序
            self._tool_event_sequence += 1
            
            # 构建事件数据
            event_data = {
                "event_type": event_type,
                "tool_name": tool_name,
                "tool_name_zh": self._get_tool_name_zh(tool_name),
                "tool_args": tool_args,
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                "step_index": step_index,
                "sequence": self._tool_event_sequence  # 添加序列号
            }
            
            if duration is not None:
                event_data["duration"] = round(duration, 2)
            
            if error:
                event_data["error"] = error
            elif tool_result:
                # 处理工具结果
                task_title = self.plan.title if self.plan else ""
                processed_result = ToolResultProcessor.process_tool_result(tool_name, tool_args, tool_result, task_title)
                event_data["processed_result"] = processed_result
                event_data["raw_result_length"] = len(tool_result)
                # 分析类工具：带上原始 JSON（含 report / docx_filename），供收尾挂下载
                if tool_name == "analyze_project_or_resume":
                    event_data["tool_result"] = tool_result
                
                # 注入验证信息，包含URL
                self._inject_verification_info(event_data, tool_name, processed_result)
            
            # 携带路由键（plan_id）发布事件
            plan_report_event_manager.publish("tool_event", self.plan_id, event_data)
            logger.info(f"Pushed tool event: {event_type} for {tool_name}")
            
        except Exception as e:
            logger.error(f"Failed to push tool event: {e}")

    def _inject_verification_info(self, event_data: dict, tool_name: str, processed_result: dict):
        """注入验证信息到事件数据中"""
        try:
            # 获取验证步骤
            steps = self._get_verification_steps(tool_name)
            
            # 从processed_result中提取URL和文件路径
            urls = []
            file_path = None
            
            if isinstance(processed_result, dict):
                # 从urls字段获取
                if "urls" in processed_result and isinstance(processed_result["urls"], list):
                    urls.extend(processed_result["urls"])
                # 从first_url字段获取
                if "first_url" in processed_result and processed_result["first_url"]:
                    urls.append(processed_result["first_url"])
                
                # 从file_path字段获取文件路径
                if "file_path" in processed_result and processed_result["file_path"]:
                    file_path = processed_result["file_path"]
            
            # 确保extra字段存在
            if "extra" not in event_data:
                event_data["extra"] = {}
            
            # 构建验证信息
            verification_info = {
                "steps": steps,
                "urls": urls
            }
            
            # 如果有文件路径，添加到验证信息中
            if file_path:
                verification_info["file_path"] = file_path
            
            # 注入验证信息
            event_data["extra"]["verification"] = verification_info
            
        except Exception as e:
            logger.error(f"Failed to inject verification info: {e}")

    def _get_tool_name_zh(self, tool_name: str) -> str:
        """获取工具名称的中文翻译"""
        tool_name_mapping = {
            # 搜索类工具
            "search_baidu": "百度搜索",
            "search_google": "谷歌搜索", 
            "tavily_search": "Tavily搜索",
            "deepseek_search": "DeepSeek搜索",
            "fetch_webpage": "抓取网页",
            "search_wiki": "维基百科搜索",
            "image_search": "图片搜索",
            "audio_recognition": "音频识别",
            
            # 文件操作类工具
            "file_saver": "保存文件",
            "markdown_to_word": "Markdown转Word",
            "file_read": "读取文件",
            "file_write": "写入文件",
            "file_append": "追加文件",
            "file_delete": "删除文件",
            "file_list": "列出文件",
            "file_copy": "复制文件",
            "file_move": "移动文件",
            "file_str_replace": "文件内容替换",
            "file_find_in_content": "文件内容查找",
            
            # 代码执行类工具
            "execute_code": "代码执行器",
            "python_executor": "Python执行器",
            "shell_executor": "Shell执行器",
            
            # 网页操作类工具
            "web_scraper": "网页抓取",
            "web_navigator": "网页导航",
            "web_click": "网页点击",
            "web_input": "网页输入",
            "web_screenshot": "网页截图",
            "browser_use": "浏览器操作",
            "fetch_website_content": "抓取网页内容",
            
            # 图像分析类工具
            "image_analyzer": "图像分析",
            "image_ocr": "图像识别",
            "image_caption": "图像描述",
            
            # 视频分析类工具
            "video_analyzer": "视频分析",
            "video_extract": "视频提取",
            
            # 文档处理类工具
            "create_html_report": "创建HTML报告",
            "document_processor": "文档处理",
            "pdf_reader": "PDF阅读器",
            "word_processor": "Word处理",
            "excel_processor": "Excel处理",
            "extract_document_content": "抽取文档内容",
            
            # 数据库类工具
            "database_query": "数据库查询",
            "sql_executor": "SQL执行器",
            
            # 网络类工具
            "http_request": "HTTP请求",
            "api_call": "API调用",
            "webhook": "Webhook",
            
            # 计划管理类工具
            "create_plan": "创建计划",
            "update_plan": "更新计划",
            "mark_step": "标记步骤",
            "terminate": "终止任务",
            
            # 其他工具
            "calculator": "计算器",
            "translator": "翻译器",
            "summarizer": "摘要器",
            "text_analyzer": "文本分析",
            "data_processor": "数据处理",
            "chart_generator": "图表生成",
            "report_generator": "报告生成"
        }
        
        return tool_name_mapping.get(tool_name, tool_name)

    def reset_step_file_saver_count(self, step_index: int):
        """重置指定步骤的file_saver调用计数"""
        if step_index in self._file_saver_call_count:
            del self._file_saver_call_count[step_index]
            logger.info(f"Reset file_saver call count for step {step_index}")

    def _get_verification_steps(self, tool_name: str) -> list[str]:
        """基于工具名称获取验证步骤"""
        name = (tool_name or "").lower()
        
        # 搜索类：支持交叉验证
        if name in ("search_baidu", "search_google", "tavily_search", "search_wiki", "image_search"):
            return ["source_trace", "rule_assist", "self_consistency"]
        
        # 保存类
        if name in ("file_saver",):
            return ["source_trace"]
        
        # 文件处理类
        if name in ("file_read", "file_find_in_content", "file_str_replace"):
            return ["rule_assist"]
        
        # 代码执行/数据处理
        if name in ("execute_code",):
            return ["rule_assist", "self_consistency"]
        
        # 浏览抓取
        if name in ("browser_use", "fetch_website_content"):
            return ["source_trace", "rule_assist"]
        
        # 文档抽取
        if name in ("extract_document_content",):
            return ["rule_assist"]
        
        # 多模态/音频
        if name in ("ask_question_about_image", "ask_question_about_video", "audio_recognition"):
            return ["rule_assist", "self_consistency"]
        
        # 报告生成
        if name in ("create_html_report",):
            return ["rule_assist", "self_consistency"]
        
        # 未在清单中的工具：不返回任何步骤
        return []

    def execute(self, messages: List[Dict[str, Any]], step_index=None, max_iteration=10):  #调试修改的10
        # 急速模式：减少迭代次数
        turbo_mode = get_turbo_mode()
        news_brief = _env_flag("COSIGHT_NEWS_BRIEF")
        if news_brief:
            max_iteration = min(max_iteration, 3)
            logger.info(f"News brief mode: max_iteration reduced to {max_iteration}")
        elif turbo_mode:
            max_iteration = min(max_iteration, 5)  # 急速模式下最多5次迭代
            logger.info(f"Turbo mode enabled: max_iteration reduced to {max_iteration}")

        consecutive_all_skips = 0
        for i in range(max_iteration):
            # 为了避免日志过大，这里不再打印完整 messages，只记录关键元信息
            logger.info(f"act agent call with tools start: iter={i}, step_index={step_index}, "
                        f"msg_count={len(messages)}, tools_count={len(self.tools)}")
            response = self.llm.create_with_tools(messages, self.tools)

            # Process initial response
            result, all_skipped = self._process_response(response, messages, step_index)
            # result 也可能较大，这里不再完整打印，只给出是否结束的信息
            logger.info(
                f"iter {i} for {self.agent_instance.instance_name} call tools done, "
                f"has_result={bool(result)}, all_skipped={all_skipped}"
            )
            if result:
                return result

            if all_skipped:
                consecutive_all_skips += 1
                if consecutive_all_skips == 1:
                    messages.append({
                        "role": "user",
                        "content": (
                            "本轮工具均已跳过或不可用。请立即调用 mark_step："
                            "step_status=completed，把对话中已有材料整理为完整 step_notes；"
                            "不要再调用已被跳过的同类工具。"
                        ),
                    })
                elif consecutive_all_skips >= 2:
                    auto = self._auto_mark_step_from_history(messages, step_index)
                    if auto:
                        return auto
                    break
            else:
                consecutive_all_skips = 0

        if max_iteration > 1:
            return self._handle_max_iteration(messages, step_index)
        return messages[-1].get("content")

    def _auto_mark_step_from_history(self, messages: List[Dict[str, Any]], step_index) -> Optional[str]:
        """工具连续被跳过时，用历史里最长的工具结果直接 mark_step，避免空转烧 LLM。"""
        if step_index is None or "mark_step" not in self.functions:
            return ""
        best = ""
        for msg in messages:
            if msg.get("role") != "tool":
                continue
            name = msg.get("name") or ""
            content = (msg.get("content") or "").strip()
            if not content or name in ("mark_step", "terminate"):
                continue
            # 跳过提示本身
            if content.startswith("用户未要求") or "已跳过" in content[:80]:
                continue
            if len(content) > len(best):
                best = content
        if len(best) < 200:
            logger.warning("Auto mark_step aborted: no substantial tool output in history")
            return ""
        try:
            notes = best[:120000]
            result = self.functions["mark_step"](
                step_index=step_index,
                step_status="completed",
                step_notes=notes,
            )
            logger.info(
                "Auto mark_step after repeated skips: step=%s notes=%s chars",
                step_index,
                len(notes),
            )
            return str(result)
        except Exception as e:
            logger.error("Auto mark_step failed: %s", e, exc_info=True)
            return ""

    def _process_response(self, response, messages, step_index):
        # 构建 assistant 消息，支持 thinking mode 的 reasoning_content 字段
        assistant_msg = {
            "role": "assistant",
            "content": response.content
        }
        
        # 如果响应包含 reasoning_content（thinking mode），需要添加到消息中
        if hasattr(response, 'reasoning_content') and response.reasoning_content:
            assistant_msg["reasoning_content"] = response.reasoning_content
        
        if not response.tool_calls:
            messages.append(assistant_msg)
            return response.content, False

        # 如果有 tool_calls，添加到消息中
        assistant_msg["tool_calls"] = response.tool_calls
        messages.append(assistant_msg)

        results = self._execute_tool_calls(response.tool_calls, step_index, messages=messages)
        messages.extend(results)

        # Check for termination conditions
        for result in results:
            name = result.get("name") or ""
            content = result.get("content") or ""
            if name == "terminate":
                return content, False
            if name == "mark_step":
                # 过早 blocked/completed 被 ActToolkit 拒绝时，不得结束本步
                # （线上：拒收后 Actor 直接 return → 运行时误标步骤完成 → 无框选 zip）
                try:
                    from vendor.cosight.cosight_app.cosight.tool.act_toolkit import (
                        is_mark_step_rejected,
                    )
                    rejected = is_mark_step_rejected(content)
                except Exception:
                    rejected = (content or "").lstrip().startswith("已拒绝 mark_step")
                if rejected:
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "上一次 mark_step 已被系统拒绝，本步尚未完成。"
                                "请立刻继续调用 execute_code："
                                "用 Pillow/OpenCV 按样图红框标注目标姓名/班级行，"
                                "写出全部 *_框选.* 图片，打成 zip 放到 downloads，"
                                "打印绝对路径后再 mark_step(completed)。"
                                "禁止再次用「已解压/清单/样式已解析」冒充完成。"
                            ),
                        }
                    )
                    logger.info(
                        "mark_step rejected — continue actor loop (step=%s)",
                        step_index,
                    )
                    return None, False
                return content, False

        # organize_knowledge 已完整交付：直接 mark_step，避免再抽 PDF / 再烧一轮 LLM
        for result in results:
            if result.get("name") != "organize_knowledge":
                continue
            payload = result.get("content") or ""
            if not self._looks_like_organize_ok(payload):
                continue
            auto = self._auto_mark_after_organize(payload, step_index)
            if auto:
                messages.append({
                    "role": "tool",
                    "name": "mark_step",
                    "tool_call_id": "auto_mark_organize",
                    "content": auto,
                })
                return auto, False

        # 本轮全部被策略跳过、无一实际执行
        all_skipped = bool(results) and all(
            ("已跳过" in (r.get("content") or "")) or ("已选择" in (r.get("content") or "") and "跳过" in (r.get("content") or ""))
            for r in results
        )
        return None, all_skipped

    @staticmethod
    def _looks_like_organize_ok(content: str) -> bool:
        c = content or ""
        compact = c.replace(" ", "").lower()
        if '"ok":true' in compact or "'ok':true" in compact:
            return True
        if "next_action" in c and "mark_step" in c and ("已根据上传学习材料整理" in c or '"ok"' in c):
            return True
        if "workspace/downloads/" in c and ("Word" in c or "HTML" in c or ".html" in c or ".docx" in c):
            if "Execution error" in c or "失败" in c[:80]:
                return False
            return True
        return False

    def _auto_mark_after_organize(self, payload: str, step_index) -> str:
        if step_index is None or "mark_step" not in (self.functions or {}):
            return ""
        notes = (payload or "").strip()
        # 对话正文：讲义摘要 + 下载链接；不写「文件处理过程」（过程只在执行中 UI 显示）
        try:
            import json as _json
            import re as _re

            data = _json.loads(notes) if notes.lstrip().startswith("{") else None
            if isinstance(data, dict) and data.get("ok"):
                parts = []
                title = (data.get("title") or "").strip()
                if title:
                    parts.append(f"# {title}")
                preview = (data.get("text") or "").strip()
                if preview:
                    parts.append(preview)
                dl = data.get("downloads") or []
                dl_lines = []
                for item in dl:
                    if not isinstance(item, dict):
                        continue
                    name = item.get("filename") or ""
                    if name.endswith((".docx", ".html")):
                        dl_lines.append(f"- `workspace/downloads/{name}`")
                    elif name:
                        dl_lines.append(f"- `workspace/downloads/{name}`")
                if not dl_lines:
                    msg = (data.get("message") or "")
                    for m in _re.findall(r"`workspace/downloads/[^`]+`", msg):
                        if m.endswith((".docx`", ".html`")) or ".docx" in m or ".html" in m:
                            dl_lines.append(f"- {m}")
                if dl_lines:
                    parts.append("## 最终文档\n\n" + "\n".join(dict.fromkeys(dl_lines)))
                notes = "\n\n".join(p for p in parts if p).strip() or notes
            else:
                notes = _re.sub(r"\s*【下一步】[\s\S]*$", "", notes).strip() or notes
                notes = _re.sub(
                    r"##\s*文件处理过程[\s\S]*?(?=\n## |\n# |\Z)",
                    "",
                    notes,
                ).strip() or notes
        except Exception:
            try:
                import re as _re

                notes = _re.sub(r"\s*【下一步】[\s\S]*$", "", notes).strip() or notes
                notes = _re.sub(
                    r"##\s*文件处理过程[\s\S]*?(?=\n## |\n# |\Z)",
                    "",
                    notes,
                ).strip() or notes
            except Exception:
                pass
        if len(notes) > 12000:
            notes = notes[:12000] + "\n…(截断)"
        try:
            out = self.functions["mark_step"](
                step_index=step_index,
                step_status="completed",
                step_notes=notes,
            )
            logger.info("Auto mark_step after organize_knowledge ok: step=%s", step_index)
            return str(out)
        except Exception as e:
            logger.warning("Auto mark after organize failed: %s", e)
            return ""

    def _execute_tool_calls(self, tool_calls, step_index, messages=None):
        results = []
        names = [getattr(getattr(tc, "function", None), "name", "") or "" for tc in tool_calls]
        search_names = [n for n in names if n in _SEARCH_TOOL_NAMES]
        keep_search = _primary_search_tool(search_names) if len(search_names) > 1 else (
            search_names[0] if search_names else ""
        )
        want_files = _env_flag("COSIGHT_WANT_FILES")
        deep_on = _env_flag("COSIGHT_DEEP_SEARCH") or _env_flag("COSIGHT_ENABLE_DEEP_SEARCH")
        news_brief = _env_flag("COSIGHT_NEWS_BRIEF")
        ko_mode = _env_flag("COSIGHT_KNOWLEDGE_ORGANIZE")
        organize_done = False
        extract_done = False
        news_ok = False
        md_saved = False
        word_exported = False
        exec_count = 0
        file_read_count = 0
        for m in (messages or []):
            if m.get("role") != "tool":
                continue
            name = m.get("name") or ""
            content = m.get("content") or ""
            if name == "organize_knowledge" and self._looks_like_organize_ok(content):
                organize_done = True
            if name == "extract_document_content" and len(content) > 80 and "已跳过" not in content:
                extract_done = True
            if name == "file_saver" and (
                ".md" in content.lower()
                or "保存成功" in content
                or "saved" in content.lower()
                or "success" in content.lower()
            ) and "已跳过" not in content and "失败" not in content[:40]:
                md_saved = True
            if name == "markdown_to_word" and (
                ".docx" in content.lower()
                or "成功" in content
                or "ok" in content.lower()
            ) and "已跳过" not in content and "失败" not in content[:40]:
                word_exported = True
            if name == "execute_code":
                exec_count += 1
            if name in ("file_read", "file_find_in_content"):
                file_read_count += 1
            if name == "get_today_news" and (
                '"ok": true' in content.lower()
                or '"ok":true' in content.lower()
                or ("digest" in content and "ai_news_daily" in content)
                or ("原文：" in content and "http" in content)
            ):
                # 成功拿到简报素材后禁止同一步重复拉取
                if "拉取失败" not in content and "ok\": false" not in content.lower() and '"ok":false' not in content.lower():
                    news_ok = True
                # 宽松：含多条独立 http 链接也视为可用
                if content.count("http") >= 4 and "失败" not in content[:80]:
                    news_ok = True
        if len(search_names) > 1:
            logger.info(
                "Coalesce search tools in one step: keep=%s skip=%s",
                keep_search,
                [n for n in search_names if n != keep_search],
            )

        runnable = []
        for tool_call in tool_calls:
            function_name = tool_call.function.name
            function_args = tool_call.function.arguments
            skip_reason = ""
            if function_name in _EXPORT_TOOL_NAMES and not want_files:
                skip_reason = "用户未要求导出文件，已跳过落盘。请把最终正文写入 mark_step。"
            elif news_brief and function_name == "get_today_news" and news_ok:
                skip_reason = (
                    "本步已成功调用 get_today_news，请直接整理 digest 写入 mark_step(completed)，勿重复拉取。"
                )
            elif function_name == "deep_search" and not deep_on:
                skip_reason = "深度搜索未开启，已跳过 deep_search。"
            elif news_brief and function_name in (
                "deep_search",
                "deepseek_search",
                "tavily_search",
                "search_baidu",
                "search_google",
                "search_duckgo",
                "search_wiki",
                "fetch_webpage",
            ):
                skip_reason = (
                    "新闻简报请只用 get_today_news 取带独立原文链接的条目，已跳过广搜。"
                )
            elif word_exported and function_name in (
                "markdown_to_word",
                "create_html_report",
                "file_saver",
            ):
                skip_reason = (
                    "本步已完成 Word/HTML 导出，请 mark_step(completed) 写明下载路径，勿重复落盘。"
                )
            elif md_saved and function_name == "file_saver":
                skip_reason = (
                    "本步已保存过报告文件；若需 Word 请调用一次 markdown_to_word，"
                    "勿反复 file_saver。"
                )
            elif function_name == "execute_code":
                # 仅拦住「用代码手搓报告/Word」；图像画框、解压、数据计算等必须放行。
                # 旧逻辑 exec_count>=2 会把画框任务第二步起全部跳过 → 步骤 blocked。
                args_l = (function_args or "").lower()
                doc_handwrite = any(
                    x in args_l
                    for x in (
                        ".md",
                        ".docx",
                        "pandoc",
                        "python-docx",
                        "document(",
                        "markdown_to_word",
                        "from docx",
                        "import docx",
                    )
                )
                if md_saved or word_exported or doc_handwrite:
                    skip_reason = (
                        "调研/报告成稿请用 file_saver 写一次 Markdown，再用 markdown_to_word 导出；"
                        "禁止 execute_code 手写 Word/反复读写。材料已够请 mark_step。"
                    )
                elif exec_count >= 12:
                    skip_reason = (
                        "本步 execute_code 调用过多，请基于已有输出 mark_step，"
                        "或改用专用工具（file_saver / markdown_to_word / 转换类工具）。"
                    )
            elif function_name in ("file_read", "file_find_in_content") and file_read_count >= 3:
                skip_reason = (
                    "本步已多次查看文件；请基于已有内容整理并 mark_step / 导出，勿反复 file_read。"
                )
            elif (
                organize_done
                and function_name in (
                    "extract_document_content",
                    "organize_knowledge",
                    "file_read",
                    "create_html_report",
                    "markdown_to_word",
                    "file_saver",
                    "execute_code",
                )
            ):
                skip_reason = (
                    "organize_knowledge 已完成讲义交付，已跳过重复抽取/导出/手搓 HTML。"
                    "请 mark_step(completed) 写入下载路径即可。"
                )
            elif ko_mode and function_name == "extract_document_content":
                skip_reason = (
                    "知识整理请直接调用 organize_knowledge（它会自行读上传文件），"
                    "已跳过 extract_document_content，避免把 PDF 全文塞进 Actor 导致超时。"
                )
            elif ko_mode and function_name == "execute_code":
                skip_reason = (
                    "知识整理禁止用 execute_code 手写/拼接 HTML。"
                    "请调用 organize_knowledge(output_format=html|both) 一键交付；"
                    "若已有结果则 mark_step。"
                )
            elif extract_done and function_name == "extract_document_content":
                skip_reason = (
                    "本步已抽取过文档，已跳过重复 extract_document_content。"
                    "请基于已有内容继续整理或 mark_step。"
                )
            elif (
                function_name in _SEARCH_TOOL_NAMES
                and keep_search
                and function_name != keep_search
                and len(search_names) > 1
            ):
                skip_reason = f"同一步已选择 {keep_search}，已跳过额外检索 {function_name}。"
            if skip_reason:
                logger.info("Skip tool %s: %s", function_name, skip_reason)
                results.append({
                    "role": "tool",
                    "name": function_name,
                    "tool_call_id": tool_call.id,
                    "content": skip_reason,
                })
                continue
            runnable.append((tool_call, function_name, function_args))

        if not runnable:
            return results

        # 并行工具线程需拷贝 ContextVar（用量 turn / user_id），否则本轮消耗统计丢失
        import contextvars

        with ThreadPoolExecutor() as executor:
            futures = []
            for tool_call, function_name, function_args in runnable:
                ctx = contextvars.copy_context()
                if function_name in self.functions:
                    futures.append(executor.submit(
                        ctx.run,
                        self._execute_tool_call,
                        function_name=function_name,
                        function_args=function_args,
                        tool_call_id=tool_call.id,
                        step_index=step_index
                    ))
                else:
                    futures.append(executor.submit(
                        ctx.run,
                        self._execute_mcp_tool_call,
                        function_name=function_name,
                        function_args=function_args,
                        tool_call_id=tool_call.id
                    ))

            for future in futures:
                try:
                    results.append(future.result())
                except Exception as e:
                    logger.error(f"Unhandled exception: {e}", exc_info=True)
                    results.append({
                        "role": "tool",
                        "name": "unknown",
                        "tool_call_id": "",
                        "content": f"Execution error: {str(e)}"
                    })
        return results

    def _handle_max_iteration(self, messages, step_index):
        messages.append({"role": "user", "content": "Summarize the above conversation, use mark_step to mark the step"})
        mark_step_tools = [tool for tool in self.tools if tool['function']['name'] == 'mark_step']
        response = self.llm.create_with_tools(messages, mark_step_tools)

        result, _ = self._process_response(response, messages, step_index)
        if result:
            return result

        return messages[-1].get("content")

    @time_record
    def _execute_tool_call(self, function_name="", function_args="", tool_call_id="", step_index=None):
        start_time = time.time()
        
        # 推送工具开始执行事件
        self._push_tool_event("tool_start", function_name, function_args, step_index=step_index)
        
        try:
            # Robust JSON arg parsing: tolerate code fences/None/empty/single quotes/trailing commas
            cleaned_args = function_args if function_args is not None else "{}"
            if isinstance(cleaned_args, bytes):
                cleaned_args = cleaned_args.decode('utf-8', errors='ignore')
            cleaned_args = str(cleaned_args).strip()
            # strip markdown fences
            if cleaned_args.startswith("```"):
                tmp = cleaned_args.strip('`')
                if "\n" in tmp:
                    tmp = tmp.split("\n", 1)[1]
                cleaned_args = tmp.strip()
                if cleaned_args.endswith("```"):
                    cleaned_args = cleaned_args[:-3]
            if cleaned_args == "" or cleaned_args.lower() in ("null", "none"):
                cleaned_args = "{}"
            try:
                args_dict = json.loads(cleaned_args)
            except Exception:
                repaired = cleaned_args.replace("'", '"').rstrip(',').strip()
                if repaired and not (repaired.startswith('{') or repaired.startswith('[')):
                    repaired = '{' + repaired + '}'
                try:
                    args_dict = json.loads(repaired)
                except Exception:
                    args_dict = {}

            if step_index is not None and 'step_index' not in args_dict and function_name in ['mark_step']:
                args_dict['step_index'] = step_index

            if function_name == 'execute_code':
                args_dict = self._coalesce_execute_code_args(args_dict, cleaned_args)

            # 检查file_saver调用频率限制
            if function_name == 'file_saver' and step_index is not None:
                if step_index not in self._file_saver_call_count:
                    self._file_saver_call_count[step_index] = 0
                self._file_saver_call_count[step_index] += 1
                
                # 如果当前步骤已经调用过file_saver，给出警告并建议合并
                if self._file_saver_call_count[step_index] > 1:
                    logger.warning(f"file_saver called {self._file_saver_call_count[step_index]} times in step {step_index}. "
                                 f"Consider consolidating file saves to improve performance.")

            function_to_call = self.functions[function_name]

            # 检查是否是异步函数
            if inspect.iscoroutinefunction(function_to_call):
                # 创建新的事件循环来运行异步函数
                loop = asyncio.new_event_loop()
                try:
                    asyncio.set_event_loop(loop)
                    # 归一化参数键（含函数名定制映射）
                    norm_args = self._normalize_tool_args(function_to_call, args_dict, function_name)
                    result = loop.run_until_complete(function_to_call(**norm_args))
                finally:
                    loop.close()
            else:
                # 同步函数直接调用
                norm_args = self._normalize_tool_args(function_to_call, args_dict, function_name)
                result = function_to_call(**norm_args)

            # 计算执行时间
            duration = time.time() - start_time

            # 截断超长工具结果，避免下一轮 LLM（尤其带 30+ tools）读超时
            result_text = self._clip_tool_result_text(function_name, result)
            
            # 推送工具执行完成事件
            self._push_tool_event("tool_complete", function_name, function_args, 
                                result_text, step_index, duration)

            # 记录工具调用信息到Plan对象（如果有plan引用且step_index有效）
            if self.plan and step_index is not None and hasattr(self.plan, 'add_tool_call'):
                try:
                    self.plan.add_tool_call(step_index, function_name, function_args, result_text)
                except Exception as e:
                    logger.warning(f"Failed to record tool call to plan: {e}")

            return {
                "role": "tool",
                "name": function_name,
                "content": result_text,
                "tool_call_id": tool_call_id
            }
        except Exception as e:
            duration = time.time() - start_time
            error_msg = str(e)
            
            # 推送工具执行错误事件
            self._push_tool_event("tool_error", function_name, function_args, 
                                "", step_index, duration, error_msg)
            
            logger.error(f"Unhandled exception: {e}", exc_info=True)
            # 参数类错误（漏传必填 / 键名错误）光看 Python 签名报错，模型往往无法自我纠正，
            # 会反复空参重试。这里补一句可执行的修正指引 + 该工具的真实参数名，
            # 让模型下一轮能直接补齐参数（实测此类空参调用约占该工具 7%）。
            hint = ""
            if isinstance(e, TypeError) and ("required positional argument" in error_msg
                                             or "unexpected keyword argument" in error_msg):
                try:
                    _sig = inspect.signature(function_to_call)
                    _params = [
                        n for n, p in _sig.parameters.items()
                        if p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                      inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                      inspect.Parameter.KEYWORD_ONLY)
                    ]
                    _required = [
                        n for n, p in _sig.parameters.items()
                        if p.default is inspect.Parameter.empty
                        and p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                       inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                       inspect.Parameter.KEYWORD_ONLY)
                    ]
                    hint = (
                        f" 请检查参数：{function_name} 接受参数 {_params or '（未知）'}，"
                        f"其中必填 {_required or '（无）'}。"
                        "请重新调用并补齐必填参数（不要用空参数调用）。"
                    )
                except (TypeError, ValueError):
                    hint = " 请检查参数后重新调用，不要用空参数调用。"
            return {
                "role": "tool",
                "name": function_name,
                "tool_call_id": tool_call_id,
                "content": f"Execution error: {str(e)}{hint}"
            }

    def _filter_mcp_tool_args(self, function_name: str, args_dict: Dict[str, Any]) -> Dict[str, Any]:
        """
        过滤 MCP 工具参数，只保留工具定义中需要的参数
        
        Args:
            function_name: 工具名称
            args_dict: LLM 生成的原始参数
            
        Returns:
            过滤后的参数字典，只包含工具定义中定义的参数
        """
        try:
            # 从工具定义中查找对应的 MCP 工具
            if hasattr(self, 'tools') and self.tools:
                for tool in self.tools:
                    if isinstance(tool, dict) and tool.get('function', {}).get('name') == function_name:
                        params_schema = tool.get('function', {}).get('parameters', {})
                        if isinstance(params_schema, dict) and 'properties' in params_schema:
                            valid_params = set(params_schema['properties'].keys())
                            # 只保留在工具定义中的参数
                            filtered = {k: v for k, v in args_dict.items() if k in valid_params}
                            
                            # 记录被移除的参数
                            removed = set(args_dict.keys()) - set(filtered.keys())
                            if removed:
                                logger.info(f"Removed invalid MCP tool args for {function_name}: {removed}")
                            
                            return filtered
            
            # 如果找不到工具定义，尝试从 mcp_tools 中查找
            if hasattr(self, 'mcp_tools') and self.mcp_tools:
                for mcp_config in self.mcp_tools:
                    for mcp_tool in mcp_config.get('mcp_tools', []):
                        if getattr(mcp_tool, 'name', '') == function_name:
                            input_schema = getattr(mcp_tool, 'inputSchema', {})
                            if isinstance(input_schema, dict) and 'properties' in input_schema:
                                valid_params = set(input_schema['properties'].keys())
                                filtered = {k: v for k, v in args_dict.items() if k in valid_params}
                                
                                removed = set(args_dict.keys()) - set(filtered.keys())
                                if removed:
                                    logger.info(f"Removed invalid MCP tool args for {function_name}: {removed}")
                                
                                return filtered
            
            # 如果找不到工具定义，返回原始参数（向后兼容）
            return args_dict
        except Exception as e:
            logger.warning(f"Failed to filter MCP tool args for {function_name}: {e}")
            return args_dict

    @time_record
    def _execute_mcp_tool_call(self, function_name="", function_args="", tool_call_id=""):
        start_time = time.time()
        
        # 推送MCP工具开始执行事件
        self._push_tool_event("tool_start", function_name, function_args, step_index=-1)
        logger.info(f"execute_mcp_tool_call: function_name={function_name}, function_args={function_args}, tool_call_id={tool_call_id}")
        loop = None
        try:
            mcp_tool, tool_name = self.find_mcp_tool(function_name)
            if mcp_tool and tool_name:
                cleaned_args = function_args.replace('\\\'', '\'')
                args_dict = json.loads(cleaned_args or "{}")
                
                # 过滤参数，只保留工具所需的参数
                args_dict = self._filter_mcp_tool_args(function_name, args_dict)
                # Windows系统需要特殊处理
                if sys.platform == "win32":
                    from asyncio import ProactorEventLoop
                    loop = ProactorEventLoop()
                else:
                    loop = asyncio.new_event_loop()

                asyncio.set_event_loop(loop)

                # 执行异步调用
                result = loop.run_until_complete(
                    MCPEngine.invoke_mcp_tool(
                        mcp_tool['mcp_name'],
                        mcp_tool['mcp_config'],
                        tool_name,
                        args_dict
                    )
                )
                
                # 计算执行时间
                duration = time.time() - start_time
                
                # 推送MCP工具执行完成事件
                self._push_tool_event("tool_complete", function_name, function_args, 
                                    str(result), -1, duration)
                
                # 记录MCP工具调用信息到Plan对象（如果有plan引用）
                if self.plan and hasattr(self.plan, 'add_tool_call'):
                    try:
                        # MCP工具调用没有step_index，使用-1表示全局工具调用
                        self.plan.add_tool_call(-1, function_name, function_args, str(result))
                    except Exception as e:
                        logger.warning(f"Failed to record MCP tool call to plan: {e}")
                
                return {
                    "role": "tool",
                    "name": function_name,
                    "content": str(result),
                    "tool_call_id": tool_call_id
                }
            else:
                duration = time.time() - start_time
                error_msg = f"Function {function_name} not found in available functions"
                
                # 推送MCP工具执行错误事件
                self._push_tool_event("tool_error", function_name, function_args, 
                                    "", -1, duration, error_msg)
                
                return {
                    "role": "tool",
                    "name": function_name,
                    "tool_call_id": tool_call_id,
                    "content": error_msg
                }
        except Exception as e:
            duration = time.time() - start_time
            error_msg = str(e)
            
            # 推送MCP工具执行错误事件
            self._push_tool_event("tool_error", function_name, function_args, 
                                "", -1, duration, error_msg)
            
            logger.error(f"Unhandled exception: {e}", exc_info=True)
            return {
                "role": "tool",
                "name": function_name,
                "tool_call_id": tool_call_id,
                "content": f"Execution error: {str(e)}"
            }
        finally:
            # 清理事件循环
            if loop:
                loop.close()
                asyncio.set_event_loop(None)
