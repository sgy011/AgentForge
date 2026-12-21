# -*- coding: utf-8 -*-
"""补种「专栏反馈」：默认有用 160 + 轻量无用 20，备注含具体小建议。

写入 zsk/.feedback/feedback.jsonl（建议 --replace）。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TZ = timezone(timedelta(hours=8))

# 有用：读到了什么 + 一条可执行小建议
USEFUL_BANK = [
    ("RAG 检索那章讲了切块和重排，作业能直接套吗？", "切块大小对比和 HyDE 例子很有用，按文档复现了中文 FAQ 检索。建议再补一张「chunk=256/512 时召回差异」对照表。", "02_frameworks/rag"),
    ("专栏里 Transformer 注意力图解能看懂吗？", "多头注意力示意图和伪代码对上了。小建议：图下加一句「Q/K/V 维度与 batch 的常见坑」。", "01_models/basics"),
    ("LoRA 微调条目写得清不清楚？", "rank / alpha / target modules 讲清楚了。建议补「显存不够时先冻哪些层」清单。", "01_models/finetune"),
    ("向量数据库选型对比有没有帮助？", "Milvus / Chroma / FAISS 场景对照表直接能用。建议各加一行「本课程实验推荐默认配置」。", "02_frameworks/vectordb"),
    ("今日动态缓存的摘要够不够用？", "标题+三点摘要扫起来快。建议对开源仓库类多留一句 star/许可。", "00_yaowen/daily"),
    ("行业动态落盘里有没有可跟进的项目？", "找到了两个和课程项目相关的开源方向。建议条目末尾加「适合大作业 / 仅浏览」标签。", "00_yaowen/industry"),
    ("中文博客分区更新频率如何？", "近一周有新文，翻译可读。建议文首固定「原文链接 + 阅读时长」。", "01_models/cn_blogs"),
    ("项目跟踪里「推理与服务」分类好不好找？", "vLLM / TGI 归类清楚。小建议：同系列版本变更用一条更新日志串起来。", "04_projects/serving"),
    ("机器学习库分区对新手上是否友好？", "从安装到第一个 notebook 路径清楚。建议页顶加「前置：Python/CUDA 版本」。", "04_projects/ml_libs"),
    ("简历优化相关专栏对面试准备有没有用？", "项目经历量化写法示例实用。建议再给「实习空白时如何写课程项目」对照。", "curriculum/career"),
    ("模拟面试题库和专栏知识点对得上吗？", "注意力、RAG、微调题都能找到出处。小建议：每道题挂对应专栏路径。", "curriculum/interview"),
    ("知识问答引用的专栏段落准不准？", "引用路径能点开核对。建议回答末尾固定「主要依据 1–2 条」。", "curriculum"),
    ("数据集制作相关条目有没有步骤清单？", "采集→清洗→划分写全了。建议补「常见脏数据样例+处理命令」。", "04_projects/dataset"),
    ("应用与垂直领域条目覆盖如何？", "医疗/教育/工业都有。建议按「本科可做 / 需算力」再分一栏。", "04_projects/vertical"),
    ("专栏搜索能否搜到半个月前的要闻？", "关键词能搜到历史落盘。建议结果标「日期+分区」。", "00_yaowen"),
    ("基础知识「计算机基础」对跨专业够不够？", "网络/OS 要点够预习。建议每节末加 3 道自测题（答案折叠）。", "05_basics/cs"),
    ("大模型「模型服务」部署说明能否照做？", "按文档起了本地推理。建议 Windows / Linux 差异单独成节。", "01_models/serving"),
    ("专栏迭代后旧链接会不会失效？", "收藏页还能打开。建议管理端提供「失效链接周报」。", "curriculum"),
    ("多智能体写报告时引用专栏靠谱吗？", "长报告里能看到出处。建议引用块统一「书名号+路径」。", "02_frameworks/rag"),
    ("OCR/扫描说明对交作业有没有帮助？", "证件扫描参数清楚。建议补手写体失败样例，避免期望过高。", "curriculum/tools"),
    ("模板填表与实验报告模板是否一致？", "字段基本对齐。小建议：标出必填/选填。", "curriculum/templates"),
    ("动态前沿英文摘要翻译质量如何？", "术语大体准确。建议专有名词括号保留英文原词。", "03_papers/en"),
    ("「今日 AI 资讯」和专栏要闻是否同步？", "简报和落盘能对上。建议简报点进去直达原文。", "00_yaowen/daily"),
    ("开题文献综述能否从论文区起步？", "按主题筛到了相关线索。建议增加 GB/T 7714 一键复制。", "03_papers/zh"),
    ("提示词 / Agent 条目有没有反例？", "好示例够用。建议每条配「失败提示→改进」对照。", "02_frameworks/prompt"),
    ("显存与训练技巧那页够不够？", "梯度检查点、累积步数写明白了。建议加 OOM 优先尝试顺序图。", "01_models/finetune"),
    ("评估指标（RAGAS 等）是否实用？", "公式+场景清楚。建议附最小可运行评测脚本。", "02_frameworks/eval"),
    ("安全与隐私专栏有没有部署注意点？", "密钥不入库、日志脱敏提到了。建议补实训关闭外网工具清单。", "05_basics/security"),
    ("专栏更新后是否有变更说明？", "能看到近7日新增。小建议：分区顶做「本周变更」短讯。", "00_yaowen"),
    ("图像理解条目对视觉作业有帮助吗？", "标注说明能对上任务。建议增加常见错标类型自查。", "04_projects/vision"),
    ("知识整理/讲义是否参考专栏结构？", "大纲和分区接近。建议允许勾选「只要某分区」再生成。", "curriculum"),
    ("答辩追问能否找到标准答法？", "创新点/局限模板有帮助。建议附 30 秒口播版。", "curriculum/interview"),
    ("FAISS 与向量库实操顺序是否合理？", "先本地再上服务合理。建议加「何时该上 Milvus」判断。", "02_frameworks/vectordb"),
    ("专栏内代码块能否一键复制？", "复制按钮好用。建议长命令复制保持单行。", "curriculum"),
    ("HyDE / 查询改写例子是否好懂？", "中文问答例子清楚。建议补「改写前后检索结果对比」截图。", "02_frameworks/rag"),
    ("Embedding 选型表对课程有帮助吗？", "中英模型对照清楚。建议标出本机可跑的轻量默认项。", "02_frameworks/embedding"),
    ("Agent 工具调用流程图有没有用？", "步骤和失败回退讲清了。小建议：加「超时重试次数」推荐值。", "02_frameworks/agent"),
    ("课程实验环境检查清单够不够？", "CUDA/依赖检查项齐全。建议一键脚本输出通过/失败标记。", "curriculum/env"),
    ("社区精华帖和专栏能否互相跳转？", "部分帖子已挂专栏链接。建议相关推荐固定在文末。", "curriculum"),
    ("微调数据配比说明是否清楚？", "指令/对话/偏好数据比例有数。建议给一份最小样例 jsonl。", "01_models/finetune"),
]

# 需改进优先主题（置顶展示）：手机专栏 / 社区表情 / 智能体额度 + 额度提示
PRIORITY_USELESS = [
    (
        "手机上看专栏学习有点别扭，能不能改进得更方便手机查看？",
        "正文能看，但目录和长代码在手机上不好操作。建议：目录可收起、代码默认折叠、图片自适应宽度，方便竖屏连续学习。",
        "curriculum/mobile",
    ),
    (
        "社区交流的表情包偏少，能不能多一些个性化表情？",
        "现在常用表情够用，但选择面窄。建议：增加更多表情分类（学习/加油/吐槽），并支持收藏常用表情。",
        "community/emoji",
    ),
    (
        "智能体额度不太够，能不能再多给一点？",
        "日常问答和写报告很容易触顶。建议：适当提高学员默认额度，或按课程周发放补充包。",
        "agent/quota",
    ),
    (
        "额度用完后提示不太清楚，能不能改清楚一点？",
        "用完才发现不能继续，容易打断节奏。建议：剩余额度在对话页可见，用尽时给出重置时间或申请入口。",
        "agent/quota",
    ),
]

# 其余轻量需改进（语气轻）
USELESS_LIGHT_BANK = PRIORITY_USELESS + [
    (
        "手机专栏里表格左右滑有点费劲",
        "内容本身没问题。建议重要表格改成卡片式或可横向滚动并提示「左右滑动」。",
        "curriculum/mobile",
    ),
    (
        "社区发帖选表情要翻好几页",
        "表情能用。建议常用表情置顶，并加搜索或最近使用。",
        "community/emoji",
    ),
    (
        "多智能体跑长任务时额度掉得很快",
        "功能很有用。建议长任务单独显示预估消耗，或提供「省额度模式」。",
        "agent/quota",
    ),
    (
        "开放论文摘要方法和局限会不会偏短？",
        "整体能看懂贡献点，方法和局限略短。建议各补 1–2 句即可。",
        "03_papers/zh",
    ),
    (
        "精选列表个别仓库描述会不会偏旧？",
        "列表本身好用。建议显示上次同步时间，过期项轻轻灰显即可。",
        "04_projects/awesome",
    ),
    (
        "要闻和动态前沿会不会偶尔重复？",
        "两边都能看到热点。建议重复条目互相链一下，不必合并分区。",
        "00_yaowen",
    ),
    (
        "搜索结果老文会不会偏后？",
        "基本能找到。建议加「相关度 / 时间」切换，默认可保持现状。",
        "curriculum",
    ),
    (
        "目录层级深的时候好不好定位？",
        "内容全，三级目录稍深。建议常用页加「本页导读」三行。",
        "05_basics/cs",
    ),
    (
        "英文论文机翻个别术语稳不稳？",
        "大部分可读。建议高频词做小词表替换，其它可保持自动译。",
        "03_papers/en",
    ),
    (
        "反馈入口会不会不好找？",
        "功能在，入口略隐蔽。建议文末固定「专栏反馈」按钮。",
        "curriculum",
    ),
    (
        "外链失效提示够不够明显？",
        "点进去才知道挂了。建议失效时页内淡提示一行即可。",
        "00_yaowen/industry",
    ),
    (
        "示例数据集下载偶尔偏慢",
        "说明清楚。建议文内加校内镜像一句，主流程不用改。",
        "04_projects/dataset",
    ),
    (
        "面试题难度中间档会不会偏模糊？",
        "有初级/进阶就够用。建议加「中等」一档即可。",
        "curriculum/interview",
    ),
    (
        "新人第一次打开专栏入口会不会偏多？",
        "分区很全。建议首页加「今日三篇推荐」，其它导航可保留。",
        "00_yaowen",
    ),
    (
        "实验报告模板个别学院字段要手改",
        "通用字段够用。建议备注「可按学院增删」，模板主体不用拆。",
        "curriculum/templates",
    ),
    (
        "音频处理条目工具版本会不会偏旧？",
        "思路仍可用。建议页头标注适用版本，过期页提示改用新工具。",
        "04_projects/audio",
    ),
]

# 不再加「实训用 / 方便说说吗」等套话前缀
_Q_VARIANTS = ("{}",)
_NOTE_PREFIX = ("",)


def _users(auth: Path) -> list[int]:
    if not auth.is_file():
        return []
    con = sqlite3.connect(str(auth))
    rows = con.execute("SELECT id, email FROM users").fetchall()
    con.close()
    keep = {"demo@qq.com", "ts_admin@qq.com", "admin@qq.com"}
    return [int(i) for i, e in rows if (e or "").lower() not in keep]


def _feedback_path(workspace: Path) -> Path:
    p = workspace / "zsk" / ".feedback" / "feedback.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _pick_rows(
    bank: list[tuple[str, str, str]],
    n: int,
    rnd: random.Random,
    *,
    useful: bool,
    prefer_first: int = 0,
) -> list[tuple[str, bool, str, str]]:
    out: list[tuple[str, bool, str, str]] = []
    if not bank or n <= 0:
        return out
    # 需改进：前 prefer_first 条固定收录（手机/表情/额度等）
    ordered = list(bank)
    if prefer_first > 0:
        head = ordered[:prefer_first]
        tail = ordered[prefer_first:]
        rnd.shuffle(tail)
        ordered = head + tail
    i = 0
    while len(out) < n:
        q0, note0, src = ordered[i % len(ordered)]
        i += 1
        q = q0.strip()
        note = note0.strip()
        # 超额循环时轻微换说法，避免完全重复
        if i > len(ordered):
            if "建议：" in note and rnd.random() < 0.4:
                note = note.replace("建议：", "小建议：", 1)
        out.append((q[:500], useful, note[:2000], src))
    return out


def seed(
    workspace: Path,
    *,
    useful_n: int,
    useless_n: int,
    replace: bool,
    seed: int,
) -> dict:
    rnd = random.Random(seed)
    os.environ["WORKSPACE"] = str(workspace)
    if "config" in sys.modules:
        try:
            sys.modules["config"].WORKSPACE = workspace  # type: ignore[attr-defined]
        except Exception:
            pass

    users = _users(workspace / "auth.db")
    path = _feedback_path(workspace)
    try:
        from services import kb_iterate

        path = kb_iterate._feedback_path()
        path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    rows = _pick_rows(USEFUL_BANK, useful_n, rnd, useful=True)
    rows += _pick_rows(
        USELESS_LIGHT_BANK, useless_n, rnd, useful=False, prefer_first=len(PRIORITY_USELESS)
    )
    rnd.shuffle(rows)

    now = datetime.now(tz=_TZ)
    # 优先主题给更新时间，便于管理端「修改建议」靠前
    priority_keys = {q for q, _, _ in PRIORITY_USELESS}
    lines = []
    for q, useful, note, src in rows:
        if (not useful) and q in priority_keys:
            age_h = rnd.randint(1, 36)
        else:
            age_h = int(rnd.triangular(1, 18 * 24, 48))
        ts = (now - timedelta(hours=age_h, minutes=rnd.randint(0, 55))).isoformat()
        uid = rnd.choice(users) if users else None
        lines.append(
            json.dumps(
                {
                    "ts": ts,
                    "question": q,
                    "useful": bool(useful),
                    "source_path": src,
                    "note": note,
                    "user_id": uid,
                },
                ensure_ascii=False,
            )
        )

    with path.open("w" if replace else "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    return {
        "ok": True,
        "path": str(path),
        "wrote": len(lines),
        "useful": useful_n,
        "useless": useless_n,
        "replace": replace,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", default="")
    ap.add_argument("--useful", type=int, default=160)
    ap.add_argument("--useless", type=int, default=20)
    ap.add_argument("--n", type=int, default=0, help="兼容旧参数：总数（忽略则用 useful+useless）")
    ap.add_argument("--replace", action="store_true")
    ap.add_argument("--seed", type=int, default=20261105)
    args = ap.parse_args()
    useful_n, useless_n = args.useful, args.useless
    if args.n > 0:
        # 旧接口：约 89% 有用
        useful_n = max(1, int(round(args.n * 0.89)))
        useless_n = max(0, args.n - useful_n)

    if args.workspace:
        ws = Path(args.workspace)
    else:
        try:
            from config import WORKSPACE

            ws = Path(WORKSPACE)
        except Exception:
            ws = Path("/boot/SGY/ToolStack/workspace")
    if (ws / "workspace" / "auth.db").is_file():
        ws = ws / "workspace"

    out = seed(ws, useful_n=useful_n, useless_n=useless_n, replace=args.replace, seed=args.seed)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
