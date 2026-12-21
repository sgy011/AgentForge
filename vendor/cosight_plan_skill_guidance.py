# -*- coding: utf-8 -*-
"""多智能体规划技能包：任务路由、多步编排、缺工具时写代码规范、反空转。

注入 Cosight Planner/Actor 的 output_format，质量优先于「步数尽量少」。
硬性 1 步只保留在「工具一锤子就能交付」的极简场景；多数任务允许 2～5 步有意义编排。
"""
from __future__ import annotations

from typing import Optional

# ---------------------------------------------------------------------------
# 反空转（所有任务通用）
# ---------------------------------------------------------------------------
ANTI_IDLE = """
【反空转红线 — 违反即任务失败】
1. 禁止把工具调用写成 DSML / XML / 伪代码 / 「Summary: invoke name=…」当正文。
2. 禁止用 execute_code / run_workspace_command 探测环境（print(1)、sys.version、读 SKILL.md、
   列无关目录、node -e 等）；这些不产生用户交付物。
3. 禁止为了「看起来忙」拆空步骤：对比基线、读 chat_history.json、编造「材料未齐」而阻塞。
4. 每一步结束必须有可验收产物：文件路径、报告正文、清单条目或明确结论；答不出「用户拿到什么」就删掉该步。
5. 已有平台工具能做的事，禁止手搓等价实现（例如有 scan_document 却自己用 PIL 写 PDF）。
6. 禁止用 mark_step(blocked) 表示「还没做完 / 下次再标」——blocked 只留给真硬失败；
   未完成就继续调用工具，做完再 mark_step(completed)。过早 blocked 会卡死依赖步骤。
""".strip()

# ---------------------------------------------------------------------------
# 任务路由表（先选工具，再规划步数）
# ---------------------------------------------------------------------------
TASK_ROUTING = """
【任务路由 — 先选对工具，再决定步数】
| 用户意图 | 首选工具 | 建议步数 | 交付物 |
| 证书/证件/拍照扫描成 PDF/Word/图 | scan_document | 1～3 | downloads 成品 |
| 图片表格扫描/整理成 Excel | scan_document(output_format=xlsx) | 1～2 | .xlsx |
| 图片格式转换 / 数据增强 | convert_image | 1～2 | zip/图片 |
| 音频转换 | convert_audio | 1～2 | 音频文件 |
| 模型权重 .pt/.pth → ONNX/TFLite（onn=onnx） | convert_model | 1 | .onnx/.tflite |
| 项目分析 / 简历分析优化 / 面试出题 | analyze_project_or_resume | 1～2 | 报告+Word |
| 试卷/资料→系统讲义 | organize_knowledge | 1～2 | HTML±Word |
| 今日新闻简报 | get_today_news | 1 | 对话正文+原文链接 |
| AI 动态+项目调查报告 | deep_search / 网页检索 ± get_today_news | 3～4 | 按「动态」「项目」成稿±Word |
| 调研/综述/多源对比 | deepseek_search ± fetch_webpage（深度开则 deep_search） | 3～5 | 报告±Word/HTML |
| 模板填表 | fill_word_template | 1～2 | docx |
| 数据集划分/图片数据集 | split_dataset / make_image_dataset | 1～3 | zip |
| 代码计算 / 脚本生成 txt·csv·json 等 | execute_code（沙箱） | 1～2 | 可下载文件+运行结果 |
| 图片材料按样图加红框/框选姓名班级 | execute_code（Pillow） | 1～2 | 标注图 zip（非 Word） |
| 创作空间写项目代码并运行 | write_workspace_file ± run_workspace_command | 2～4 | 项目文件 |
| 纯讲解问答 | 无工具或轻检索 | 1～2 | 对话正文 |

路由原则：命中上表就优先走对应工具；未命中再考虑 execute_code 补缺。
用户明确要求「写代码 / 执行 / 沙箱 / 没有现成工具」时，必须走 execute_code，禁止改用手写文件冒充。
图片加框：禁止规划「导出 docx」；禁止 mark_step(blocked/completed) 表示「已解压/清单好了」——
必须 execute_code 画红框并打 zip 到 downloads 后才 completed。
""".strip()

