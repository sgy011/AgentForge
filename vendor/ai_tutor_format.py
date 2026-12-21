"""云智学习助手：回复展示前的 Markdown 正文规范化。"""
from __future__ import annotations

import re
from typing import NamedTuple, Optional

#: 行首连续反引号或波浪号（≥3），后面跟语言标签与缩进
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")

#: 目录树的枝干字符（├── └── │ 等），也兼容 +--- 的 ASCII 画法
_TREE_CHARS = "├└│─┌┐└┘┬┴┼"
# 不再匹配 \|--+ / \|-+：会把 GFM 表分隔行 |---|---| 误判成 ASCII 树
_TREE_HEAD_RE = re.compile(
    r"^\s*(?:[├└│]\s*[-─]{2,}|[*+]\s*--+|\+-+)"
)

#: 围栏语言标签的合法形态（避免把「``` 这是一句话」当成语言标签）
_LANG_RE = re.compile(r"^[A-Za-z0-9_+#.\-]{0,20}$")

#: 连续这么多行以上有 ≥4 空格缩进，才值得包成代码块（防止误伤普通列表）
_MIN_INDENT_LINES = 3


def _fence_open(line: str):
    """解析围栏行，返回 (字符, 长度, 语言标签) 或 None。"""
    m = _FENCE_RE.match(line)
    if not m:
        return None
    ticks, info = m.group(1), m.group(2)
    if ticks[0] == "`" and "`" in info:
        return None  # CommonMark：反引号开围栏的信息串里不允许再出现反引号
    return ticks[0], len(ticks), info.strip()


def _is_gfm_table_row(line: str) -> bool:
    st = line.strip()
    if not st.startswith("|"):
        return False
    if re.fullmatch(r"\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?", st):
        return True
    return st.count("|") >= 2


def _is_tree_line(line: str) -> bool:
    st = line.strip()
    if not st:
        return False
    if _is_gfm_table_row(line):
        return False
    if _TREE_HEAD_RE.match(line):
        return True
    # 单行也可能只有竖线 / 收尾的 └──
    return st[0] in _TREE_CHARS and len(st) > 1


def _is_md_marker(line: str) -> bool:
    """这一行是不是 Markdown 的结构性标记（列表项 / 引用 / 表格 / 标题 / 有序列表）。

    这类行一律不补围栏：包进代码块反而把语义破坏了。
    """
    st = line.lstrip()
    return st[:1] in ("-", "*", "+", ">", "#", "|") or bool(re.match(r"^\d+[.)]\s", st))


def _looks_like_code_line(line: str) -> bool:
    """无围栏的代码行（import/def/赋值/续行），与前端 `_mdLooksLikeCodeLine` 同源。"""
    st = line.strip()
    if not st:
        return False
    if _is_md_marker(st) or _is_tree_line(line):
        return False
    # 纯中文说明行不算代码
    if re.fullmatch(r"[\u4e00-\u9fff《》「」【】（）——…、，。；：！？\s]+", st):
        return False
    # 多行调用的续行：]) / }, / 缩进参数
    if re.fullmatch(r"[)\]}.,;\\]+", st):
        return True
    if _indent_of(line) >= 2 and re.search(r"[A-Za-z0-9_'\"`.()[\]{}=]", st) and not re.match(
        r"[\u4e00-\u9fff]", st
    ):
        return True
    if re.match(
        r"^(import|from|def|class|return|if|elif|else|for|while|try|except|finally|with|"
        r"async|await|yield|pass|break|continue|raise|assert|global|nonlocal)\b",
        st,
    ):
        return True
    if re.match(
        r"^(const|let|var|function|export|import|package|using|public|private|protected|"
        r"#include|typedef|struct)\b",
        st,
    ):
        return True
    if re.match(
        r"^(model|train_|val_|test_|transform|optimizer|criterion|loader|dataset|net|args)\w*\s*=",
        st,
    ):
        return True
    if re.search(
        r"\w+\s*=\s*(?:transforms\.|datasets\.|DataLoader|models\.|nn\.|optim\.|torch\.)",
        st,
    ):
        return True
    if re.match(r"^[A-Za-z_][\w.]*\s*=\s*.+[(\[{]", st):
        return True
    if re.match(r"^\s*[@#]", line) and re.search(r"[A-Za-z_]", st):
        return True
    return False


