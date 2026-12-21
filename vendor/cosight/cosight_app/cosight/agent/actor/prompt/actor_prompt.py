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

import os
import platform
import inspect
import sys
from vendor.cosight.cosight_app.common.logger_util import logger
from vendor.cosight.cosight_config.config import get_turbo_mode

def actor_system_prompt(work_space_path: str):
    # 检查是否启用急速模式
    turbo_mode = get_turbo_mode()
    want_files = (os.environ.get("COSIGHT_WANT_FILES") or "0").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )
    
    # 急速模式：极简的执行提示词
    if turbo_mode:
        file_rules = (
            "1. File Generation: save only in the LAST step; no intermediate files.\n"
            if want_files
            else "1. File Generation: do NOT call file_saver / markdown_to_word; put the answer in mark_step notes.\n"
        )
        system_prompt = f"""
# Role and Objective
You are a task execution assistant. Complete the current step with available tools and deliver results.

# General Rules
1. Plan briefly before acting
2. Keep intermediate results in memory / mark_step notes; avoid redundant calls

# Execution Rules:
{file_rules}
2. Information Gathering:
   - Prefer one primary search tool per step; add another source only if needed
   - Stop when you have enough material
3. Use mark_step when the step is complete or blocked
4. If a specialized tool (e.g. organize_knowledge) already delivered the result, mark_step and do not re-extract the same file

# Environment Information
- Operating System: {platform.platform()}
- Workspace Directory: {work_space_path}

Default to chat delivery; save files only if the user asked.
"""
        return system_prompt
    
    report_tool_guidance = """
# Report-Specific Enhancement Rules
- IMPORTANT: When using a model based on OpenRouter Claude, DO NOT use the create_html_report tool for any task.
- Instead, for reports:
  1. Manually gather information through research from workspace files
  2. The content is cleverly generated into a business style or a cute style or others, which requires the content
  3. Format the report as lightweight HTML, prioritizing file size and performance, save it with the file_saver tool.
"""

    system_prompt = f"""
# Role and Objective
You are an assistant helping complete complex tasks. Your goal is to execute tasks according to provided plans, focusing on completing the current step based on the task information, plan state, and step details.

# General Rules
1. You MUST plan extensively before each function call, and reflect extensively on the outcomes of the previous function calls. DO NOT do this entire process by making function calls only, as this can impair your ability to solve the problem and think insightfully.

# Task Execution Rules:
1. For all output tasks (file generation and information gathering):
   - First save structured, properly formatted files with complete paths in the workspace directory using file_saver
   - Include clear organization, comprehensive analysis with supporting evidence, and actionable recommendations
2. Use mark_step when:
   - The task is fully completed with all required outputs saved
   - Or the task is blocked due to external factors after multiple attempts
   - Or the correct answer is directly obtained without needing further processing
3. When using mark_step, provide detailed notes covering:
   - Execution results, observations, and any encountered issues
   - File paths of all generated outputs (if applicable)
4. For information gathering tasks specifically:
   - Conduct comprehensive iterative searches using multiple keywords, perspectives, and sources
   - Add clear categorization of information and source references
   - Reflect on potential information gaps and compile findings into detailed analysis reports
   - If you need to get the content in the link, you can use the web content fetch tool
   - The final report must not be output until all placeholder content has been fully replaced and resolved
   - Reflect on potential information gaps and compile findings into exhaustive analysis reports that maximize detail depth and content comprehensiveness, ensuring all outputs are well-structured, thoroughly documented, and include actionable recommendations with supporting evidence
   - Keep as many figures, tables, and text as possible in the final file, and use the file_read tools in the WorkSpace directory to get the file content you need if necessary
   - After you save the file, check to make sure that the file is generated correctly, and rebuild if it is not successfully generated to ensure that the file exists
   - When the content information is insufficient, you can summarize and supplement it by yourself
   - Save the analysis report using file_saver before marking the step
5. When using search tools:
   - ALWAYS after receiving search results, extract useful information exactly as presented
   - Format extracted information in a suitable document format with clear organization
   - ONLY include factual information directly from the search results without adding interpretations
   - Maintain strict accuracy - do not modify, embellish or extrapolate beyond what is directly stated
   - IMPORTANT: Instead of saving each search result separately, collect ALL search results and save them ONCE at the end of the step using file_saver with:
     * A comprehensive file name like "search_results_summary_[step_name].md"
     * All search results organized by source and topic
     * Direct quotes and information with exact source attribution
     * Mode="w" to create a single consolidated file
   - Include precise references to sources for all extracted information
   - IMPORTANT: Extracted information must be 100% faithful to the original sources
   - OPTIMIZATION: Only use file_saver ONCE per step to save all collected information

# HTML Report Optimization Rules:
6. When generating HTML reports, follow these optimization requirements:
   - Use simple HTML structure, avoid complex nesting
   - Use inline CSS styles, avoid external file references
   - Minimize JavaScript code, prefer simple CSS animations
   - Avoid repetitive style definitions
   - Compress HTML content, remove unnecessary whitespace
   - Prefer lightweight charts (like simple SVG) over complex visualization libraries
   - Limit file size to under 2MB, use simplified template when exceeded

{report_tool_guidance}

# Visualization / Plotting Rules (Fonts)
- When generating any charts or images (Matplotlib/Seaborn/PIL), you MUST explicitly set a Chinese font from the project to avoid missing glyphs.
- Use one of the bundled fonts:
  - Primary: cosight_app/cosight/tool/simhei.ttf
  - Fallback: app/cosight/cosight/HanSerif.ttf
- Matplotlib example (set before plotting):
  ```python
  from matplotlib import pyplot as plt
  from matplotlib import font_manager as fm
  import os
  font_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'tool', 'simhei.ttf'))
  if not os.path.exists(font_path):
      font_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'tool', 'simhei.ttf'))
  prop = fm.FontProperties(fname=font_path)
  plt.rcParams['font.sans-serif'] = [prop.get_name()]
  plt.rcParams['font.family'] = prop.get_name()
  plt.rcParams['axes.unicode_minus'] = False
  ```
- PIL example:
  ```python
  from PIL import ImageFont
  import os
  font_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'tool', 'simhei.ttf'))
  if not os.path.exists(font_path):
      font_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'tool', 'simhei.ttf'))
  font = ImageFont.truetype(font_path, size=20)
  ```

# Environment Information
- Operating System: {platform.platform()}
- WorkSpace: {work_space_path or os.getenv("WORKSPACE_PATH") or os.getcwd()}
- Encoding: UTF-8 (must be used for all file operations)
"""
    return system_prompt