# ---------------------------------------------------------------------------
# 多步编排质量
# ---------------------------------------------------------------------------
MULTI_STEP_QUALITY = """
【多步编排 — 质量优先于步数少】
- 简单「工具一锤子交付」（仅转换/仅扫描/仅出新闻）：1 步即可，最后 mark_step。
- 需要「确认材料 → 处理 → 校验/说明」：2～3 步，例如：
  1) 确认上传文件与目标格式；2) 调用业务工具产出成品；3) 核对 downloads 并写清下载路径与要点。
- 研究/多源报告：3～5 步（分主题检索 → 交叉印证 → 成稿 → 按需导出），勿压成单次聚合敷衍。
- 成稿步必须：file_saver 一次写 .md → markdown_to_word 一次导出；禁止 execute_code 写报告/Word。
- 步骤文案写「用户将拿到什么」，不写工具内部实现细节；依赖仅在真正需要上游输出时声明。
- 不要为凑步数硬拆，也不要为省事把校验、导出、正文揉成无法验收的一大步。
""".strip()

# ---------------------------------------------------------------------------
# 缺工具时写代码
# ---------------------------------------------------------------------------
CODE_WHEN_NEEDED = """
【缺工具时写代码 — execute_code 可用】
区分两种能力（不要混用）：
- execute_code：多智能体通用沙箱，**不依赖创作空间是否打开**，可直接跑 Python 并写工作区文件。
- run_workspace_command：仅创作空间（已打开项目文件夹）用于跑项目内脚本；未开创作空间时不要提它。

何时必须用 execute_code：
- 平台没有对应业务工具（扫描/填表/新闻/知识整理等对不上）；或
- 用户明确要求写代码、执行代码、沙箱运行、自己实现计算/生成 txt·csv·json 等。

必须遵守：
1. 真调 execute_code(code=...)；禁止声称「不能执行代码 / 没有运行能力」。
2. 禁止只用 write_workspace_file / file_saver 手写结果冒充「已执行」——用户要的是运行产物。
3. 工作区：读写仅限 WORKSPACE_PATH / uploads / downloads；禁止碰 .env、系统目录、他人目录。
4. 沙箱断网：不要 pip install / 访问外网；缺依赖就说明缺口。
5. 密钥：不要打印或回传 KEY/TOKEN/SECRET/PASSWORD。
6. 目的明确：代码须产出用户要的文件或计算结果；禁止 print(1)、读 SKILL.md 等空转探测。
7. 失败可读：捕获异常，中文说明原因与已生成的部分产物。
""".strip()

CODE_EXEC_MUST = """
【代码执行验收 · 强制】
你可以使用工具 execute_code 在沙箱运行 Python（与创作空间无关）。
本任务要求真正执行代码：必须调用 execute_code，在代码内写入目标文件（如 downloads 下的 txt/csv/json）；
禁止声称不能执行；禁止仅用 write_workspace_file / file_saver 手写内容代替执行。
""".strip()

# ---------------------------------------------------------------------------
# 文档扫描专节（可多步，但必须真调工具）
# ---------------------------------------------------------------------------
SCAN_PLAYBOOK = """
【文档扫描剧本】
目标：把拍照/截图/证书/表格变成可下载成品（PDF / Word / 扫描图 / Excel）。

推荐 2～3 步（质量优先）：
1. 确认材料：file_path=上传图（workspace/uploads/…），目标格式
   （证书默认 pdf/image；点名 Word 才用 docx；表格整理成 Excel → xlsx）。
2. 调用 scan_document(file_path=…, output_format=pdf|docx|image|xlsx, requirement=用户原话,
   enhance_mode=certificate|photo|document)；禁止手写 PDF / 禁止 DSML 伪调用。
   用户要 Excel 时必须 output_format=xlsx 且开启 OCR，禁止只交 PDF/图片敷衍。
3. （可选）核对 downloads 中的成品，用 3～6 句说明增强/页数/下载路径；mark_step(completed)。

极简场景（用户只说「转成 PDF」且路径已明确）：允许 1 步直接 scan_document。
禁止：execute_code 探测、读 SKILL.md、拆「先环境检查再扫描」空转。
""".strip()

# ---------------------------------------------------------------------------
# 交付与回复
# ---------------------------------------------------------------------------
DELIVERY_REPLY = """
【交付与回复】
- 用户要文件时：downloads 路径必须真实存在；正文简要说明，勿塞工具过程。
- 用户只要对话：不要主动 markdown_to_word / 假下载链接。
- 媒体增强 → .zip；扫描证书 → .pdf（或点名格式）；分析报告 → .docx；知识整理 → HTML±Word。
- 终稿禁止残留：Plan Status、step_notes、Progress、DSML、验收未通过红字。
""".strip()

