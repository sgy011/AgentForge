"""AgentForge · 配置（独立部署，不依赖外部项目目录）"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env", override=True)

AGENT_NAME = "AgentForge"
AGENT_VERSION = "1.0.0"
AGENT_DESCRIPTION = (
    "面向人工智能专业的学习与交流平台："
    "知识问答优先检索课程知识库，「人工智能专栏」提供体系化学习内容"
    "（课程讲义、模型框架、前沿论文）；"
    "资源转换、文档处理、知识整理（试卷/资料→学习讲义 Word/HTML）、"
    "图片数据集制作与资讯等处理能力本地落盘；"
    "学习交流社区支持发帖讨论、项目分享与互评；"
    "含项目/简历/模拟答辩面试分析台；支持单智能体与 Co-Sight 多智能体。"
)

# 默认 0.0.0.0：轻量服务器 / 宝塔外网可直接访问；本机调试可在 .env 写 127.0.0.1
HOST = os.getenv("AGENT_HOST", "0.0.0.0")
PORT = int(os.getenv("AGENT_PORT", "5100"))
DEBUG = os.getenv("AGENT_DEBUG", "0").strip() in ("1", "true", "True", "yes")

# ══════════════════════════════════════════════════════════════════════
# 会话密钥：生产环境必须显式配置，禁止静默使用开发默认值
# ══════════════════════════════════════════════════════════════════════
# 之前是 `or "yunzhan-agent-dev-secret"` 的硬编码兜底：一旦 .env 丢失/漏配，
# 服务仍能启动但会话签名可被任何人伪造 → 越权登录。改为启动即失败（fail fast）。
_DEV_SECRET = "yunzhan-agent-dev-secret"
SECRET_KEY = (os.getenv("AGENT_SECRET_KEY") or os.getenv("SECRET_KEY") or "").strip()
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = _DEV_SECRET
        print("[安全告警] 未设置 AGENT_SECRET_KEY，正在使用开发默认密钥（仅允许 AGENT_DEBUG=1 时）")
    else:
        raise RuntimeError(
            "未设置 AGENT_SECRET_KEY：生产环境必须配置强随机密钥，否则会话 Cookie 可被伪造。\n"
            "  生成：python -c \"import secrets;print(secrets.token_urlsafe(48))\"\n"
            "  然后写入 .env：AGENT_SECRET_KEY=<生成值>\n"
            "  （仅本地调试可设 AGENT_DEBUG=1 跳过此检查）"
        )
elif SECRET_KEY == _DEV_SECRET and not DEBUG:
    raise RuntimeError(
        "AGENT_SECRET_KEY 仍是开发默认值 'yunzhan-agent-dev-secret'，生产环境必须替换。\n"
        "  生成：python -c \"import secrets;print(secrets.token_urlsafe(48))\""
    )

WORKSPACE = Path(os.getenv("AGENT_WORKSPACE", str(ROOT / "workspace")))
_LEGACY_UPLOAD_DIR = WORKSPACE / "uploads"
_LEGACY_DOWNLOAD_DIR = WORKSPACE / "downloads"
AUTH_DB_PATH = Path(os.getenv("AGENT_AUTH_DB", str(WORKSPACE / "auth.db")))
KB_CHROMA_DIR = Path(os.getenv("AGENT_KB_CHROMA_DIR", str(WORKSPACE / "kb_chroma")))
KB_DOCS_DIR = Path(os.getenv("AGENT_KB_DOCS_DIR", str(WORKSPACE / "zsk")))
for _d in (WORKSPACE, _LEGACY_UPLOAD_DIR, _LEGACY_DOWNLOAD_DIR, KB_CHROMA_DIR, KB_DOCS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# —— 外部 AI Wiki：Explorer-Dong/open-csai-wiki ——
# OPEN_CSAI_WIKI_ENABLED=1 启用；SECTIONS=llm,base（或 all）
OPEN_CSAI_WIKI_ENABLED = (os.getenv("OPEN_CSAI_WIKI_ENABLED") or "1").strip()
OPEN_CSAI_WIKI_REPO = (
    os.getenv("OPEN_CSAI_WIKI_REPO") or "https://github.com/Explorer-Dong/open-csai-wiki.git"
).strip()
OPEN_CSAI_WIKI_SECTIONS = (os.getenv("OPEN_CSAI_WIKI_SECTIONS") or "llm,base").strip()

# —— 工程补充：charliedream1/ai_wiki ——
AI_WIKI_ENABLED = (os.getenv("AI_WIKI_ENABLED") or "1").strip()
AI_WIKI_REPO = (
    os.getenv("AI_WIKI_REPO") or "https://github.com/charliedream1/ai_wiki.git"
).strip()
AI_WIKI_BRANCH = (os.getenv("AI_WIKI_BRANCH") or "master").strip()

# —— 按登录用户隔离 uploads/downloads（工具仍 import UPLOAD_DIR / DOWNLOAD_DIR）——
from contextvars import ContextVar
from typing import Optional as _Optional

_request_user_id: ContextVar[_Optional[int]] = ContextVar("agent_request_user_id", default=None)
_request_project_id: ContextVar[_Optional[str]] = ContextVar("agent_request_project_id", default=None)


def bind_request_user(user_id: _Optional[int]) -> None:
    """请求开始时绑定当前用户，使 UPLOAD_DIR/DOWNLOAD_DIR 指向该用户目录。"""
    try:
        uid = int(user_id) if user_id is not None else None
    except (TypeError, ValueError):
        uid = None
    _request_user_id.set(uid)


def bind_request_project(project_id: _Optional[str]) -> None:
    pid = (project_id or "").strip() or None
    _request_project_id.set(pid)


def current_request_user_id() -> _Optional[int]:
    return _request_user_id.get()


def current_request_project_id() -> _Optional[str]:
    return _request_project_id.get()


def user_upload_dir(user_id: _Optional[int] = None) -> Path:
    uid = user_id if user_id is not None else _request_user_id.get()
    if uid is None:
        return _LEGACY_UPLOAD_DIR
    p = WORKSPACE / "users" / str(int(uid)) / "uploads"
    p.mkdir(parents=True, exist_ok=True)
    return p


def user_download_dir(user_id: _Optional[int] = None) -> Path:
    uid = user_id if user_id is not None else _request_user_id.get()
    if uid is None:
        return _LEGACY_DOWNLOAD_DIR
    p = WORKSPACE / "users" / str(int(uid)) / "downloads"
    p.mkdir(parents=True, exist_ok=True)
    return p


class _UserAwareDir:
    """伪装成 Path：按当前请求用户切换到 workspace/users/<uid>/{uploads|downloads}。"""

    __slots__ = ("_kind",)

    def __init__(self, kind: str):
        self._kind = kind  # uploads | downloads

    def _path(self) -> Path:
        if self._kind == "uploads":
            return user_upload_dir()
        return user_download_dir()

    def __truediv__(self, other):
        return self._path() / other

    def __str__(self) -> str:
        return str(self._path())

    def __fspath__(self) -> str:
        return str(self._path())

    def __repr__(self) -> str:
        return repr(self._path())

    def __eq__(self, other) -> bool:
        try:
            return self._path() == other
        except Exception:
            return False

    def __hash__(self) -> int:
        return hash(self._path())

    def __getattr__(self, name: str):
        return getattr(self._path(), name)


UPLOAD_DIR = _UserAwareDir("uploads")
DOWNLOAD_DIR = _UserAwareDir("downloads")

# LLM（OpenAI 兼容：默认 DeepSeek；视觉能力单独走 Kimi）
_provider = (os.getenv("AI_API_PROVIDER") or "deepseek").strip().lower()
DEEPSEEK_API_KEY = (
    os.getenv("DSZ_KEY") or os.getenv("DEEPSEEK_API_KEY") or ""
).strip()
KIMI_API_KEY = (
    os.getenv("KIMI_API_KEY") or os.getenv("MOONSHOT_API_KEY") or ""
).strip()
QWEN_API_KEY = (
    os.getenv("QWEN_API_KEY") or os.getenv("DASHSCOPE_API_KEY") or ""
).strip()
QWEN_BASE_URL = (
    os.getenv("QWEN_BASE_URL")
    or "https://maas.qianwenaiapi.com/compatible-mode/v1"
).rstrip("/")
QWEN_MODEL = (os.getenv("QWEN_MODEL") or "qwen3.8-max").strip()
_base_hint = (
    os.getenv("OPENAI_BASE_URL")
    or os.getenv("DEEPSEEK_BASE_URL")
    or os.getenv("KIMI_BASE_URL")
    or os.getenv("MOONSHOT_BASE_URL")
    or ""
).lower()
_use_qwen = _provider in ("qwen", "dashscope", "aliyun")
_use_kimi = (not _use_qwen) and _provider in ("kimi", "moonshot")
_use_deepseek = (not _use_qwen) and (not _use_kimi) and (
    _provider in ("deepseek", "", "auto")
    or bool(DEEPSEEK_API_KEY)
    or ("deepseek" in _base_hint)
)
# 未显式选 kimi/qwen 时默认 DeepSeek
if not _use_qwen and not _use_kimi:
    _use_deepseek = True
DASHSCOPE_API_KEY = (
    QWEN_API_KEY
    if _use_qwen
    else (
    DEEPSEEK_API_KEY
    if _use_deepseek
    else (
        KIMI_API_KEY
        if _use_kimi
        else (
            DEEPSEEK_API_KEY
            or KIMI_API_KEY
                or QWEN_API_KEY
            or os.getenv("OPENAI_API_KEY")
            or ""
            )
        )
    )
).strip()


def _ensure_openai_v1(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if not u:
        return u
    if u.endswith("/v1"):
        return u
    return u + "/v1"


LLM_BASE_URL = _ensure_openai_v1(
    QWEN_BASE_URL
    if _use_qwen
    else (
    os.getenv("OPENAI_BASE_URL")
    or os.getenv("DEEPSEEK_BASE_URL")
    or os.getenv("KIMI_BASE_URL")
    or os.getenv("MOONSHOT_BASE_URL")
    or (
        "https://api.deepseek.com"
        if _use_deepseek
        else (
            "https://api.moonshot.cn/v1"
            if _use_kimi
                else QWEN_BASE_URL
            )
        )
    )
)
LLM_MODEL = (
    (os.getenv("QWEN_MODEL") or QWEN_MODEL)
    if _use_qwen
    else (
    os.getenv("AGENT_CHAT_MODEL")
    or os.getenv("DEEPSEEK_MODEL")
    or os.getenv("KIMI_MODEL")
    or os.getenv("DASHSCOPE_CHAT_MODEL")
    or (
            "deepseek-flash"
        if _use_deepseek
            else ("kimi-k2.6" if _use_kimi else QWEN_MODEL)
        )
    )
)
LLM_TIMEOUT = int(os.getenv("AGENT_LLM_TIMEOUT", "180"))
MAX_TOOL_ROUNDS = int(os.getenv("AGENT_MAX_TOOL_ROUNDS", "8"))
LLM_TEMPERATURE = float(os.getenv("AGENT_LLM_TEMPERATURE", "1"))

# 视觉（OCR / 看图）：默认走 Kimi，与对话 DeepSeek 分离
VISION_API_KEY = (
    os.getenv("VISION_API_KEY")
    or KIMI_API_KEY
    or os.getenv("MOONSHOT_API_KEY")
    or ""
).strip()
VISION_API_BASE_URL = _ensure_openai_v1(
    os.getenv("VISION_API_BASE_URL")
    or os.getenv("KIMI_BASE_URL")
    or os.getenv("MOONSHOT_BASE_URL")
    or "https://api.moonshot.cn/v1"
)
VISION_MODEL = (
    os.getenv("AGENT_VISION_MODEL")
    or os.getenv("COSIGHT_VISION_MODEL")
    or os.getenv("VISION_MODEL")
    or os.getenv("VISION_MODEL_NAME")
    or "kimi-k2.6"
).strip()

# 文生图（整理讲义配图 / 显式生成图片）：千问 qwen-image-3.0
IMAGE_GEN_API_KEY = (
    os.getenv("IMAGE_GEN_API_KEY")
    or QWEN_API_KEY
    or os.getenv("DASHSCOPE_API_KEY")
    or ""
).strip()
IMAGE_GEN_BASE_URL = _ensure_openai_v1(
    os.getenv("IMAGE_GEN_BASE_URL")
    or QWEN_BASE_URL
    or "https://maas.qianwenaiapi.com/compatible-mode/v1"
)
IMAGE_GEN_MODEL = (
    os.getenv("IMAGE_GEN_MODEL") or os.getenv("QWEN_IMAGE_MODEL") or "qwen-image-3.0"
).strip()
IMAGE_GEN_SIZE = (os.getenv("IMAGE_GEN_SIZE") or "1328x1328").strip()
# 知识整理默认配图张数；0=关闭
ORGANIZE_ILLUSTRATE_MAX = int(os.getenv("ORGANIZE_ILLUSTRATE_MAX", "3"))

# 知识库检索：hybrid_local 默认开启；AGENT_KB_VECTOR=1 时尝试本地 Chroma 向量通道
KB_SEARCH_MODE = (os.getenv("AGENT_KB_SEARCH_MODE") or "hybrid_local").strip()
KB_VECTOR_ENABLED = (os.getenv("AGENT_KB_VECTOR") or "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# 对话智能体是否注入知识库检索（默认开：概念/算法问答优先检索课程知识库；专栏浏览不受此开关影响）
KB_CHAT_ENABLED = (os.getenv("AGENT_KB_CHAT") or "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
KB_INDEX_TTL = float(os.getenv("AGENT_KB_INDEX_TTL", "120"))
# 每日每信源新入库上限（控量）；分类型可覆盖
KB_DAILY_QUOTA_PER_SOURCE = int(os.getenv("AGENT_KB_DAILY_QUOTA_PER_SOURCE", "3"))
KB_DAILY_QUOTA_PAPERS = int(os.getenv("AGENT_KB_DAILY_QUOTA_PAPERS", "4"))
KB_DAILY_QUOTA_BLOGS = int(os.getenv("AGENT_KB_DAILY_QUOTA_BLOGS", "3"))
KB_DAILY_QUOTA_GITHUB = int(os.getenv("AGENT_KB_DAILY_QUOTA_GITHUB", "3"))
KB_DAILY_QUOTA_ARTICLES = int(os.getenv("AGENT_KB_DAILY_QUOTA_ARTICLES", "3"))
# thin 摘要不参与检索；超过 N 天降权
KB_EXCLUDE_THIN = (os.getenv("AGENT_KB_EXCLUDE_THIN") or "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
KB_STALE_DAYS = int(os.getenv("AGENT_KB_STALE_DAYS", "90"))
KB_MIN_SCORE_RATIO = float(os.getenv("AGENT_KB_MIN_SCORE_RATIO", "0.55"))
# 项目跟踪 / 动态前沿各分栏最大保留页数；超出按点击+时间评分淘汰旧稿
WIKI_SECTION_CAP = int(os.getenv("AGENT_WIKI_SECTION_CAP", "520"))

_bin_ffmpeg = ROOT / "bin" / "ffmpeg.exe"
FFMPEG_PATH = os.getenv("FFMPEG_PATH") or (
    str(_bin_ffmpeg) if _bin_ffmpeg.is_file() else "ffmpeg"
)

# 兼容旧变量名：指向本 Agent 根目录，不再引用 sibling 项目
TRANSVSVERTER_ROOT = ROOT

# —— 文档引擎分层双栈（方案 B）——
# auto：难任务优先 Aspose（须有正式许可证），否则回退 python-docx
# python_docx：强制开源路径；aspose：强制商业路径（未安装则报错）
DOC_ENGINE = (os.getenv("DOC_ENGINE") or "auto").strip().lower()
ASPOSE_WORDS_LICENSE = (
    os.getenv("ASPOSE_WORDS_LICENSE") or os.getenv("ASPOSE_LICENSE") or ""
).strip()
# 无许可证时是否仍允许评估版 Aspose（**产出的 .docx 会带水印**）。
#
# 默认 1 = 允许。口径（用户 2026-10-08 确认）：智能体**执行达标**（任务成功、
# 槽位正确填写、PDF 模板也能交付）是第一标准，输出文档带 Aspose 评估水印
# 可以接受。Aspose 的槽位识别/格式保真远强于开源 python-docx（后者实测简单
# 素材也会零写入失败），PDF 模板更只有 Aspose 一条路 —— 为去水印牺牲执行
# 成功率是本末倒置。
# 设 0 = 显式拒绝水印：docx 合并/填表回退 python-docx（干净但识别弱），
# PDF 模板因无替代路径会直接报错。
ASPOSE_ALLOW_EVAL = (os.getenv("ASPOSE_ALLOW_EVAL") or "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

# —— docx→PDF 后端 ——
# auto：有 Aspose 正式许可证用 Aspose（保真度最高）；否则用 LibreOffice（开源无水印）；
#       两者都没有才退回 Aspose 评估版（PDF 带水印）
# aspose | libreoffice：强制指定；none：禁用 PDF 导出
DOC_PDF_BACKEND = (os.getenv("DOC_PDF_BACKEND") or "auto").strip().lower()
# LibreOffice 可执行文件；留空则自动探测 soffice / libreoffice
LIBREOFFICE_BIN = (os.getenv("LIBREOFFICE_BIN") or "").strip()
# 单次 LibreOffice 转换超时（秒）
DOC_PDF_TIMEOUT = int(os.getenv("DOC_PDF_TIMEOUT") or "180")

# —— Co-Sight 双模式（运行时内置 vendor/cosight，正式 Python import）——
# 默认 single；设为 cosight 则聊天默认走多智能体
AGENT_DEFAULT_MODE = (os.getenv("AGENT_DEFAULT_MODE") or "single").strip().lower()
COSIGHT_PLAN_MODEL = (os.getenv("COSIGHT_PLAN_MODEL") or "").strip()
COSIGHT_ACT_MODEL = (os.getenv("COSIGHT_ACT_MODEL") or "").strip()
COSIGHT_TOOL_MODEL = (os.getenv("COSIGHT_TOOL_MODEL") or "").strip()
COSIGHT_VISION_MODEL = (os.getenv("COSIGHT_VISION_MODEL") or VISION_MODEL or "").strip()
COSIGHT_MAX_TOKENS = int(os.getenv("COSIGHT_MAX_TOKENS") or "16384")

# —— 社区 Feed（一期：热度 × 偏好 × 多样性）——
COMMUNITY_HOT_G = float(os.getenv("COMMUNITY_HOT_G") or "1.35")
COMMUNITY_HOT_W_LIKE = float(os.getenv("COMMUNITY_HOT_W_LIKE") or "4")
COMMUNITY_HOT_W_REPLY = float(os.getenv("COMMUNITY_HOT_W_REPLY") or "2")
COMMUNITY_HOT_W_VIEW = float(os.getenv("COMMUNITY_HOT_W_VIEW") or "0.5")
COMMUNITY_HOT_W_PROJECT = float(os.getenv("COMMUNITY_HOT_W_PROJECT") or "3")
COMMUNITY_PREF_WEIGHT = float(os.getenv("COMMUNITY_PREF_WEIGHT") or "0.45")
COMMUNITY_RECALL_POOL = int(os.getenv("COMMUNITY_RECALL_POOL") or "100")
COMMUNITY_AUTHOR_GAP = int(os.getenv("COMMUNITY_AUTHOR_GAP") or "2")
COMMUNITY_CATEGORY_STREAK = int(os.getenv("COMMUNITY_CATEGORY_STREAK") or "2")
COMMUNITY_IMPRESSION_HOURS = int(os.getenv("COMMUNITY_IMPRESSION_HOURS") or "24")
# 三期默认走多路召回+特征精排；可设 hot_pref_v1 做 A/B
COMMUNITY_FEED_ALGO = (os.getenv("COMMUNITY_FEED_ALGO") or "recall_rank_v1").strip()
# 二期：举报达阈值自动隐藏；热度批量刷新间隔（分钟）
COMMUNITY_REPORT_HIDE_THRESHOLD = int(os.getenv("COMMUNITY_REPORT_HIDE_THRESHOLD") or "3")
COMMUNITY_HOT_REFRESH_MINUTES = int(os.getenv("COMMUNITY_HOT_REFRESH_MINUTES") or "60")
# 三期：每路召回上限、合并池、精排模型路径（LightGBM txt 或 JSON 权重）
COMMUNITY_RECALL_PER_CHANNEL = int(os.getenv("COMMUNITY_RECALL_PER_CHANNEL") or "80")
COMMUNITY_RECALL_MERGE = int(os.getenv("COMMUNITY_RECALL_MERGE") or "200")
COMMUNITY_RANKER_PATH = (os.getenv("COMMUNITY_RANKER_PATH") or "").strip() or str(
    Path(WORKSPACE) / "models" / "community_ranker.json"
)


# ══════════════════════════════════════════════════════════════════════════
# 创作空间「运行代码」——能力开关（功能未开放，默认全关）
# ══════════════════════════════════════════════════════════════════════════
# 该功能尚在产品开发中，未对外发布。默认关闭时：
#   1) HTTP 接口 POST /api/studio/project/run → 403（FEATURE_DISABLED）
#   2) Agent 工具 run_workspace_command → 直接返回不可用，不执行任何子进程
#   3) /api/meta 下发 studio_code_run_enabled=False，前端自动隐藏「运行」入口
#
# 上线时在 .env 中显式打开：
#   STUDIO_CODE_RUN_ENABLED=1
#
# 注意：出于公网多租户安全，即便开启运行能力，也默认禁止**包管理器联网拉取
# 第三方代码**（npx/npm/pip/uv 等），因为 `npx --yes <任意包>` 等价于远程 RCE。
# 确需安装依赖的场景（内部可信环境）再单独打开：
#   STUDIO_ALLOW_PKG_MANAGER=1
def _env_bool(name: str, default: str = "0") -> bool:
    return (os.getenv(name) or default).strip().lower() in ("1", "true", "yes", "on")


STUDIO_CODE_RUN_ENABLED = _env_bool("STUDIO_CODE_RUN_ENABLED", "0")
STUDIO_ALLOW_PKG_MANAGER = _env_bool("STUDIO_ALLOW_PKG_MANAGER", "0")

# ────────────────────────────────────────────────────────────────────────
# 执行沙箱（bwrap）
#
# 被执行的主体是**人工智能体生成的代码**，且它可能刚读过用户上传的文件或检索过的
# 网页（prompt injection 面比单智能体大得多），所以不能只靠命令白名单，必须做隔离。
# 三层收紧：文件系统（只读根 + 仅项目目录可写）、网络（默认全断）、环境变量（白名单）。
#
#   STUDIO_SANDBOX          1=自动探测 bwrap 并启用（默认）；0=强制关闭沙箱
#   STUDIO_SANDBOX_NET      1=放行网络（默认 0，出网全断）
#   STUDIO_SANDBOX_MEM_MB   地址空间上限，默认 1024
#   STUDIO_SANDBOX_CPU_SEC  CPU 秒上限，默认 60
#   STUDIO_SANDBOX_NPROC    进程数上限，默认 128
#   STUDIO_SANDBOX_FSIZE_MB 单文件写入上限，默认 256
#   STUDIO_SANDBOX_ENV_ALLOW  子进程可见的环境变量名（逗号分隔，追加到内置集合）
#   STUDIO_SANDBOX_STRICT_NET 1=断网无法落实时直接拒绝执行（默认 1）
#                             ——宁可不跑，也不放一个能出网的子进程出去
#
# 资源限额（CPU/内存/进程数/文件大小）在**子进程内部**用 resource.setrlimit 下发，
# 不依赖 prlimit 是否存在；网络隔离优先用 bwrap 的 --unshare-net，bwrap 缺失时
# 退到 `unshare -n`（需 root），两者都没有且 STRICT_NET=1 时拒绝执行。
# ────────────────────────────────────────────────────────────────────────
STUDIO_SANDBOX = _env_bool("STUDIO_SANDBOX", "1")
STUDIO_SANDBOX_NET = _env_bool("STUDIO_SANDBOX_NET", "0")
STUDIO_SANDBOX_STRICT_NET = _env_bool("STUDIO_SANDBOX_STRICT_NET", "1")


def _env_mb(name: str, default: int, lo: int = 1) -> int:
    try:
        v = int(str(os.getenv(name) or "").strip() or default)
    except ValueError:
        return default
    return max(lo, min(v, 1024 * 64))


STUDIO_SANDBOX_MEM_MB = _env_mb("STUDIO_SANDBOX_MEM_MB", 1024)
STUDIO_SANDBOX_CPU_SEC = _env_mb("STUDIO_SANDBOX_CPU_SEC", 60)
STUDIO_SANDBOX_NPROC = _env_mb("STUDIO_SANDBOX_NPROC", 128)
STUDIO_SANDBOX_FSIZE_MB = _env_mb("STUDIO_SANDBOX_FSIZE_MB", 256)
STUDIO_SANDBOX_ENV_ALLOW = tuple(
    e.strip()
    for e in (os.getenv("STUDIO_SANDBOX_ENV_ALLOW") or "").replace("，", ",").split(",")
    if e.strip()
)


# ══════════════════════════════════════════════════════════════════════
# 安全加固配置（对应验收报告 P0-1 / P0-3 / P0-4 / P0-5）
# ══════════════════════════════════════════════════════════════════════
def parse_size(text: str, default: int = 500 * 1024 * 1024) -> int:
    """把 '500' / '500MB' / '2G' 解析为字节数。纯数字按 MB 处理（兼容 MAX_UPLOAD_MB 语义）。"""
    s = str(text or "").strip().upper().replace(" ", "")
    if not s:
        return default
    mult = 1024 * 1024
    for suf, m in (("TB", 1024 ** 4), ("GB", 1024 ** 3), ("G", 1024 ** 3),
                   ("MB", 1024 ** 2), ("M", 1024 ** 2), ("KB", 1024), ("K", 1024),
                   ("B", 1)):
        if s.endswith(suf):
            mult = m
            s = s[: -len(suf)]
            break
    try:
        return int(float(s) * mult)
    except ValueError:
        return default


# P0-1 上传大小限制（此前 MAX_UPLOAD_MB 被读取但从未使用）
MAX_UPLOAD_BYTES = int(
    os.getenv("AGENT_MAX_UPLOAD_BYTES")
    or parse_size(os.getenv("MAX_UPLOAD_MB") or "500")
)

# P0-3 会话 Cookie 传输安全。纯 HTTP 部署必须保持 0（置 1 会导致无法登录）；
# 一旦接入 HTTPS（Nginx 证书 / 域名反代），务必改为 1。
COOKIE_SECURE = _env_bool("AGENT_COOKIE_SECURE", "0")

# P0-4 安全响应头。HSTS 仅应在 HTTPS 下开启，否则浏览器会强制升级为 https 而打不开。
SECURITY_HEADERS = _env_bool("AGENT_SECURITY_HEADERS", "1")
# CSP 是否启用每请求 nonce（去 unsafe-inline；Vue 运行时模板编译仍需 unsafe-eval）
CSP_NONCE = _env_bool("AGENT_CSP_NONCE", "1")
# CSRF 双 Cookie 提交校验（带会话的 /api/* 写操作）
CSRF_ENABLED = _env_bool("AGENT_CSRF", "1")
HSTS_ENABLED = _env_bool("AGENT_HSTS", "0")
HSTS_MAX_AGE = int(os.getenv("AGENT_HSTS_MAX_AGE") or "31536000")
# 留空则用内置策略（已适配 Google Fonts / jsdelivr CDN / 面试通话摄像头）
CSP_POLICY = (os.getenv("AGENT_CSP") or "").strip()
SERVER_HEADER = (os.getenv("AGENT_SERVER_HEADER") or "").strip()

# P0-5 限流：路径 -> (次数, 窗口秒数)
RATE_LIMIT_ENABLED = _env_bool("AGENT_RATE_LIMIT", "1")
RATE_LIMIT_TRUST_PROXY = _env_bool("AGENT_TRUST_PROXY", "0")


def _rl_rule(env_name: str, default_n: int, default_w: int) -> tuple:
    raw = (os.getenv(env_name) or "").strip()
    if not raw:
        return (default_n, default_w)
    try:
        n, w = raw.split("/")
        return (int(n), int(w))
    except Exception:
        return (default_n, default_w)


RATE_LIMIT_RULES = {
    "/api/auth/login": _rl_rule("AGENT_RL_LOGIN", 10, 60),        # 登录：10 次/分钟/IP
    "/api/auth/send-code": _rl_rule("AGENT_RL_SEND_CODE", 5, 600),  # 发码：5 次/10 分钟/IP
    "/api/auth/register": _rl_rule("AGENT_RL_REGISTER", 5, 600),   # 注册：5 次/10 分钟/IP
}


# ══════════════════════════════════════════════════════════════════════
# 上线基线 / 运营基建配置（验收报告 阶段 1 / 阶段 2）
# ══════════════════════════════════════════════════════════════════════

# —— 限流后端：sqlite（多 worker 精确）| memory（进程内，单 worker 用）——
RATE_LIMIT_BACKEND = (os.getenv("AGENT_RATE_LIMIT_BACKEND") or "sqlite").strip().lower()
RATE_LIMIT_DB = str(WORKSPACE / "rate_limit.db")

# —— 登录失败锁定（账号维度，SQLite 共享）——
LOGIN_GUARD_ENABLED = _env_bool("AGENT_LOGIN_GUARD", "1")
LOGIN_MAX_FAILS = int(os.getenv("AGENT_LOGIN_MAX_FAILS") or "5")
LOGIN_LOCK_SECONDS = int(os.getenv("AGENT_LOGIN_LOCK_SECONDS") or "900")

# —— 请求 ID 追踪 ——
REQUEST_ID_ENABLED = _env_bool("AGENT_REQUEST_ID", "1")

# —— 日志（进程内轮转，作为系统 logrotate 的兜底）——
LOG_LEVEL = (os.getenv("AGENT_LOG_LEVEL") or "INFO").strip().upper()
LOG_FILE = (os.getenv("AGENT_LOG_FILE") or str(ROOT / "logs" / "server.log")).strip()
LOG_MAX_BYTES = parse_size(os.getenv("AGENT_LOG_MAX_BYTES") or "20MB", 20 * 1024 * 1024)
LOG_BACKUP_COUNT = int(os.getenv("AGENT_LOG_BACKUP_COUNT") or "5")

# —— 指标端点 /api/metrics ——
# 需要令牌（Bearer 或 ?token=）访问；留空表示关闭该端点（返回 404）
METRICS_ENABLED = _env_bool("AGENT_METRICS", "1")
METRICS_TOKEN = (os.getenv("AGENT_METRICS_TOKEN") or "").strip()

# —— 管理后台：逗号分隔管理员邮箱（与登录 session 邮箱小写匹配）——
# 请使用独立账号（AGENT_ADMIN_EMAIL），勿与普通业务用户邮箱共用
ADMIN_EMAILS = (os.getenv("AGENT_ADMIN_EMAILS") or "").strip()
ADMIN_BOOTSTRAP_EMAIL = (
    os.getenv("AGENT_ADMIN_EMAIL")
    or os.getenv("AGENT_ADMIN_BOOTSTRAP_EMAIL")
    or "ts_admin@qq.com"
).strip().lower()
ADMIN_BOOTSTRAP_PASSWORD = (
    os.getenv("AGENT_ADMIN_PASSWORD")
    or os.getenv("AGENT_ADMIN_BOOTSTRAP_PASSWORD")
    or ""
).strip()

# —— 健康检查：/api/health 只回 {ok, version}；详情移到需登录的 /api/health/detail ——
HEALTH_DETAIL_PUBLIC = _env_bool("AGENT_HEALTH_DETAIL_PUBLIC", "0")

# —— HTTPS（阶段 0）：置 1 表示部署在 HTTPS 之后（Nginx 反代 + 证书）——
# 由 scripts/enable_https.sh 一键写入，避免手工漏改某一项导致登录异常
HTTPS_MODE = _env_bool("AGENT_HTTPS_MODE", "0")