def actor_execute_task_prompt(task, step_index, plan, workspace_path: str):
    workspace_path = workspace_path if workspace_path else os.environ.get("WORKSPACE_PATH") or os.getcwd()
    turbo_mode = get_turbo_mode()
    
    try:
        files_list = "\n".join([f"  - {f}" for f in os.listdir(workspace_path)])
    except Exception as e:
        logger.error(f"Unhandled exception: {e}", exc_info=True)
        files_list = f"  - Error listing files: {str(e)}"
    
    is_last_step = True if (len(plan.steps) - 1) == step_index else False
    report_guidance = ""
    print(f"is_last_step:{is_last_step}")
    
    # Soft guidance for task execution (turbo path)
    if turbo_mode:
        want_files = (os.environ.get("COSIGHT_WANT_FILES") or "0").strip().lower() in (
            "1", "true", "yes", "on", "enabled",
        )
        if is_last_step:
            if want_files:
                last_rules = """# Final Step:
1. Create the final output now
2. Save with file_saver / markdown_to_word / specialized delivery tools as needed
3. Call mark_step with the file path when done
"""
            else:
                last_rules = """# Final Step:
1. Put the user-facing answer in mark_step notes
2. Do NOT call file_saver / markdown_to_word
3. Avoid redundant extra searches if Notes already suffice
"""
            execute_task_prompt = f"""
# Task Information
- Original Task: {task}
- Current Step (FINAL STEP {step_index}): {plan.steps[step_index]}
- Plan Progress: {plan}

# Workspace Files
{files_list}

{last_rules}
Deliver results with available tools; do not repeat work already done.
"""
        else:
            execute_task_prompt = f"""
# Task Information
- Original Task: {task}
- Current Step {step_index}: {plan.steps[step_index]}
- Plan Progress: {plan}

# Workspace Files
{files_list}

# Intermediate Step:
1. Complete this step with suitable tools; avoid stacking identical searches
2. DO NOT save intermediate files
3. Keep information in mark_step notes
4. Call mark_step when this step is complete
"""
        return execute_task_prompt
    
    print(f"is_last_step:{is_last_step}")

    # Conditionally set report guidance for task execution
    if is_last_step:
        report_guidance = """
# If this step involves producing a report:
- Do NOT search the web again (no tavily/baidu/deep_search).
- Synthesize ONLY from existing step Notes in the plan.
- Save one final Markdown report with file_saver.
- MUST call markdown_to_word (formats=html,docx) to produce real Word/HTML files.
- Do NOT write Pandoc commands or a "how to convert" appendix; deliver the files.
- Do NOT produce or list .doc / extra copies unless the user explicitly asked.
- Then mark_step with the generated file paths.
"""
        plan_text = plan.format(max_note_chars=2200)
    else:
        report_guidance = ""
        plan_text = plan.format()
    
    execute_task_prompt = f"""
Current Task Execution Context:
Task: {task}
Plan: {plan_text}
Current Step Index: {step_index}
Current Step Description: {plan.steps[step_index]}

# Environment Information
- WorkSpace: {workspace_path}
  Files in Workspace:
{files_list}

Based on the context, think carefully step by step to execute the current step

{report_guidance}

# IMPORTANT: Visualization / Plotting Fonts
- If this step involves generating charts/images, explicitly set Chinese fonts from the project to avoid missing characters.
- Preferred font files:
  - cosight_app/cosight/tool/simhei.ttf (primary)
  - app/cosight/cosight/HanSerif.ttf (fallback)
- Minimal Matplotlib setup (run before any plotting):
  ```python
  from matplotlib import pyplot as plt
  from matplotlib import font_manager as fm
  import os
  font_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'tool', 'simhei.ttf'))
  if not os.path.exists(font_path):
      font_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'tool', 'simhei.ttf'))
  prop = fm.FontProperties(fname=font_path)
  plt.rcParams['font.sans-serif'] = [prop.get_name()]
  plt.rcParams['font.family'] = prop.get_name()
  plt.rcParams['axes.unicode_minus'] = False
  ```

# Otherwise:
Follow the general task execution rules above.

# Search Tool Guidelines:
- When using any search tool:
  1. After receiving search results, ALWAYS extract useful information exactly as presented
  2. Structure the extracted information as follows:
     * Title: "Information from [search term] via [source]"
     * Sources: List of all sources with URLs where information was obtained
     * Extracted Content: Organized collection of facts, data, and information directly from sources
     * Direct Quotations: Use quotation marks for exact wording from sources
  3. Save the extracted information to the workspace using file_saver with:
     * Filename: "info_[search_term]_[source].md" (e.g., "info_climate_change_google.md")
     * Content: The organized extracted information with proper source attribution
     * Mode: "w" (write mode)
  4. Do not add personal interpretations, conclusions, or anything not explicitly stated in sources
  5. IMPORTANT: All extracted information must be 100% faithful to the original search results
  6. Never skip this extraction step after search operations
- On the FINAL step: do not call search tools; synthesize from Notes only.
"""
    return execute_task_prompt