def _looks_like_tree_root(line: str) -> bool:
    """上一行像不像目录树的根节点名（如 `存储层次` / `项目结构`）。

    只在它是**很短的名词短语**时才认：带句末标点、带逗号的长句一律不是，
    否则会把树前面那段正常正文一起吞进代码块。
    代码状行（import/赋值）也绝不能当树根，否则会把整段 Python 连同上面的
    中文标题一起吞进围栏。
    """
    st = line.strip()
    if not st or len(st) > 20:
        return False
    if _is_tree_line(line) or _indent_of(line) >= 4:
        return False
    if _is_md_marker(st):
        return False
    if _looks_like_code_line(line):
        return False
    # 单独的语言标签（python/text）不是树根
    if re.fullmatch(r"[A-Za-z0-9_+#.\-]{1,12}", st):
        return False
    if st.endswith(("。", "！", "？", "：", ":", "；", ";", "，", ",")):
        return False
    return True


def _indent_of(line: str) -> int:
    n = 0
    for ch in line:
        if ch == " ":
            n += 1
        elif ch == "\t":
            n += 4
        else:
            break
    return n


class _BareBlock(NamedTuple):
    """一段需要补围栏的裸文本，对应 `lines[start:end]`（含头不含尾）。

    * ``lang``       —— 围栏语言标签，空串时由 `_fence_block` 兜底成 `text`
    * ``drop_first`` —— True 表示 `lines[start]` 是「孤儿语言标签」（模型想写
      代码块但围栏丢了，只剩一行 `text` / `python`），它要升格成围栏的语言标签，
      不能留在围栏内容里
    """

    start: int
    end: int
    lang: str
    drop_first: bool


def _needs_fence(lines: list, i: int) -> Optional[_BareBlock]:
    """判断 lines[i] 起是否是需要补围栏的裸文本块。

    认三类容易看走眼的：
      1. 目录树 / ASCII 树 —— 有 ├── └── 等枝干字符；
      2. 纯缩进代码 —— 连续 ≥3 行有 ≥4 空格缩进，且不是 Markdown 列表/引用；
      3. 无缩进代码状文本 —— orphan `python` + import/def，或连续 ≥3 行代码行。
    这几类不包围栏时，前端渲染出来会丢掉层级、或把代码揉进正文。

    返回 None 表示不用管；否则返回块的**行号区间**。注意起点可能比 i 更靠前：
    孤儿语言标签、以及树前面紧跟的根节点名 / 说明行都要一起圈进围栏，
    否则会出现「正文里孤零零留着个 text、围栏只包住后半截」的观感。
    """
    if i >= len(lines) or not lines[i].strip():
        return None
    if _is_md_marker(lines[i]):
        return None

    body = i          # 块正文的第一行（跳过孤儿标签后）
    orphan_lang = ""

    # 第 1 步：孤儿语言标签。它必须变成围栏的语言标签、而不是内容的一部分。
    if re.fullmatch(r"[A-Za-z0-9_+#.\-]{1,12}", lines[body].strip()):
        if body + 1 < len(lines) and _block_starts_at(lines, body + 1):
            orphan_lang = lines[body].strip()
            body += 1

    # 第 2 步：把树前面紧跟的「根节点名 + 说明行」一起圈进来
    # （`存储层次` / `取指令` / `译码并读寄存器` 都是树的组成部分）。
    #
    # 起点取**第一次**满足条件的位置，不是最后一次——否则多行前缀只保住末尾一行，
    # 前面几行还是会被甩在围栏外面。
    root_start = body
    while (
        body + 1 < len(lines)
        and _looks_like_tree_root(lines[body])
        and not _is_tree_line(lines[body])
        and _indent_of(lines[body]) < 4
        and _block_starts_at(lines, body + 1)
    ):
        body += 1

    if orphan_lang:
        start, drop_first = i, True      # 孤儿标签就在 i，首行是语言、不是内容
    else:
        # 没走第 2 步时 root_start == body，两种情形都能直接用
        start, drop_first = root_start, False

    if body >= len(lines):
        return None

    # 第 3 步：确定块尾。树行 / 缩进 / 代码状行连续读下去。
    has_tree = _is_tree_line(lines[body])
    indent = _indent_of(lines[body])
    codey = _looks_like_code_line(lines[body])
    end = body
    while end < len(lines):
        ln = lines[end]
        st = ln.strip()
        if not st:
            if end + 1 < len(lines) and (
                _looks_like_code_line(lines[end + 1])
                or _is_tree_line(lines[end + 1])
                or _indent_of(lines[end + 1]) >= 4
            ):
                end += 1
                continue
            break
        if _is_tree_line(ln) or _indent_of(ln) >= 4 or _looks_like_code_line(ln):
            end += 1
            continue
        break

    if has_tree:
        return _BareBlock(start, end, orphan_lang or "text", drop_first)
    if indent >= 4 and (end - body) >= _MIN_INDENT_LINES:
        return _BareBlock(start, end, orphan_lang or "text", drop_first)
    # 模型常漏围栏：orphan `python` + import/def…，或连续 ≥3 行代码状文本
    if codey and (end - body) >= (2 if orphan_lang else 3):
        return _BareBlock(start, end, orphan_lang or "python", drop_first)
    return None


