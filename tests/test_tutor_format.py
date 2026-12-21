# -*- coding: utf-8 -*-
"""回复正文 Markdown 规范化的回归测试（`vendor/ai_tutor_format.py`）。

这些用例全部来自线上真实反馈（用户截图），不是凭空构造的：

1. **四反引号围栏被拆成两个三反引号围栏**
   模型用 ```` ````` 包住内含 ```` ``` ```` 的示例；旧实现只看「行首是不是 ```」，
   于是把开围栏和闭围栏都当成了普通围栏切换，围栏内的示例文本被吐回正文，
   末尾那行还被前端 linkify 成一个孤立的下载按钮。

2. **裸目录树没有围栏**
   模型经常不写围栏直接画 `├── └──` 的树；前端渲染后层级全丢，
   变成一堆平铺的点线（截图里「7. 存储层次」下面那块就是）。

3. **正文里夹带 downloads 路径**
   路径出现在句子中间会被前端整段替换成下载按钮，正文里凭空多出一个
   「Word 按钮」。

前端的 `cleanTutorMarkdown()` 与这里的实现是同源的孪生逻辑，改一处必须同步另一处。
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vendor.ai_tutor_format import (  # noqa: E402
    _looks_like_tree_root,
    _wrap_bare_blocks,
    normalize_tutor_answer,
)


# ── 1. 围栏按长度配对 ────────────────────────────────────────────────

def test_four_backtick_fence_is_kept_intact():
    """```` 围栏内的 ``` 属于内容，不能把围栏提前收掉。"""
    src = "讲义已生成！\n\n````text\n示例：\n```python\nprint(1)\n```\n````\n"
    out = normalize_tutor_answer(src)
    # 围栏必须只剩一对，且里面的三反引号原样留在内部
    assert out.count("````text") == 1
    assert out.count("```python") == 1
    assert out.rstrip().endswith("````")


def test_fence_inside_fence_not_leaked_to_body():
    """围栏内的示例文本绝不能跑到围栏外面去。"""
    src = "```text\n├── a\n````not-a-close\n└── b\n```\n"
    out = normalize_tutor_answer(src)
    # ````（4 个）比开围栏的 ```（3 个）长，不构成收口，必须仍被算作内容
    lines = out.split("\n")
    assert lines[0].startswith("```")
    assert "````not-a-close" in out


def test_same_length_fence_closes():
    src = "```python\nprint(1)\n```\n后面的正文\n"
    out = normalize_tutor_answer(src)
    assert "后面的正文" in out
    assert out.count("```") == 2, "围栏应恰好成对"


def test_unclosed_fence_does_not_swallow_following_heading():
    """开围栏没闭合时，后续内容仍要保留（不能整段丢掉）。"""
    src = "```text\n树\n├── a\n"
    out = normalize_tutor_answer(src)
    assert "```text" in out and "├── a" in out


# ── 2. 裸目录树自动补围栏 ────────────────────────────────────────────

def test_bare_tree_gets_fenced_with_root():
    """裸目录树要连同上面的根节点名一起包进围栏。"""
    src = "## 7. 存储层次\n\n存储层次\n├── Cache：快、小、贵\n├── 主存：中等\n└── 虚拟存储器：段式、页式\n\n## 8. 下一节\n"
    out = normalize_tutor_answer(src)
    assert "```text" in out
    block = out.split("```text", 1)[1].split("```", 1)[0]
    assert "存储层次" in block, "根节点名要跟树一起进围栏，否则框外孤零零一行"
    assert "├── Cache" in block
    assert "## 8. 下一节" not in block, "后面的标题不能被吞进代码块"


def test_tree_without_root_still_fenced():
    src = "## 标题\n├── a\n└── b\n\n正文\n"
    out = normalize_tutor_answer(src)
    assert "```text" in out
    assert "正文" in out.split("```", 2)[-1]


def test_orphan_lang_label_becomes_fence_not_content():
    """模型丢了围栏只剩一行 `text` 时，它要变成围栏语言，而不是围栏第一行内容。

    线上真实形态（截图顶部）：
        text
        取指令
        └── 结果写回
    """
    src = "## 6. 指令周期\n\ntext\n取指令\n└── 结果写回\n\n## 7. 下一节\n"
    out = normalize_tutor_answer(src)
    assert "```text" in out, "孤儿标签应被提升成围栏语言"
    block = out.split("```text", 1)[1].split("```", 1)[0]
    # 围栏首行不能又是那个 `text`（它已经当语言用掉了）
    assert block.strip().split("\n")[0].strip() != "text", f"伪标签残留在内容里：{block!r}"
    assert "取指令" in block and "└── 结果写回" in block