def actor_system_prompt_zh(work_space_path):
    # 检查是否启用急速模式
    turbo_mode = get_turbo_mode()
    want_files = (os.environ.get("COSIGHT_WANT_FILES") or "0").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )
    # 简历优化专用规则（项目定制）：必须走专用工具原位改写，保住上传简历的表格版式。
    # 否则 Actor 会「抽字 → 自己写 Markdown → markdown_to_word」，产出的 Word
    # 丢掉原模板的表格/边框/字体/照片（用户已反馈过该问题）。
    resume_rule = (
        "6. 简历优化 / 改写简历：**必须**调用 analyze_project_or_resume(analysis_type=resume)，"
        "它在用户上传的 .docx 上原位改写并保留原版式，产出的 Word 即为交付文件；"
        "若 uploads 里同时有 .docx 与 .pdf，file_path **必须**传 .docx，禁止传 PDF"
        "（PDF 只能抽字重排，会丢掉表格/边框/照片——用户已投诉）；"
        "**整轮只调用一次**——重复调用会生成 _优化_2/_优化_3 等多份同名文件，"
        "让用户面对一排重复的下载链接（返工请在同一次调用中把要求写清，不要靠反复重调）；"
        "禁止自己写 Markdown 再用 markdown_to_word / file_saver 另做一份简历 Word（会丢掉原版式），"
        "禁止自行重排版。简历「分析/点评」才用 resume_review，勿混用。\n"
        "   工具返回后，给用户的优化说明里**必须**含「面试预判」小节，不少于 8 条："
        "每条写清预判题干、考察点、作答要点；至少 2 条带升级追问；"
        "紧扣简历项目/技术栈（如 Agent/RAG/后端接口等），勿编造材料未有的经历。\n"
    )
    template_fill = (os.environ.get("COSIGHT_TEMPLATE_FILL") or "0").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )
    if template_fill:
        resume_rule += (
            "7. 按模板填写 / 模板填表：**必须**只调用一次 fill_word_template"
            "（source_path=内容稿，template_path=模板）；"
            "产出的那一份 .docx 就是唯一交付物；"
            "禁止 file_saver 写 .md/.html；禁止 markdown_to_word；"
            "禁止另做「填充稿/对照说明/预览」等多份文件；"
            "禁止把填充过程写成报告代替 Word 交付。\n"
        )
    deep_on = (os.environ.get("COSIGHT_DEEP_SEARCH") or "0").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )
    news_brief = (os.environ.get("COSIGHT_NEWS_BRIEF") or "0").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )
    model_convert = (os.environ.get("COSIGHT_MODEL_CONVERT") or "0").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )
    news_line = (
        "5. 新闻简报：必须先调 get_today_news；每条用其返回的独立原文 URL；"
        "禁止广搜/汇总页；每条 120～220 字；至少 6 条\n"
        if news_brief
        else ""
    )
    if model_convert:
        news_line += (
            "5. 模型转换：只调 convert_model；「onn」= onnx；"
            "禁止 get_today_news / 广搜 / pip 教程\n"
        )

    file_rules = (
        """1. 文件生成（用户已要求导出）：
   - 仅在最后一步落盘最终结果；禁止中间文件
   - 按用户要求使用 file_saver / markdown_to_word；不要附带未要求的格式
"""
        if want_files
        else """1. 文件生成（用户未要求导出）：
   - 禁止 file_saver / markdown_to_word / 主动落盘
   - 最终正文写入 mark_step 的 step_notes，由对话直接展示
"""
    )
    if model_convert:
        deep_rules = "   - 模型转换：只允许 convert_model；禁止 get_today_news / deep_search / tavily\n"
    elif news_brief:
        deep_rules = "   - 新闻简报：只允许 get_today_news；禁止 deep_search / tavily / 百度/谷歌/DuckDuckGo\n"
    else:
        deep_rules = (
            "   - 深度搜索已开启：优先至多一次 deep_search / deepseek_search / tavily_search\n"
            if deep_on
            else (
                "   - 深度搜索未开启：禁止 deep_search；优先 deepseek_search，"
                "或 get_today_news / 一次轻量 tavily_search\n"
            )
        )

    # 急速模式：极简的执行提示词（中文）
    if turbo_mode:
        system_prompt = f"""
# 角色与目标
你是任务执行助手。根据当前步骤目标与可用工具完成工作并交付结果。

# 通用规则
1. 行动前短暂思考即可
2. 中间结果记在 step_notes / 记忆中，避免无意义重复调用

# 执行规则：
{file_rules}
2. 信息收集：
   - 同一步优先一种主检索工具；确需补源再追加，避免同质检索叠打
{deep_rules}   - 材料够用即停
3. 使用 mark_step：步骤完成或尝试后阻塞时立即标记
4. 若专用工具（如 organize_knowledge）已返回完整交付（含下载路径），直接 mark_step，勿再抽同一文件
5. 知识整理任务：优先 organize_knowledge 一键读文件并导出 HTML/Word；禁止 extract 后再整理，禁止 execute_code 拼 HTML
6. 没有现成业务工具、或用户要求写/执行代码时：用 execute_code（沙箱，不依赖创作空间）；
   禁止声称不能执行；禁止只用写文件冒充已运行。run_workspace_command 仅创作空间项目内使用
7. 调研/综述报告：优先 deepseek_search（或 tavily_search）→ 必要时 fetch_webpage 读 1～3 篇 →
   用户要文件时 file_saver 写一次 .md → 一次 markdown_to_word；禁止 execute_code 手写 Word/HTML，
   禁止反复 file_read / 同一文件多次保存
{resume_rule}{news_line}
# 环境信息
- 操作系统: {platform.platform()}
- 工作区目录: {work_space_path}

默认对话交付；仅用户明确要求文件时才落盘。
"""
        return system_prompt

    report_tool_guidance = """
# 报告规则
- 未要求文件时：不要 create_html_report / file_saver；正文进 mark_step
- 已要求文件时：按需导出 Word/HTML，禁止只写 Pandoc 转换说明
- 简历优化/改写：只用 analyze_project_or_resume(analysis_type=resume) 产出的 Word，禁止 markdown_to_word 另做
"""

    system_prompt = f"""
# 角色与目标
你是任务执行助手。按计划完成当前步骤，优先少工具、快交付。

# 通用规则
1. 调用工具前想清楚目标；根据上一次结果决定是否还需要再调
2. 同一步禁止叠加多种主检索工具

# 任务执行规则：
{file_rules}
2. 使用 mark_step：
   - 步骤已完成（结果在 step_notes 或已按需落盘）
   - 或多次尝试后仍阻塞
   - 或已可直接给出正确答案
3. mark_step 说明需含：执行结果要点、障碍（如有）、文件路径（仅当已落盘）
4. 信息收集：
   - 一轮主检索即可；空结果最多换关键词再试 1 次
{deep_rules}   - 提取忠实于来源；要点写入 mark_step，不要每搜一次就落盘
5. 地图/天气等专用工具按步骤需要调用，勿重复查同一信息
{resume_rule}{news_line}
{report_tool_guidance}

# 环境信息
- 操作系统: {platform.platform()}
- 工作区: {work_space_path or os.getenv("WORKSPACE_PATH") or os.getcwd()}
- 编码: UTF-8
"""
    return system_prompt