def _block_starts_at(lines: list, i: int, _depth: int = 0) -> bool:
    """lines[i] 是不是一个「裸块」的起手行。

    裸块的形态不止一种，必须挨个看：
      * 树行本身（`├── x`）；
      * 缩进代码行；
      * 无缩进代码状行（import/def/赋值）；
      * 树的根节点名（`存储层次`）—— 自身不像树，但下一行是树；
      * 连根节点都还没有、直接就是树的**再下一行**（`取指令` 后面还有一行
        说明文字，然后才是 `└── ...`）。这一层最容易漏，漏了就会出现
        「正文里孤零零留着个 text / 取指令、围栏只包住后半截」的观感。
    """
    if i >= len(lines) or not lines[i].strip():
        return False
    if _is_tree_line(lines[i]) or _indent_of(lines[i]) >= 4 or _looks_like_code_line(lines[i]):
        return True
    if _depth >= 2:
        return False
    # 根节点名 or 再下一行才是树 → 递归看一眼
    return _looks_like_tree_root(lines[i]) and _block_starts_at(lines, i + 1, _depth + 1)


def _fence_block(lines: list, lang: str) -> list:
    """给一段文本补上围栏；语言未知时用 text，避免前端工具栏显示成代码语言。"""
    label = lang if _LANG_RE.match(lang or "") and lang else "text"
    return [f"```{label}", *lines, "```"]


def _wrap_bare_blocks(chunk: str) -> str:
    """给正文里「漏了围栏」的目录树 / 缩进代码自动补围栏。"""
    lines = chunk.split("\n")
    out: list = []          # 输出项：('line', idx) 或 ('block', [原始行])
    i = 0
    while i < len(lines):
        blk = _needs_fence(lines, i)
        if blk and blk.end > blk.start:
            # 起点可能提前到前面几行（孤儿语言标签 / 树的根节点行）。
            # 用「源行号」标记已经输出的行，精确回收，避免按计数删错位置。
            out = [
                item for item in out
                if not (item[0] == "line" and blk.start <= item[1] < blk.end)
            ]
            content = lines[blk.start + 1 : blk.end] if blk.drop_first else lines[blk.start : blk.end]
            out.append(("block", _fence_block(content, blk.lang)))
            i = blk.end
            continue
        out.append(("line", i))
        i += 1

    rendered: list = []
    for kind, payload in out:
        rendered.extend(payload if kind == "block" else [lines[payload]])
    return "\n".join(rendered)