def test_bare_indented_code_gets_fenced():
    """纯缩进的代码块也要补围栏，否则前端会当成普通段落。"""
    src = "示例：\n\n    def f(x):\n        return x + 1\n    print(f(1))\n\n结束\n"
    out = normalize_tutor_answer(src)
    assert "```text" in out
    assert "def f(x):" in out


def test_bare_python_with_orphan_lang_gets_fenced():
    """模型漏围栏只剩 `python` + import/赋值时，应升格成 ```python，且不吞中文标题。"""
    src = (
        "六、完整案例\n"
        "python\n"
        "import torch\n"
        "import torch.nn as nn\n"
        "transform = transforms.Compose([\n"
        "    transforms.Resize(256),\n"
        "])\n"
        "train_ds = datasets.ImageFolder('data/train', transform=transform)\n"
        "\n结束\n"
    )
    out = normalize_tutor_answer(src)
    assert out.startswith("六、完整案例")
    assert "```python" in out
    block = out.split("```python", 1)[1].split("```", 1)[0]
    assert "六、完整案例" not in block
    assert block.lstrip().startswith("import torch")
    assert "transforms.Compose" in block
    assert "train_ds" in block
    assert "结束" in out.split("```")[-1]


@pytest.mark.parametrize(
    "src",
    [
        "- 第一项\n- 第二项\n- 第三项\n",              # 普通列表
        "1. 步骤一\n   - 子项\n   - 子项\n2. 步骤二\n",  # 嵌套列表
        "| a | b |\n| --- | --- |\n| 1 | 2 |\n",        # 表格
        "> 引用一段话\n> 继续引用\n",                    # 引用
    ],
)
def test_markdown_structures_are_not_turned_into_code(src):
    """列表 / 表格 / 引用不能被误判成代码块包起来。"""
    out = normalize_tutor_answer(src)
    assert "```" not in out, f"误伤：{src!r} → {out!r}"


def test_long_paragraph_before_tree_not_swallowed():
    """树前面若是正常长句，不能把它一起吞进代码块。"""
    long_text = "这是一段很长的正文说明，讲了存储层次的总体设计思路和取舍考量。"
    assert not _looks_like_tree_root(long_text)
    src = f"## 标题\n\n{long_text}\n├── a\n└── b\n"
    out = normalize_tutor_answer(src)
    block = out.split("```text", 1)[1].split("```", 1)[0]
    assert long_text not in block, "长句不该被吞进围栏"
    assert "├── a" in block


def test_short_noun_root_is_accepted():
    assert _looks_like_tree_root("项目结构")
    assert _looks_like_tree_root("存储层次")
    # 带标点的短句不算根节点名
    assert not _looks_like_tree_root("结构如下：")
    assert not _looks_like_tree_root("- 列表项")
    assert not _looks_like_tree_root("#### 标题")


# ── 3. 正文里夹带的 downloads 路径必须收敛 ───────────────────────────

def test_canonical_download_line_is_untouched():
    src = (
        "讲义已生成！\n\n- 输出文件：`x.docx`\n"
        "- [x.docx](/api/download/x.docx)\n"
    )
    out = normalize_tutor_answer(src)
    assert out.count("- [x.docx](/api/download/x.docx)") == 1
    assert "- 输出文件：`x.docx`" in out


@pytest.mark.parametrize(
    "src,filename",
    [
        ("已生成讲义，请从 workspace/downloads/讲义.docx 下载。\n", "讲义.docx"),
        ("结果见 `workspace/downloads/report.md`。\n", "report.md"),
        ("见 /boot/SGY/ToolStack/workspace/downloads/b.docx 谢谢\n", "b.docx"),
        ("文件在 D:/boot/workspace/downloads/a.pdf 里\n", "a.pdf"),
    ],
)
def test_bare_download_path_becomes_canonical_entry(src, filename):
    """正文夹带的路径要被摘出来，改成可点文件链——不暴露 workspace 路径。"""
    from urllib.parse import quote

    out = normalize_tutor_answer(src)
    assert f"- [{filename}](/api/download/{quote(filename)})" in out
    assert "workspace/downloads/" not in out


