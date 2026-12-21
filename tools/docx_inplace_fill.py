# -*- coding: utf-8 -*-
"""在原 .docx 上「就地替换文字」，完整保留版式（表格 / 边框 / 分栏 / 字体 / 图片）。

为什么要这个模块
----------------
简历常见做法是**用一张表格做版式**（左栏个人信息、右栏经历），再加上固定的
字体字号、边框、照片。原先的「抽字 → AI 重排版 → 新 Word」会把这些全部丢掉，
产出的文件虽然内容对，但和原件完全不是一个东西。

为什么不用 Aspose
-----------------
Aspose 评估版会在 ``Document()`` **加载时**就把水印注入正文首段（不只是保存时），
且线上没有许可证；原位回写还会带来叠字/断页问题。本模块纯 python-docx：
无外部依赖、无水印、不需要许可证。

安全保证（关键）
----------------
改写前后对 OOXML 做「版式指纹」比对：元素序列（忽略行内文本节点）、
页面/表格几何、媒体文件哈希。**只要指纹有任何变化就抛错**，
由调用方回退到其它路径 —— 宁可退回重排版，也不产出错版文件。
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import Path
from typing import Any, Callable, Iterable

from docx.oxml.ns import qn

# 行内「文本承载」节点：比对版式时忽略它们（正是我们要改的东西）
_INLINE_TAGS = {
    qn("w:t"),
    qn("w:br"),
    qn("w:cr"),
    qn("w:tab"),
    qn("w:noBreakHyphen"),
    qn("w:softHyphen"),
    qn("w:ptab"),
}

# 几何相关标签：属性值也要比对（元素序列一致 ≠ 宽度一致）
_GEOMETRY_TAGS = (
    "w:sectPr",
    "w:tblGrid",
    "w:gridCol",
    "w:tblW",
    "w:tblLayout",
    "w:tcW",
    "w:trHeight",
)

_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


# --------------------------------------------------------------------------
# 遍历
# --------------------------------------------------------------------------
def _iter_container_paragraphs(container) -> Iterable[Any]:
    """深度优先产出容器内所有 ``w:p`` 元素（含表格单元格、内容控件内的）。"""
    for el in container.iterchildren():
        tag = el.tag
        if tag == qn("w:p"):
            yield el
        elif tag == qn("w:tbl"):
            for tr in el.findall(qn("w:tr")):
                for tc in tr.findall(qn("w:tc")):
                    yield from _iter_container_paragraphs(tc)
        elif tag == qn("w:sdt"):
            # 内容控件：正文在 w:sdtContent 里，python-docx 的 doc.paragraphs 看不见
            for content in el.findall(qn("w:sdtContent")):
                yield from _iter_container_paragraphs(content)


def _run_plain_text(r_el) -> str:
    """单个 ``w:r`` 的可见文字（tab → \\t，换行 → \\n）。"""
    out: list[str] = []
    for node in r_el:
        tag = node.tag
        if tag == qn("w:t"):
            out.append(node.text or "")
        elif tag == qn("w:tab"):
            out.append("\t")
        elif tag in (qn("w:br"), qn("w:cr")):
            out.append("\n")
    return "".join(out)


def _paragraph_text(p_el) -> str:
    parts: list[str] = []
    for child in p_el.iterchildren():
        if child.tag == qn("w:r"):
            parts.append(_run_plain_text(child))
        elif child.tag == qn("w:hyperlink"):
            for r in child.findall(qn("w:r")):
                parts.append(_run_plain_text(r))
    return "".join(parts)


def _has_visual(p_el) -> bool:
    """段落内是否嵌了图片/图形（这类段落只挪位置不改文字）。"""
    return bool(p_el.findall(".//" + qn("w:drawing"))) or bool(
        p_el.findall(".//" + qn("w:pict"))
    )


def _has_hyperlink(p_el) -> bool:
    return bool(p_el.findall(qn("w:hyperlink")))


def _text_runs(p_el) -> list:
    """段落的直接文字 run（不含图形 run）。"""
    runs = []
    for r in p_el.findall(qn("w:r")):
        if r.findall(".//" + qn("w:drawing")) or r.findall(".//" + qn("w:pict")):
            continue
        runs.append(r)
    return runs


# --------------------------------------------------------------------------
# 收集待改写块
# --------------------------------------------------------------------------
def collect_blocks(doc) -> tuple[list[dict], dict, list[dict]]:
    """按文档顺序收集文字块。

    Returns
    -------
    blocks    : ``[{"i": 0, "text": "..."}]`` —— 可改写的块（给模型并要求回填）
    handles   : ``{0: <w:p element>}`` —— 回写用
    readonly  : ``[{"i": 0, "text": "..."}]`` —— 只给模型看、不参与回填的块
                （图片段、超链接段）
    """
    blocks: list[dict] = []
    readonly: list[dict] = []
    handles: dict[int, Any] = {}
    counter = 0

    for p_el in _iter_container_paragraphs(doc.element.body):
        if _has_visual(p_el):
            # 图片段落：文字（若有）只作上下文，不动
            txt = _paragraph_text(p_el).strip()
            if txt:
                readonly.append({"i": counter, "text": txt})
                counter += 1
            continue
        txt = _paragraph_text(p_el).strip()
        if not txt:
            continue
        if _has_hyperlink(p_el):
            # 超链接（邮箱/主页）事实信息不该被改写；整段设为只读，
            # 避免「写入普通 run + 超链接文字仍在」造成重复
            readonly.append({"i": counter, "text": txt})
            counter += 1
            continue
        if not _text_runs(p_el):
            readonly.append({"i": counter, "text": txt})
            counter += 1
            continue
        handles[counter] = p_el
        blocks.append({"i": counter, "text": txt})
        counter += 1

    return blocks, handles, readonly


# --------------------------------------------------------------------------
# 回写
# --------------------------------------------------------------------------
def _clear_run_text(r_el) -> None:
    for tag in ("w:t", "w:br", "w:cr", "w:tab"):
        for node in r_el.findall(qn(tag)):
            r_el.remove(node)


def _write_run_text(r_el, text: str) -> None:
    """把整段文字写进该 run，\\n → <w:br/>，\\t → <w:tab/>，保留 <w:rPr/>。"""
    from docx.oxml import OxmlElement

    _clear_run_text(r_el)
    anchor = r_el.find(qn("w:rPr"))

    def _append(node) -> None:
        nonlocal anchor
        if anchor is not None:
            anchor.addnext(node)
        else:
            r_el.insert(0, node)
        anchor = node

    for seg in re.split(r"(\n|\t)", text or ""):
        if seg == "\n":
            _append(OxmlElement("w:br"))
        elif seg == "\t":
            _append(OxmlElement("w:tab"))
        elif seg:
            t = OxmlElement("w:t")
            t.set(_XML_SPACE, "preserve")
            t.text = seg
            _append(t)


def apply_block_texts(handles: dict[int, Any], mapping: dict[int, str]) -> int:
    """把 ``{块号: 新文字}`` 写回原段落；返回**文字确实变化**的块数。

    文字没变的块一律不碰：多 run 段落（如「电话：」+号码）若被无谓重写，
    会把文字挤进单个 run，可能丢掉其它 run 的局部格式。
    """
    changed = 0
    for i, p_el in handles.items():
        new = mapping.get(i)
        if new is None:
            continue
        new = new.strip()
        if not new:
            continue
        if _paragraph_text(p_el).strip() == new:
            continue
        runs = _text_runs(p_el)
        if not runs:
            continue
        # 目标 run = 当前文字最多的那个（最能代表整块的格式）
        target = max(runs, key=lambda r: len(_run_plain_text(r)))
        _write_run_text(target, new)
        for r in runs:
            if r is not target:
                _clear_run_text(r)
        changed += 1
    return changed


# --------------------------------------------------------------------------
# 版式指纹
# --------------------------------------------------------------------------
def layout_fingerprint(docx_bytes: bytes) -> dict:
    """提取「版式指纹」：元素序列（忽略行内文本）+ 几何 + 包内媒体哈希。"""
    from lxml import etree

    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as z:
        # 目录条目（"word/media/" 这类以 / 结尾的项）只是 zip 元数据，
        # python-docx 重新保存时不会写出来 —— 不参与比对，否则会误判版式变化。
        names = sorted(n for n in z.namelist() if not n.endswith("/"))
        parts = {n: z.read(n) for n in names}

    root = etree.fromstring(parts["word/document.xml"])
    tags = [el.tag for el in root.iter() if el.tag not in _INLINE_TAGS]
    geometry: list[bytes] = []
    for tag in _GEOMETRY_TAGS:
        for el in root.iter(qn(tag)):
            geometry.append(etree.tostring(el))
    media = {
        n: hashlib.md5(v).hexdigest()
        for n, v in parts.items()
        if n.startswith("word/media/")
    }
    return {"parts": names, "tags": tags, "geometry": geometry, "media": media}


def verify_layout_preserved(orig_bytes: bytes, out_bytes: bytes) -> None:
    """版式未变则通过，否则抛错（由调用方回退）。"""
    a = layout_fingerprint(orig_bytes)
    b = layout_fingerprint(out_bytes)
    if a["parts"] != b["parts"]:
        missing = sorted(set(a["parts"]) - set(b["parts"]))
        extra = sorted(set(b["parts"]) - set(a["parts"]))
        raise RuntimeError(f"包结构变化（丢失 {missing}，新增 {extra}）")
    if a["media"] != b["media"]:
        raise RuntimeError("图片/媒体文件被改动")
    if a["tags"] != b["tags"]:
        # 找出第一个分叉位置，便于定位
        at = next(
            (k for k, (x, y) in enumerate(zip(a["tags"], b["tags"])) if x != y),
            min(len(a["tags"]), len(b["tags"])),
        )
        raise RuntimeError(
            f"版式结构变化：元素数 {len(a['tags'])} → {len(b['tags'])}，"
            f"首处不同在第 {at} 个元素"
        )
    if a["geometry"] != b["geometry"]:
        raise RuntimeError("页面/表格几何尺寸变化")


# --------------------------------------------------------------------------
# 与模型对接
# --------------------------------------------------------------------------
_MAX_BLOCK_CHARS = 1500


def build_user_payload(
    blocks: list[dict],
    readonly: list[dict],
    *,
    instructions: str = "",
) -> str:
    lines = []
    for b in blocks:
        lines.append("[%d] %s" % (b["i"], b["text"][:_MAX_BLOCK_CHARS]))
    listing = "\n".join(lines)
    ro = ""
    if readonly:
        ro_lines = ["[%d] %s" % (b["i"], b["text"][:_MAX_BLOCK_CHARS]) for b in readonly]
        ro = "\n\n【只读块】（原样保留，禁止返回、禁止改写）\n" + "\n".join(ro_lines)
    extra = ""
    if (instructions or "").strip():
        extra = "\n\n【用户额外要求】\n" + instructions.strip()
    return (
        "请逐块优化下面这份简历（可改写块共 %d 个）：\n\n%s%s%s"
        % (len(blocks), listing, ro, extra)
    )


# 容错解析用：即便整体 JSON 被 max_tokens 截断，也能捞出已写完整的块
_BLOCK_PAIR_RE = re.compile(
    r'"i"\s*:\s*(\d+)\s*,\s*"text"\s*:\s*"((?:[^"\\]|\\.)*)"', re.S
)
_SUMMARY_RE = re.compile(r'"change_summary"\s*:\s*"((?:[^"\\]|\\.)*)"', re.S)


def _unescape(m: str) -> str:
    import json

    try:
        return json.loads('"' + m + '"')
    except Exception:
        return m


def _salvage_blocks(raw: str) -> dict[int, str]:
    """从可能被截断 / 夹带说明文字的响应里，捞出所有完整的 ``{"i":n,"text":"…"}``。"""
    out: dict[int, str] = {}
    for m in _BLOCK_PAIR_RE.finditer(raw or ""):
        try:
            idx = int(m.group(1))
        except (TypeError, ValueError):
            continue
        text = _unescape(m.group(2))
        if isinstance(text, str) and text.strip():
            out[idx] = text.strip()
    return out


def parse_blocks_response(raw: str) -> dict:
    """解析模型返回的 ``{"blocks":[...],"change_summary":"..."}``。

    块多时模型输出很容易被 max_tokens 截断（JSON 尾部落掉），
    因此严格解析失败时退化为「正则捞完整块」，而不是直接判失败。
    """
    import json

    from vendor.openai_compat import extract_json_object_text

    text = raw or ""
    blob = extract_json_object_text(text) or text.strip()

    mapping: dict[int, str] = {}
    summary = ""
    obj = None
    if blob:
        try:
            obj = json.loads(blob)
        except Exception:
            obj = None
    if isinstance(obj, dict):
        raw_blocks = obj.get("blocks")
        if isinstance(raw_blocks, list):
            for item in raw_blocks:
                if not isinstance(item, dict):
                    continue
                try:
                    idx = int(item.get("i"))
                except (TypeError, ValueError):
                    continue
                text_i = item.get("text")
                if isinstance(text_i, str) and text_i.strip():
                    mapping[idx] = text_i.strip()
        summary = str(obj.get("change_summary") or "").strip()

    if not mapping:
        mapping = _salvage_blocks(text)
    if not summary:
        m = _SUMMARY_RE.search(text)
        if m:
            summary = _unescape(m.group(1)).strip()

    if not mapping:
        raise ValueError("模型未返回可解析的 blocks（JSON 缺失或全部被截断）")
    return {"blocks": mapping, "change_summary": summary}


# --------------------------------------------------------------------------
# 事实保真：模型改述时偶尔会顺手删掉日期/百分比等硬事实
# --------------------------------------------------------------------------
# 实测踩坑：块「2026.02-2026.08<TAB>Python / FastAPI / ...」被模型改成
# 「Python / FastAPI / ...」—— 时间范围整段消失。简历里这是不可接受的信息丢失。
_DATE_RE = re.compile(r"(\d{4})\s*[.\-/年]\s*(\d{1,2})")
_YEAR_RE = re.compile(r"(\d{4})(?=\s*年|\s*[.\-/])")
_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_URL_RE = re.compile(r"https?://[^\s，。；、）)]+")
_PHONE_RE = re.compile(r"1[3-9]\d{9}|(?<!\d)\d{3,4}-\d{7,8}(?!\d)")


def _fact_tokens(text: str) -> set[str]:
    """抽出「不许丢」的硬事实：日期/年份、百分比、邮箱、链接、电话。

    归一化后再比对：``2026.02`` 与 ``2026年2月`` 视为同一事实，
    这样合法的排版微调不会被误杀，而**删除**事实一定会被发现。
    """
    t = text or ""
    out: set[str] = set()
    for m in _DATE_RE.finditer(t):
        out.add("d:%s-%s" % (m.group(1), int(m.group(2))))
    for m in _YEAR_RE.finditer(t):
        out.add("y:%s" % m.group(1))
    for m in _PCT_RE.finditer(t):
        out.add("p:%s" % repr(float(m.group(1))))
    for m in _EMAIL_RE.finditer(t):
        out.add("e:%s" % m.group(0).lower())
    for m in _URL_RE.finditer(t):
        out.add("u:%s" % m.group(0).lower().rstrip("/"))
    for m in _PHONE_RE.finditer(t):
        out.add("m:%s" % re.sub(r"\D", "", m.group(0)))
    return out


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def _sanitize_mapping(mapping: dict, handles: dict) -> dict[int, str]:
    """只保留「真实存在且文字非空」的块号 —— 只读块 / 幻觉块号一律丢弃。"""
    clean: dict[int, str] = {}
    for i, text in (mapping or {}).items():
        if i in handles and isinstance(text, str) and text.strip():
            clean[i] = text.strip()
    return clean


def _drop_fact_losing(
    mapping: dict[int, str], handles: dict[int, Any]
) -> tuple[dict[int, str], dict[int, list[str]]]:
    """剔除「丢失了硬事实」的改写，该块保留原文。

    宁可这个块不改，也不能让日期/百分比/联系方式凭空消失。
    """
    clean: dict[int, str] = {}
    dropped: dict[int, list[str]] = {}
    for i, new in (mapping or {}).items():
        p_el = handles.get(i)
        if p_el is None:
            continue
        lost = _fact_tokens(_paragraph_text(p_el)) - _fact_tokens(new)
        if lost:
            dropped[i] = sorted(lost)
            continue
        clean[i] = new
    return clean, dropped


def _mapping_change_count(handles: dict[int, Any], mapping: dict[int, str]) -> int:
    """预演：映射里有多少块的文字与原段落不同（不改动文档）。"""
    n = 0
    for i, p_el in handles.items():
        new = (mapping.get(i) or "").strip()
        if new and _paragraph_text(p_el).strip() != new:
            n += 1
    return n


def _llm_pass(
    blocks: list[dict],
    readonly: list[dict],
    *,
    request_text: str,
    llm_call: Callable[[list[dict]], str],
    instructions: str = "",
    hint: str = "",
) -> tuple[dict[str, str], str]:
    payload = build_user_payload(blocks, readonly, instructions=instructions)
    if hint:
        payload += "\n\n【补充要求】\n" + hint
    raw = llm_call(
        [
            {"role": "system", "content": request_text},
            {"role": "user", "content": payload},
        ]
    )
    parsed = parse_blocks_response(raw)
    return parsed["blocks"], parsed["change_summary"]


def optimize_docx_inplace(
    docx_path: Path,
    *,
    request_text: str,
    llm_call: Callable[[list[dict]], str],
    instructions: str = "",
    min_changed_ratio: float = 0.15,
    allow_one_retry: bool = True,
) -> tuple[bytes, str, dict]:
    """在原件上就地改写文字，返回 (docx 字节, 优化说明, 统计)。

    协议：模型**只返回改写过的块**，未改动的块省略（保持原样）。
    这样输出长度只与「实际改动量」成正比，不会因块多而被 max_tokens 截断。

    任一步不满足约束即抛错，调用方应回退到其它导出路径。
    模型过于保守（几乎没改）时会自动补跑一次并提示「改动太少」，取改动更多的结果。
    """
    from services.codec_fix import open_docx

    orig_bytes = Path(docx_path).read_bytes()
    probe = open_docx(docx_path)
    blocks, handles, readonly = collect_blocks(probe)
    if not blocks:
        raise RuntimeError("原件里没有可改写的文字块")

    mapping, summary = _llm_pass(
        blocks,
        readonly,
        request_text=request_text,
        llm_call=llm_call,
        instructions=instructions,
    )
    mapping = _sanitize_mapping(mapping, handles)
    mapping, fact_dropped = _drop_fact_losing(mapping, handles)

    need = min(max(1, int(round(min_changed_ratio * len(blocks)))), 8)
    changed = _mapping_change_count(handles, mapping)

    if allow_one_retry and changed < need:
        try:
            mapping2, summary2 = _llm_pass(
                blocks,
                readonly,
                request_text=request_text,
                llm_call=llm_call,
                instructions=instructions,
                hint=(
                    "上一轮只改动了 %d 个块，改动太少等于没有优化。"
                    "请务必重写全部叙述性块：自我评价、工作/实习/项目经历的描述句、"
                    "技能描述、求职意向的表述；纯事实字段与小节标题才保持不动。"
                    "注意：块内的日期/时间范围、百分比、邮箱、电话、链接必须原样保留，"
                    "只改动词与措辞。"
                    % changed
                ),
            )
            mapping2 = _sanitize_mapping(mapping2, handles)
            mapping2, fact_dropped2 = _drop_fact_losing(mapping2, handles)
            changed2 = _mapping_change_count(handles, mapping2)
            if changed2 > changed:
                mapping, summary, changed = mapping2, (summary2 or summary), changed2
                fact_dropped = fact_dropped2
        except Exception:
            pass  # 补跑失败不影响主结果

    if changed == 0:
        raise RuntimeError("改写后内容与原件完全一致，未产生有效改动")

    # 用全新文档对象写入（probe 只用于预演，确保输出等于「原件 + 本次映射」）
    doc = open_docx(docx_path)
    _b2, handles2, _ro2 = collect_blocks(doc)
    filled = apply_block_texts(handles2, mapping)
    if filled == 0:
        raise RuntimeError("改写后内容与原件完全一致，未产生有效改动")

    bio = io.BytesIO()
    doc.save(bio)
    out_bytes = bio.getvalue()
    verify_layout_preserved(orig_bytes, out_bytes)

    stats = {
        "blocks": len(blocks),
        "readonly": len(readonly),
        "returned": len(mapping),
        "changed": filled,
        "fact_blocked": len(fact_dropped),
    }
    if fact_dropped:
        # 只警告，不阻塞：块保留原文即信息无损
        print(
            "[docx_inplace_fill] 已拦截 %d 个「会丢失硬事实」的改写：%s"
            % (len(fact_dropped), sorted(fact_dropped.items()))
        )
    return out_bytes, (summary or "- 已在原文档版式上就地优化文字"), stats


__all__ = [
    "collect_blocks",
    "apply_block_texts",
    "build_user_payload",
    "parse_blocks_response",
    "layout_fingerprint",
    "verify_layout_preserved",
    "optimize_docx_inplace",
]