def normalize_tutor_answer(text: str) -> str:
    """
    压缩多余空行、去掉行尾空白，便于前端 Markdown 正常排版。

    fenced code block 内部原样保留。两处关键修正：
      * **围栏按长度配对**。旧实现只看 ``\\`\\`\\``` 前缀，于是 ```` ````` 的
        四反引号围栏被当成两个普通围栏，围栏内示例文本被吐回正文，末尾那行还会被
        前端 linkify 成裸下载按钮（线上真实出现过）。
      * **裸目录树 / 缩进代码自动补围栏**。模型常常不写围栏直接画 ├── 树，
        前端渲染后就只剩一堆平铺的点线，层级全丢。
    """
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return ""

    segments: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_lines: list[str] = []
    text_lines: list[str] = []

    def flush_text() -> None:
        if not text_lines:
            return
        # _normalize_outside_fence 不做 strip：末尾空行是本节与后面代码块之间的
        # 分隔，strip 掉会让「服务端规范化 → 前端再跑一遍」不幂等（第二次跑
        # 会吃掉空行）。文档首尾的空白统一由最后的 .strip() 收掉。
        chunk = _normalize_outside_fence("\n".join(text_lines))
        if chunk.strip():
            segments.append(_wrap_bare_blocks(chunk))
        text_lines.clear()

    def flush_fence() -> None:
        nonlocal fence_char, fence_len
        if not fence_lines:
            return
        segments.append("\n".join(fence_lines))
        fence_lines.clear()
        fence_char, fence_len = "", 0

    for line in raw.split("\n"):
        info = _fence_open(line)
        if info is not None:
            ch, ln, _label = info
            if not in_fence:
                flush_text()
                in_fence = True
                fence_char, fence_len = ch, ln
                fence_lines = [line]
            elif ch == fence_char and ln >= fence_len:
                # 只有同类且不短于开围栏才算收口
                fence_lines.append(line)
                flush_fence()
                in_fence = False
            else:
                fence_lines.append(line)
        elif in_fence:
            fence_lines.append(line)
        else:
            text_lines.append(line.rstrip())

    if in_fence:
        flush_fence()
    else:
        flush_text()

    out = "\n".join(s for s in segments if s)
    out = re.sub(r"\n{3,}", "\n\n", out)
    out = _demote_bare_download_paths(out)
    return out.strip()


#: 正文里的裸 downloads 路径（含 Markdown 行内 code 包裹的形态）
_BARE_DL_RE = re.compile(
    r"(?:(?<=\s)|^)(`?)((?:[A-Za-z]:[\\/])?[^\s<>`\"']*?workspace[\\/]+downloads[\\/]+"
    r"[^\s<>`\"'）)]+)\1(?=[\s。，,）)]|$)",
    re.MULTILINE,
)


def _demote_bare_download_paths(text: str) -> str:
    """把正文里零散的 downloads 路径收敛成可点的下载列表项。

    为什么要做：下载路径一旦出现在**正文句子中间**（或被模型写进代码块），
    前端 linkify 会把它整段换成一个下载按钮——于是正文里凭空冒出一个孤立的
    「Word 按钮」，或者代码块里的示例文本被替换掉、留下半截句子。
    规范形态：单独一行 ``- [文件名](/api/download/文件名)``（不暴露 workspace 路径）。
    """
    from urllib.parse import quote, unquote

    def _names_of(line: str) -> list:
        out = []
        for m in _BARE_DL_RE.finditer(line):
            n = m.group(2).replace("\\", "/").rsplit("/", 1)[-1]
            if n:
                out.append(n)
        return out

    lines = (text or "").split("\n")

    def is_canonical(ln: str) -> bool:
        """这一行是不是「规范的下载条目」（已经是列表项或链接）。"""
        st = ln.strip()
        return bool(
            st.startswith("- 下载")
            or st.startswith("- 输出文件")
            or "](/api/download/" in ln
            or "</a>" in ln
        )

    # 只把**规范条目里**已经出现过的文件名视为「已有」。
    already = set()
    for ln in lines:
        if not is_canonical(ln):
            continue
        for m in re.finditer(r"downloads[\\/]+([^\s`\"'<>|]+)", ln):
            name = m.group(1).replace("\\", "/").rsplit("/", 1)[-1].strip("`.,;:）)")
            if name:
                already.add(name)
        for m in re.finditer(r"/api/download/([^)\s\"']+)", ln):
            try:
                name = unquote(m.group(1)).strip()
            except Exception:
                name = m.group(1).strip()
            if name:
                already.add(name)

    out: list[str] = []
    for ln in lines:
        if is_canonical(ln):
            out.append(ln)
            continue
        hits = _names_of(ln)
        if not hits:
            out.append(ln)
            continue
        # 正文里夹带的路径：原样删掉，只留可点文件名条目
        leftover = _BARE_DL_RE.sub("", ln).strip(" \t：:，,。.")
        if leftover:
            out.append(leftover)
        added: set = set()
        for name in hits:
            if name in already or name in added:
                continue
            added.add(name)
            out.append(f"- [{name}](/api/download/{quote(name)})")
    return "\n".join(out)


def _normalize_outside_fence(chunk: str) -> str:
    """去掉行尾空白、压缩 3 行以上空行。**不做整体 strip**——见 flush_text 的说明。"""
    if not chunk:
        return chunk
    lines = [ln.rstrip() for ln in chunk.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