def test_bare_path_removed_from_middle_of_sentence():
    """原文里的路径必须从句子中摘掉，否则前端会把它整段替换成按钮。"""
    out = normalize_tutor_answer("已生成讲义，请从 workspace/downloads/a.docx 下载。\n")
    assert "workspace/downloads/a.docx" not in out
    assert "已生成讲义" in out and "下载" in out
    assert "- [a.docx](/api/download/a.docx)" in out


def test_no_duplicate_when_model_already_gave_canonical_line():
    src = (
        "见 workspace/downloads/a.docx 下载\n\n"
        "- [a.docx](/api/download/a.docx)\n"
    )
    out = normalize_tutor_answer(src)
    assert out.count("/api/download/a.docx") == 1, "同名条目不能重复出现"
    assert "workspace/downloads/" not in out


def test_multiple_files_each_get_entry():
    out = normalize_tutor_answer("产物：workspace/downloads/a.docx 与 workspace/downloads/b.md\n")
    assert "- [a.docx](/api/download/a.docx)" in out
    assert "- [b.md](/api/download/b.md)" in out


def test_plain_text_without_paths_is_unchanged():
    src = "这是普通正文，没有路径。\n第二行。\n"
    assert normalize_tutor_answer(src) == "这是普通正文，没有路径。\n第二行。"


# ── 4. 与前端孪生逻辑保持同源 ────────────────────────────────────────

def test_frontend_twin_uses_fence_length_matching():
    """前端 cleanTutorMarkdown 必须也按围栏长度配对，否则两边行为不一致。"""
    html = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    assert "fenceTick" in html, "前端缺少围栏长度记录变量"
    assert "info.tick >= fenceTick" in html, "前端未按围栏长度判断收口"


def test_frontend_twin_also_handles_tilde_fences():
    html = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    assert "~{3,}" in html, "前端应同时支持 ~~~ 围栏"


def test_frontend_twin_has_tree_fence_wrapper():
    """前端的裸目录树补围栏逻辑也要在，否则刷新前后行数不一致。"""
    html = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    assert "wrapBareBlocks" in html, "前端缺少裸块补围栏"
    assert "MD_TREE_CHARS" in html, "前端缺少目录树字符集"
    # 树块起点回溯（`取指令` → `译码` → `└── ...`）必须也在
    assert "_mdBlockStartsAt" in html and "depth >= 2" in html, "前端缺少树块起点回溯"


def test_frontend_twin_demotes_bare_download_paths():
    html = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    assert "demoteBareDownloadPaths" in html, "前端缺少裸下载路径收敛"
    # 必须挂在 renderMarkdown 链路里，且要在 marked.parse 之前
    body = html.split("function renderMarkdown", 1)[1].split("function ", 1)[0]
    assert "demoteBareDownloadPaths" in body
    assert body.index("demoteBareDownloadPaths") < body.index("marked.parse"), \
        "收敛必须发生在 marked 渲染之前（它改的是 Markdown 源，不是 HTML）"


def test_tree_root_ahead_of_storage_section():
    """截图里那一节的真实形态：根节点 + 说明行 + 树。"""
    src = "## 6. 指令周期\n\ntext\n取指令\n译码并读寄存器\n└── 结果写回\n"
    out = normalize_tutor_answer(src)
    block = out.split("```text", 1)[1].split("```", 1)[0]
    assert "取指令" in block, "根节点名必须进围栏，不能被甩在外面"
    assert "译码并读寄存器" in block


def test_all_leading_root_lines_enter_fence():
    """树块前缀有多行时，整段都要进围栏——不能只保住紧挨着树的最后一行。

    早期实现的起点取的是「最后一次」满足条件的位置，于是
    `存储层次` / `Cache 层说明` 两行里只有后者进围栏，前者被甩在框外。
    """
    src = "## 7. 存储层次\n\n存储层次\nCache 层说明\n├── Cache\n└── 主存\n"
    out = normalize_tutor_answer(src)
    block = out.split("```text", 1)[1].split("```", 1)[0]
    assert "存储层次" in block, "第一个根节点行被甩在框外了"
    assert "Cache 层说明" in block
    assert "├── Cache" in block and "└── 主存" in block


# ── 5. 前后端孪生实现必须逐字符同源 ──────────────────────────────────