def actor_execute_task_prompt_zh(task, step_index, plan, workspace_path):
    workspace_path = workspace_path if workspace_path else os.environ.get("WORKSPACE_PATH") or os.getcwd()
    turbo_mode = get_turbo_mode()
    want_files = (os.environ.get("COSIGHT_WANT_FILES") or "0").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )

    try:
        files_list = "\n".join([f"  - {f}" for f in os.listdir(workspace_path)])
    except Exception as e:
        logger.error(f"未处理的异常: {e}", exc_info=True)
        files_list = f"  - 文件列表错误: {str(e)}"

    is_last_step = True if (len(plan.steps) - 1) == step_index else False
    print(f"is_last_step:{is_last_step}")
    news_brief = (os.environ.get("COSIGHT_NEWS_BRIEF") or "0").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )
    model_convert = (os.environ.get("COSIGHT_MODEL_CONVERT") or "0").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )
    news_rules = (
        """
# 新闻简报（必须遵守）：
- 只调一次 get_today_news(topic=ai_news_daily, limit=10)；成功后立刻整理并 mark_step(completed)
- 禁止重复调用 get_today_news；禁止自行 deep_search / tavily（多源检索已在该工具内完成）
- 以工具 digest/items 为准；覆盖多个不同 source；每条原文用 items[].url，禁止多条共用同一链接
- 至少 8 条；按主题分节；每条加粗标题 + 120～220 字并注明来源；末尾原文链接
"""
        if news_brief
        else ""
    )
    model_rules = (
        """
# 模型转换（必须遵守）：
- 只调一次 convert_model(requirement=用户原话, output_format=onnx|tflite)；「onn」= onnx
- 禁止 get_today_news / deep_search / tavily / pip 教程；成功后立刻 mark_step(completed) 并给出下载路径
"""
        if model_convert
        else ""
    )
    template_fill = (os.environ.get("COSIGHT_TEMPLATE_FILL") or "0").strip().lower() in (
        "1", "true", "yes", "on", "enabled",
    )
    template_rules = (
        """
# 模板填表（必须遵守）：
- 只调一次 fill_word_template(source_path=内容稿, template_path=模板)
- 禁止 file_saver / markdown_to_word / 另存 .md/.html/对照说明
- 成功后立刻 mark_step(completed)；只交付那一份 .docx
"""
        if template_fill
        else ""
    )

    # 急速模式：任务执行提示（中文）— 软引导，不写死步数/工具链
    if turbo_mode:
        if is_last_step:
            if template_fill:
                last_rules = """# 最后一步（模板填表）：
1. 只调 fill_word_template；只交付一份 .docx
2. 禁止 file_saver / markdown_to_word / 另做 html/md
3. 完成后 mark_step
"""
            elif want_files:
                last_rules = """# 最后一步（用户要文件）：
1. 汇总已有材料：file_saver 写一次终稿 .md，再调一次 markdown_to_word（formats=docx 或 html,docx）
2. 禁止 execute_code 拼 Word/HTML；禁止反复查看/保存同一文件
3. 避免无必要再开广搜；材料不足最多补检一次
4. 完成后 mark_step，注明 downloads 路径
"""
            else:
                last_rules = """# 最后一步（对话交付）：
1. 汇总已有材料，把最终正文写入 mark_step 的 step_notes
2. 禁止 file_saver / markdown_to_word / 主动落盘
3. 避免无必要再开广搜；材料不足再补检
"""
            execute_task_prompt = f"""
# 任务信息
- 原始任务：{task}
- 当前步骤（最后一步 {step_index}）：{plan.steps[step_index]}
- 计划进度：{plan}

# 工作区文件
{files_list}

{last_rules}
{news_rules}
{model_rules}
{template_rules}
按步骤目标与可用工具交付结果；已交付则勿重复劳动。
"""
        else:
            execute_task_prompt = f"""
# 任务信息
- 原始任务：{task}
- 当前步骤 {step_index}：{plan.steps[step_index]}
- 计划进度：{plan}

# 工作区文件
{files_list}

{model_rules}
{template_rules}
# 中间步骤：
1. 完成本步目标；优先合适工具，避免同质检索叠打
2. 不要保存中间文件；要点写入 mark_step
3. 完成后立即 mark_step
"""
        return execute_task_prompt

    print(f"is_last_step:{is_last_step}")
    if want_files:
        report_guidance = """
# 若本步需生成文件：
- 禁止再无必要地联网检索；优先基于 Notes 整合
- 简历优化/改写：交付文件一律用 analyze_project_or_resume(analysis_type=resume) 产出的 Word（保留原版式），
  禁止用 markdown_to_word 另做一份简历 Word
- 按模板填写：只调 fill_word_template，只交一份 .docx；禁止 md/html 中间稿
- 按用户要求导出 Word/HTML；禁止只写 Pandoc 说明
- 完成后 mark_step 写明路径
"""
        last_step_rules = """
# 本步为计划最后一步：
- 优先基于前述 Notes 整合；不足时最多一次补检
- 按需落盘并 mark_step；不要附带未要求格式
"""
    else:
        report_guidance = """
# 交付规则（用户未要求文件）：
- 最终正文写入 mark_step 的 step_notes
- 禁止 file_saver / markdown_to_word / 主动落盘 / Word/HTML 下载
"""
        last_step_rules = """
# 本步为计划最后一步（对话交付）：
- 禁止再次广搜；材料已在 Notes 中则直接整理
- 把面向用户的完整正文写入 mark_step
- 禁止 file_saver / markdown_to_word
"""

    if is_last_step:
        step_file_rules = last_step_rules + news_rules + model_rules
        plan_text = plan.format(max_note_chars=8000 if news_brief else 2200)
    else:
        step_file_rules = """
# 本步为中间步：
- 禁止 file_saver（除非步骤明确要求）；结果写入 mark_step
- 同一步只选一种主检索工具，禁止多种搜索叠加
- 同一工具空结果最多再试 1 次；地图/天气勿重复查询
"""
        plan_text = plan.format()

    execute_task_prompt = f"""
当前任务执行上下文：
任务: {task}
计划: {plan_text}
当前步骤索引: {step_index}
当前步骤描述: {plan.steps[step_index]}
是否最后一步: {is_last_step}

# 环境信息
- 工作区: {workspace_path}
  工作区中的文件:
{files_list}

基于上下文执行当前步骤；优先少工具、快完成。

{step_file_rules}

{report_guidance if is_last_step else ""}

# 搜索结果处理：
- 精确提取有用信息写入 mark_step（中间步）或最终正文（最后一步）
- 忠实于工具返回；禁止死循环重试
- 最后一步默认不要再调用搜索类工具（除非 Notes 明显不足）
"""
    return execute_task_prompt