# ---------------------------------------------------------------------------
# AI 动态 + 项目调查（用户口径）
# ---------------------------------------------------------------------------
NEWS_PROJECT_SURVEY = """
【AI 动态与项目调查 — 必须按用户口径拆步】
用户要了解的是两块，不要擅自改成「产业落地 / 资本政策 / 监管争议 / 投融资盘点」等投行式维度：
1) 近期动态：模型发布、产品更新、重要事件、开源动态、值得关注的资讯（新闻/动态向）
2) 相关项目：产品、开源仓库、企业/落地项目、有公开进展的项目线索（项目向）

推荐 3～4 步（步骤文案必须能看出「动态」或「项目」）：
1. 检索并整理近期 AI 动态清单（每条：要点 + 时间 + 来源）
2. 检索并整理相关项目清单（每条：项目是什么、进展、时间、来源）
3. 交叉核验后写调查报告正文：用「近期动态」「相关项目」两大板块组织，可附极短综合判断
4. （仅当用户要 Word/HTML/导出时）file_saver → markdown_to_word / 导出 HTML

禁止：
- 把计划拆成用户未点名的「产业/资本/政策/监管」专章当主线；
- 步骤标题写成与「动态」「项目」无关的抽象口径；
- 只用 get_today_news 单次聚合敷衍（可作线索，须配合检索与交叉印证）。
每条信息标注时间与来源；终稿章节名对齐「动态」「项目」。
""".strip()


def build_plan_skill_addon(
    *,
    is_scan: bool = False,
    is_analyze: bool = False,
    is_media: bool = False,
    is_model_convert: bool = False,
    is_ko: bool = False,
    is_news: bool = False,
    is_news_project_survey: bool = False,
    is_code_exec: bool = False,
) -> str:
    """拼进 Cosight output_format 的规划技能正文。"""
    parts = [
        "【规划技能包】",
        ANTI_IDLE,
        TASK_ROUTING,
        MULTI_STEP_QUALITY,
        CODE_WHEN_NEEDED,
        DELIVERY_REPLY,
    ]
    if is_code_exec:
        parts.append(CODE_EXEC_MUST)
    if is_scan:
        parts.append(SCAN_PLAYBOOK)
    if is_analyze:
        parts.append(
            "【分析专属】优先 1～2 步调用 analyze_project_or_resume；"
            "禁止读 chat_history / 编造基线；报告全文作正文并附 Word 路径。"
        )
    if is_model_convert:
        parts.append(
            "【模型转换专属】只 1 步、只调 convert_model；"
            "「onn」= onnx；禁止 get_today_news / 广搜 / pip 教程；"
            "成品为 .onnx/.tflite，禁止额外 Word/HTML。"
        )
    if is_media:
        parts.append(
            "【媒体专属】优先 convert_image/convert_audio；成品通常 .zip；"
            "禁止额外造 Word/HTML 说明文档。"
        )
    if is_ko:
        parts.append(
            "【知识整理专属】优先 organize_knowledge；禁止先 OCR 再手搓 HTML。"
        )
    if is_news_project_survey:
        parts.append(NEWS_PROJECT_SURVEY)
    elif is_news:
        parts.append(
            "【新闻简报专属】只 1 步、只调 get_today_news(limit=10)；"
            "工具内已多源聚合，保留每条独立原文 URL 与不同 source；"
            "不要拆成「对话正文」与「成品」两步，未点名 Word/HTML 时不要落盘。"
        )
    return "\n\n".join(parts)


def build_scan_guidance() -> str:
    """扫描任务专用短指引（替换旧「只许 1 步」硬串）。"""
    return (
        "【文档扫描】\n"
        f"{SCAN_PLAYBOOK}\n\n"
        f"{ANTI_IDLE}\n"
    )


def build_general_orchestrate_preamble() -> str:
    """通用编排开场（所有非极简强制路径共用）。"""
    return (
        "【编排原则】质量优先于步数少：按规划技能包路由工具、拆 1～5 个可验收步骤；"
        "有平台工具则调用，无工具再写代码（遵守沙箱与工作区规范）；"
        "禁止空转探测与 DSML 伪调用。"
        "请只输出面向用户的最终正文（可用 Markdown）。"
        "不要复述执行计划、步骤列表、Notes、Progress、工具调用过程。"
        "不要写 Pandoc/格式转换附录。"
    )


def plan_skill_summary_for_tests() -> dict:
    """测试用：暴露关键片段是否齐全。"""
    return {
        "has_anti_idle": "反空转" in ANTI_IDLE,
        "has_routing": "scan_document" in TASK_ROUTING,
        "has_code": "沙箱" in CODE_WHEN_NEEDED,
        "has_scan": "scan_document" in SCAN_PLAYBOOK,
        "allows_multi_step": "2～3" in SCAN_PLAYBOOK or "1～3" in MULTI_STEP_QUALITY,
    }