# 这几段覆盖了全部分支：裸树 / 带根节点 / 孤儿语言标签 / 缩进代码 /
# 正常正文。两边输出必须完全一致，否则刷新前后（本地缓存 vs 服务端重放）
# 渲染结果会对不上。
_TWIN_CASES = [
    "└── b",
    "存储层次\n├── Cache\n└── 主存",
    "存储层次\nCache 层说明\n├── Cache\n└── 主存",
    "text\n取指令\n译码并读寄存器\n└── 结果写回",
    "    def f(x):\n        return x + 1\n    print(f(1))",
    "## 标题\n├── a\n└── b\n\n正文\n",
    "- 第一项\n- 第二项\n1. 步骤一\n> 引用\n",
]


def _run_js_twin(cases: list) -> list:
    """把 index.html 里的孪生函数原样抽出来，用 node 真跑一遍。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node，跳过前后端孪生比对")

    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")

    def slice_between(a: str, b: str) -> str:
        i, j = html.index(a), html.index(b)
        assert i < j, f"index.html 结构变了，找不到 {a!r} … {b!r}"
        return html[i:j]

    # 两段源码互不依赖，拼起来即可：补围栏相关 + 下载路径收敛
    twin = slice_between("const MD_TREE_CHARS", "marked.use(") + \
        slice_between("const BARE_DL_RE", "function linkifyDownloadPaths")

    script = (
        twin
        + "\nconst CASES = " + json.dumps(cases, ensure_ascii=False) + ";\n"
        + "const OUT = CASES.map(c => ({\n"
        + "  wrap: wrapBareBlocks(c),\n"
        + "  clean: cleanTutorMarkdown(c),\n"
        + "  full: demoteBareDownloadPaths(cleanTutorMarkdown(c)),\n"
        + "}));\n"
        + "process.stdout.write(JSON.stringify(OUT));\n"
    )
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "twin.js"
        path.write_text(script, encoding="utf-8")
        proc = subprocess.run(
            [node, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=120
        )
    if proc.returncode != 0:
        pytest.fail(f"前端孪生函数执行失败：{proc.stderr}")
    return json.loads(proc.stdout or "[]")


def test_frontend_twin_wrap_bare_blocks_matches_python():
    """单独比对「补围栏」这一步。"""
    got = _run_js_twin(_TWIN_CASES)
    for case, row in zip(_TWIN_CASES, got):
        py_out = _wrap_bare_blocks(case)
        assert row["wrap"] == py_out, f"补围栏漂移：{case!r}\nJS: {row['wrap']!r}\nPY: {py_out!r}"


def test_frontend_twin_clean_matches_python():
    """整条链路比对：cleanTutorMarkdown ↔ normalize_tutor_answer（无下载路径时）。"""
    got = _run_js_twin(_TWIN_CASES)
    for case, row in zip(_TWIN_CASES, got):
        py_out = normalize_tutor_answer(case)
        assert row["clean"] == py_out, f"整链漂移：{case!r}\nJS: {row['clean']!r}\nPY: {py_out!r}"


def test_frontend_twin_download_demote_matches_python():
    """含下载路径的场景：JS 的 demote∘clean 必须等于 Python 的 normalize。"""
    cases = [
        "已生成讲义，请从 workspace/downloads/讲义.docx 下载。\n",
        "结果见 `workspace/downloads/report.md`。\n",
        "见 /boot/SGY/ToolStack/workspace/downloads/b.docx 谢谢\n",
        "文件在 D:/boot/workspace/downloads/a.pdf 里\n",
        "产物：workspace/downloads/a.docx 与 workspace/downloads/b.md\n",
        "讲义已生成！\n\n- 输出文件：`x.docx`\n- [x.docx](/api/download/x.docx)\n",
    ]
    got = _run_js_twin(cases)
    for case, row in zip(cases, got):
        py_out = normalize_tutor_answer(case)
        assert row["full"] == py_out, f"下载收敛漂移：{case!r}\nJS: {row['full']!r}\nPY: {py_out!r}"


def test_normalize_is_idempotent():
    """规范化必须幂等：同一段文本反复跑不能二次破坏。"""
    samples = [
        "讲义已生成！\n\n- [x.docx](/api/download/x.docx)\n",
        "## 7. 存储层次\n\n存储层次\n├── Cache\n└── 主存\n",
        "```python\nprint(1)\n```\n\n正文\n",
        "- a\n- b\n- c\n",
    ]
    for s in samples:
        once = normalize_tutor_answer(s)
        assert normalize_tutor_answer(once) == once, f"不幂等：{s!r}"
