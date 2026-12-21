# Use import to bring in dependencies, or use importlib for dynamic imports.
# First execution with dependencies may be slow and timeout. If it times out during test run, try again after a few minutes.
# The entry function must not be modified, otherwise it cannot be executed. args are the configured input parameters.
#
# 插件名称建议：Word模板填充（源文档按模板版式生成）
# 对应原项目：源文档 + 模板 → 规则匹配 + LLM 语义匹配 → 按模板版式原位生成 Word/PDF
#
# 入参:
#   input1  File/Array<File>  源文档（已写好内容、版式可能不规范）
#   input2  File/Array<File>  模板文档（含占位符/空栏/表头待填）
#   input3  String            可选：docx / pdf（默认 docx）
#   input4  String            可选：覆盖百炼 Key；或填「关闭AI」；不填则用内置 Token Plan Key
# 出参:
#   converted_data  String  生成后的文档 URL
#   filled_count    String  填充槽位数
#   llm_count       String  LLM 语义匹配槽位数
#   output_format   String  docx/pdf
#   engine          String
#   error           String
#
# 流程（对齐原站 analyze → map_slots_with_llm → apply）：
#   1) 规则匹配章节标题/占位符
#   2) 剩余槽位走 LLM 语义匹配（与原站同款 prompt）
#   3) 原位写回模板

DEFAULT_NUWAX_API_KEY = ""
# 原站 transvsverter/.env 百炼 Token Plan Key（sk-sp-）；可用 input4 覆盖
DEFAULT_DASHSCOPE_API_KEY = ""
DEFAULT_LLM_BASE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_LLM_TOKEN_PLAN_BASE = (
    "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
)
DEFAULT_LLM_MODEL = "kimi-k2.6"
CONFIDENCE_LLM_DEFAULT = 0.72
CONFIDENCE_MANUAL_THRESHOLD = 0.55

import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import uuid
from typing import List, Optional
from urllib.parse import urlencode
from urllib.request import Request, urlopen

Document = None
_HAS_DOCX = False

_PLACEHOLDER_RES = [
    re.compile(r"\{\{\s*([^}]+?)\s*\}\}"),
    re.compile(r"\$\{\s*([^}]+?)\s*\}"),
    re.compile(r"【\s*([^】]+?)\s*】"),
    re.compile(r"<<\s*([^>]+?)\s*>>"),
]
_HEADING_RE = re.compile(r"heading\s*(\d+)", re.I)
_CN_SECTION_RE = re.compile(
    r"^[\s　]*(?:第[一二三四五六七八九十百千\d]+[章节部分篇]|"
    r"[（(]?[一二三四五六七八九十]+[）)]?[\s、.．]|"
    r"\d+(?:\.\d+)*[、.．\s])"
)
_EMPTY_HINT_RE = re.compile(
    r"^(?:请填写|待填|此处填写|___+|……+|…+|\s*)$"
)
_BLANK_LINE_RE = re.compile(r"^(.{1,40}?)[：:]\s*(_{2,}|…+|……+)?\s*$")

_LLM_SYS = """你是 Word 模板填表助手。根据「模板结构」与「源文档内容」，为「待填槽位」选择最合适正文。
只输出 JSON 数组，无其它文字。每项格式：
{"slot_id":"...","value":"填入的正文（可多段，用\\n）","confidence":0.0-1.0,"source_key":"章节key或空"}
规则：
- 标题与正文分开：value 只填正文，不要重复章节标题
- 表格槽位：从源文档表格按列头匹配提取单元格文字
- 源文档有表格而模板要求表格时，按行列填入，勿改列头
- 无合适内容时 value 为空、confidence 低于 0.3；勿编造事实"""


def _try_import_docx():
    global Document, _HAS_DOCX
    try:
        from services.codec_fix import ensure_zip_codecs

        ensure_zip_codecs()
        from docx import Document as _Document

        Document = _Document
        _HAS_DOCX = True
        return True
    except ModuleNotFoundError:
        _HAS_DOCX = False
        return False


def _ensure_docx():
    if _HAS_DOCX and Document is not None:
        return True
    if _try_import_docx():
        return True
    bin_dir = os.path.dirname(os.path.abspath(sys.executable))
    uv_bin = os.path.join(bin_dir, "uv")
    if not os.path.isfile(uv_bin):
        uv_bin = shutil.which("uv") or "uv"
    for cmd in (
        [uv_bin, "pip", "install", "python-docx", "--python", sys.executable],
        [sys.executable, "-m", "pip", "install", "python-docx", "-q", "--break-system-packages"],
    ):
        try:
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
            if r.returncode == 0 and _try_import_docx():
                return True
        except Exception:
            continue
    return False


def _http_json(method, url, headers=None, body=None, timeout=60):
    hdrs = dict(headers or {})
    req = Request(url, data=body, headers=hdrs, method=method)
    try:
        ctx = ssl.create_default_context()
        with urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read()
    except Exception:
        ctx = ssl._create_unverified_context()
        with urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read()
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return {"success": False, "message": raw[:300].decode("utf-8", "replace"), "data": None}


def _http_bytes(url, headers=None, timeout=180):
    hdrs = {"User-Agent": "Mozilla/5.0 nuwax-template-layout-fill/1.0", "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    req = Request(url, headers=hdrs)
    try:
        ctx = ssl.create_default_context()
        with urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.read(), (resp.headers.get("Content-Type") or "")
    except Exception:
        ctx = ssl._create_unverified_context()
        with urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.read(), (resp.headers.get("Content-Type") or "")


def _normalize_api_key(api_key):
    key = (api_key or "").strip()
    if not key:
        return ""
    if key.lower().startswith("bearer "):
        return key
    return "Bearer " + key


def _resolve_api_base(merged):
    return str(
        merged.get("api_base")
        or os.environ.get("NUWAX_API_BASE")
        or "https://agent.nuwax.com"
    ).rstrip("/")


def _resolve_api_key(merged, args):
    for src in (merged, args):
        if not isinstance(src, dict):
            continue
        for k in ("api_key", "apikey", "apiKey", "token", "Authorization"):
            if src.get(k):
                return _normalize_api_key(str(src.get(k)))
    for env_k in ("NUWAX_API_KEY", "AGENT_API_KEY", "AUTHORIZATION"):
        if os.environ.get(env_k):
            return _normalize_api_key(os.environ.get(env_k) or "")
    return _normalize_api_key(DEFAULT_NUWAX_API_KEY)


def _mask_key(api_key):
    if not api_key:
        return "(空)"
    raw = api_key.replace("Bearer ", "").replace("bearer ", "")
    return raw[:6] + "***" + raw[-4:] if len(raw) > 8 else raw[:2] + "***"


def _sign_file_url(file_url, api_base, api_key):
    qs = urlencode({"fileUrl": file_url})
    data = _http_json(
        "GET",
        "%s/api/v1/file/ak?%s" % (api_base, qs),
        headers={"Authorization": api_key, "Accept": "application/json"},
    )
    if data.get("success") or str(data.get("code")) in ("0000", "0"):
        signed = data.get("data")
        if isinstance(signed, str) and signed.startswith("http"):
            return signed
        if isinstance(signed, dict):
            for k in ("url", "signedUrl", "fileUrl"):
                if signed.get(k):
                    return str(signed[k])
    raise ValueError(
        "获取文件AK失败: %s/%s key=%s"
        % (data.get("code"), data.get("message"), _mask_key(api_key))
    )


def _is_private_nuwax_url(url):
    u = (url or "").lower()
    return ("nuwax.com" in u) or ("/api/f/" in u)


def _download_bytes(url, api_base, api_key):
    errors = []
    auth = {"Authorization": api_key} if api_key else {}
    tries = []
    if _is_private_nuwax_url(url):
        try:
            signed = _sign_file_url(url, api_base, api_key)
            tries += [(signed, {}), (signed, auth)]
        except Exception as e:
            errors.append(str(e))
        tries.append((url, auth))
    else:
        tries.append((url, {}))
    for u, hdr in tries:
        try:
            data, ctype = _http_bytes(u, headers=hdr or None)
            if data and data[:1] not in (b"{", b"<"):
                return data
            errors.append("ctype=%s head=%r" % (ctype, data[:120]))
        except Exception as e:
            errors.append(str(e))
    raise ValueError("下载失败: %s" % " | ".join(errors))


def _extract_ref(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)) and value:
        return _extract_ref(value[0])
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, dict):
        for k in ("url", "fileUrl", "file_url", "src", "uri", "path", "content", "data"):
            if value.get(k):
                return _extract_ref(value.get(k))
        for k in ("file", "document", "doc", "value"):
            if value.get(k):
                return _extract_ref(value.get(k))
        return ""
    text = str(value).strip().strip('"').strip("'")
    if text.startswith("ERROR:"):
        raise ValueError(text[:200])
    m = re.search(r"https?://[^\s'\"<>\\]+", text, re.I)
    if m:
        return m.group(0).rstrip("\\).,];")
    return text


def load_docx_bytes(value, api_base, api_key, label="文档"):
    ref = _extract_ref(value)
    if isinstance(ref, (bytes, bytearray)):
        data = bytes(ref)
    elif isinstance(ref, str) and re.match(r"^https?://", ref, re.I):
        data = _download_bytes(ref, api_base, api_key)
    elif isinstance(ref, str) and ref.lower().startswith("data:"):
        import base64

        m = re.match(r"^data:[^;]+;base64,(.+)$", ref, re.I | re.S)
        if not m:
            raise ValueError("%s data URL 无效" % label)
        s = re.sub(r"\s+", "", m.group(1))
        s += "=" * ((-len(s)) % 4)
        data = base64.b64decode(s, validate=False)
    elif isinstance(ref, str) and (re.match(r"^[A-Za-z]:[\\/]", ref) or ref.startswith("/")):
        path = os.path.normpath(ref)
        if not os.path.isfile(path):
            raise ValueError("%s 本地路径无法访问: %s" % (label, path))
        with open(path, "rb") as f:
            data = f.read()
    else:
        raise ValueError("%s 无法识别，预览=%r" % (label, str(ref)[:120]))
    if not data:
        raise ValueError("%s 内容为空" % label)
    data = _ensure_docx_bytes(data, label)
    return data


def _ensure_docx_bytes(data, label):
    if data[:2] == b"PK":
        return data
    try:
        import aspose.words as aw  # type: ignore

        doc = aw.Document(io.BytesIO(data))
        out = io.BytesIO()
        doc.save(out, aw.SaveFormat.DOCX)
        return out.getvalue()
    except Exception:
        raise ValueError("%s 必须是 .docx（或环境支持 Aspose 转换的 .doc）" % label)


def _norm_key(s):
    t = (s or "").strip().lower()
    t = re.sub(r"[\s_\-：:·\.、]+", "", t)
    t = re.sub(r"^[一二三四五六七八九十百千\d]+", "", t)
    return t


def _is_section_title(text, style_name=""):
    t = (text or "").strip()
    if not t or len(t) > 80:
        return False
    if _HEADING_RE.search(style_name or ""):
        return True
    if _CN_SECTION_RE.match(t):
        return True
    if t.endswith(("：", ":")) and len(t) <= 40:
        return True
    return False


def extract_source_sections(docx_bytes):
    """从源文档提取章节。"""
    if not _ensure_docx():
        raise RuntimeError("需要 python-docx")
    doc = Document(io.BytesIO(docx_bytes))
    sections = []
    cur_title = "正文"
    cur_body = []

    def flush():
        nonlocal cur_title, cur_body
        body = "\n".join([x for x in cur_body if x.strip()]).strip()
        if body or cur_title:
            sections.append(
                {
                    "title": cur_title,
                    "body": body,
                    "key": "sec_%d" % (len(sections) + 1),
                    "norm": _norm_key(cur_title),
                }
            )
        cur_body = []

    for p in doc.paragraphs:
        style = ""
        try:
            style = p.style.name if p.style else ""
        except Exception:
            style = ""
        text = (p.text or "").strip()
        if not text:
            continue
        if _is_section_title(text, style):
            flush()
            cur_title = text.rstrip("：:")
        else:
            cur_body.append(text)

    for ti, table in enumerate(doc.tables, start=1):
        rows = []
        for row in table.rows:
            cells = [(c.text or "").strip().replace("\n", " ") for c in row.cells]
            if any(cells):
                rows.append(" | ".join(cells))
        if rows:
            flush()
            cur_title = "表格%d" % ti
            cur_body = rows
            flush()
            cur_title = "正文"

    flush()
    sections = [s for s in sections if (s.get("body") or "").strip()]
    if not sections:
        plain = "\n".join(
            [(p.text or "").strip() for p in doc.paragraphs if (p.text or "").strip()]
        )
        sections = [
            {"title": "正文", "body": plain, "key": "sec_1", "norm": "正文"}
        ]
    return sections


def _source_plain_excerpt(sections, max_chars=60000):
    parts = []
    for s in sections:
        parts.append("[PARA style=Heading]\n%s\n[/PARA]" % s.get("title", ""))
        parts.append("[PARA style=Normal]\n%s\n[/PARA]" % s.get("body", ""))
    text = "\n".join(parts)
    return text[:max_chars]


def _lookup_section(sections, label):
    nk = _norm_key(label)
    if not nk:
        return ""
    for s in sections:
        if s.get("norm") == nk or nk in (s.get("norm") or "") or (s.get("norm") or "") in nk:
            return s["body"]
    for s in sections:
        tn = _norm_key(s.get("title") or "")
        if nk and (nk in tn or tn in nk):
            return s["body"]
    return ""


def _replace_para_text(paragraph, new_text):
    if not paragraph.runs:
        paragraph.add_run(new_text)
        return
    paragraph.runs[0].text = new_text
    for r in paragraph.runs[1:]:
        r.text = ""


# ---------- 槽位扫描 / 规则映射 / LLM / 写回 ----------


def scan_template_slots(template_bytes):
    """扫描模板待填槽位（占位符 / 空栏 / 两列表空值格）。"""
    if not _ensure_docx():
        raise RuntimeError("需要 python-docx")
    doc = Document(io.BytesIO(template_bytes))
    slots = []
    seq = [0]

    def add_slot(kind, label, raw="", context="", table_index=0, row=0, col=0):
        seq[0] += 1
        sid = "%s:%d" % (kind, seq[0])
        if kind == "table_cell":
            sid = "table_cell:t%d:r%d:c%d" % (table_index, row, col)
        slots.append(
            {
                "slot_id": sid,
                "kind": kind,
                "label": (label or "").strip(),
                "raw": raw or label or "",
                "context": context or "",
                "table_index": table_index,
                "row": row,
                "col": col,
            }
        )

    def scan_para(p, path_prefix=""):
        raw = p.text or ""
        if not raw.strip():
            return
        found = False
        for cre in _PLACEHOLDER_RES:
            for m in cre.finditer(raw):
                add_slot("placeholder", m.group(1).strip(), raw=m.group(0))
                found = True
        if found:
            return
        m = _BLANK_LINE_RE.match(raw.strip())
        if m:
            add_slot("blank_line", m.group(1).strip(), raw=raw)
            return
        if re.search(r"_{3,}|…{2,}", raw) and len(raw) <= 80:
            label = re.split(r"[：:]", raw, 1)[0].strip() or "内容"
            add_slot("blank_line", label, raw=raw)

    for p in doc.paragraphs:
        scan_para(p)

    for ti, table in enumerate(doc.tables, start=1):
        for ri, row in enumerate(table.rows):
            cells = list(row.cells)
            if len(cells) >= 2:
                left = (cells[0].text or "").strip()
                right = (cells[1].text or "").strip()
                if left and (
                    not right
                    or _EMPTY_HINT_RE.match(right)
                    or any(cre.search(right) for cre in _PLACEHOLDER_RES)
                ):
                    add_slot(
                        "table_cell",
                        left.rstrip("：:"),
                        raw=right,
                        context=left,
                        table_index=ti,
                        row=ri,
                        col=1,
                    )
                    continue
            for ci, cell in enumerate(cells):
                for p in cell.paragraphs:
                    raw = p.text or ""
                    for cre in _PLACEHOLDER_RES:
                        for m in cre.finditer(raw):
                            add_slot(
                                "table_cell",
                                m.group(1).strip(),
                                raw=m.group(0),
                                context=(cells[0].text or "").strip() if cells else "",
                                table_index=ti,
                                row=ri,
                                col=ci,
                            )

    # 去重同 label+kind
    seen = set()
    uniq = []
    for s in slots:
        k = (s["kind"], s["label"], s.get("table_index"), s.get("row"), s.get("col"))
        if k in seen:
            continue
        seen.add(k)
        uniq.append(s)
    return uniq


def map_slots_with_rules(slots, sections):
    """规则映射：标题归一化 / 包含匹配。返回 (mapped, remaining)。"""
    mapped = []
    remaining = []
    for s in slots:
        val = _lookup_section(sections, s["label"])
        if val:
            mapped.append(
                {
                    "slot_id": s["slot_id"],
                    "label": s["label"],
                    "value": val,
                    "confidence": 0.85,
                    "method": "rule",
                    "raw": s.get("raw") or "",
                    "kind": s.get("kind") or "",
                    "table_index": s.get("table_index") or 0,
                    "row": s.get("row") or 0,
                    "col": s.get("col") or 0,
                    "context": s.get("context") or "",
                }
            )
        else:
            remaining.append(s)
    return mapped, remaining


def _parse_llm_mappings_json(raw):
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```\s*$", "", text)
    start = text.find("[")
    end = text.rfind("]")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
    except Exception:
        pass
    return []


def _resolve_llm_config(merged):
    """解析 LLM：是否启用、Key、Base、Model。"""
    use_ai = True
    for k in ("use_ai", "use_llm", "enable_llm", "semantic"):
        if k in merged and merged.get(k) is not None and str(merged.get(k)).strip() != "":
            v = str(merged.get(k)).strip().lower()
            use_ai = v not in ("0", "false", "no", "off", "关闭", "关", "禁用", "不用", "关闭ai", "关闭llm")
            break

    # input4：Key 或「关闭AI」
    input4 = merged.get("input4") or merged.get("llm_api_key") or merged.get("dashscope_api_key") or ""
    if isinstance(input4, (list, tuple)) and input4:
        input4 = input4[0]
    input4 = str(input4 or "").strip()
    if input4 and re.search(r"关闭|不用|禁用|no[_-]?llm|off", input4, re.I):
        use_ai = False
        input4 = ""

    llm_key = input4
    if not llm_key:
        for src in (merged,):
            for k in (
                "llm_api_key",
                "dashscope_api_key",
                "DASHSCOPE_API_KEY",
                "ai_api_key",
                "openai_api_key",
            ):
                if src.get(k):
                    llm_key = str(src.get(k)).strip()
                    break
    if not llm_key:
        for env_k in (
            "DASHSCOPE_API_KEY",
            "AI_API_KEY",
            "OPENAI_API_KEY",
            "TEMPLATE_FILL_LLM_KEY",
        ):
            if os.environ.get(env_k):
                llm_key = (os.environ.get(env_k) or "").strip()
                break
    if not llm_key:
        llm_key = DEFAULT_DASHSCOPE_API_KEY

    model = str(
        merged.get("llm_model")
        or merged.get("model")
        or os.environ.get("AI_CLEAN_MODEL")
        or os.environ.get("DASHSCOPE_CHAT_MODEL")
        or DEFAULT_LLM_MODEL
    ).strip()

    base = str(
        merged.get("llm_base_url")
        or merged.get("dashscope_base_url")
        or os.environ.get("DASHSCOPE_BASE_URL")
        or ""
    ).strip().rstrip("/")
    if not base:
        if llm_key.startswith("sk-sp-"):
            base = DEFAULT_LLM_TOKEN_PLAN_BASE
        else:
            base = DEFAULT_LLM_BASE
    if base.endswith("/compatible-mode"):
        base = base + "/v1"

    return use_ai, llm_key, base, model


def map_slots_with_llm(remaining, sections, llm_key, llm_base, llm_model, structured_excerpt=""):
    """对未匹配槽位做语义映射（对齐原站 map_slots_with_llm）。"""
    if not remaining or not llm_key:
        return []

    slot_lines = "\n".join(
        "- %s | %s (%s)%s"
        % (
            s["slot_id"],
            s["label"],
            s.get("kind") or "",
            (" [%s]" % s["context"])
            if s.get("kind") == "table_cell" and s.get("context")
            else "",
        )
        for s in remaining[:60]
    )
    sec_lines = "\n".join(
        "- %s: %s → %s"
        % (s["key"], (s.get("title") or s["key"])[:40], (s.get("body") or "")[:500])
        for s in sections[:40]
    )
    excerpt = (structured_excerpt or _source_plain_excerpt(sections))[
        : int(os.getenv("TEMPLATE_FILL_LLM_CHARS", "60000"))
    ]
    max_tokens = int(os.getenv("TEMPLATE_FILL_LLM_MAX_TOKENS", "4096"))

    user_msg = """【待填槽位】
%s

【源文档章节】
%s

【源文档结构化摘录（节选）】
%s

【源文档表格单元格索引（节选）】
（无）

请输出 JSON 数组：""" % (
        slot_lines,
        sec_lines,
        excerpt,
    )

    url = llm_base.rstrip("/") + "/chat/completions"
    payload = json.dumps(
        {
            "model": llm_model,
            "messages": [
                {"role": "system", "content": _LLM_SYS},
                {"role": "user", "content": user_msg},
            ],
            "temperature": 0.2,
            "max_tokens": max_tokens,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    auth = llm_key if llm_key.lower().startswith("bearer ") else ("Bearer " + llm_key)
    try:
        data = _http_json(
            "POST",
            url,
            headers={
                "Authorization": auth,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            body=payload,
            timeout=int(os.getenv("TEMPLATE_FILL_LLM_TIMEOUT", "180")),
        )
    except Exception as e:
        raise RuntimeError("LLM 调用失败: %s" % e)

    # 错误响应
    if data.get("error") or (data.get("code") and not data.get("choices")):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or str(err)
        else:
            msg = data.get("message") or str(err or data)[:300]
        raise RuntimeError("LLM 返回错误: %s" % msg)

    raw_text = ""
    choices = data.get("choices") or []
    if choices:
        msg = (choices[0] or {}).get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):
            parts = []
            for p in content:
                if isinstance(p, dict) and p.get("text"):
                    parts.append(str(p["text"]))
                elif isinstance(p, str):
                    parts.append(p)
            raw_text = "".join(parts)
        else:
            raw_text = str(content or "")

    items = _parse_llm_mappings_json(raw_text)
    rem_by_id = {s["slot_id"]: s for s in remaining}
    out = []
    for it in items:
        sid = (it.get("slot_id") or "").strip()
        if sid not in rem_by_id:
            continue
        s = rem_by_id[sid]
        val = (it.get("value") or "").strip()
        try:
            conf = float(it.get("confidence") or CONFIDENCE_LLM_DEFAULT)
        except Exception:
            conf = CONFIDENCE_LLM_DEFAULT
        conf = min(1.0, max(0.0, conf))
        if not val:
            continue
        out.append(
            {
                "slot_id": sid,
                "label": s["label"],
                "value": val,
                "confidence": conf,
                "method": "llm",
                "raw": s.get("raw") or "",
                "kind": s.get("kind") or "",
                "table_index": s.get("table_index") or 0,
                "row": s.get("row") or 0,
                "col": s.get("col") or 0,
                "context": s.get("context") or "",
                "source_key": (it.get("source_key") or "").strip(),
                "needs_review": conf < CONFIDENCE_MANUAL_THRESHOLD,
            }
        )
    return out


def apply_mappings_to_template(template_bytes, mappings, min_confidence=0.0):
    """按映射原位写回模板（python-docx）。"""
    if not _ensure_docx():
        raise RuntimeError("需要 python-docx")
    doc = Document(io.BytesIO(template_bytes))
    filled = 0

    # 建立 label → value（优先高置信度）
    by_label = {}
    table_maps = []
    for m in mappings:
        if float(m.get("confidence") or 0) < min_confidence:
            continue
        val = (m.get("value") or "").strip()
        if not val:
            continue
        kind = (m.get("kind") or "").strip()
        if kind == "table_cell" or str(m.get("slot_id") or "").startswith("table_cell:"):
            table_maps.append(m)
        else:
            label = (m.get("label") or "").strip()
            if label and (
                label not in by_label
                or float(m.get("confidence") or 0) > float(by_label[label].get("confidence") or 0)
            ):
                by_label[label] = m

    def fill_text_placeholders(text):
        nonlocal filled
        out = text
        for cre in _PLACEHOLDER_RES:

            def repl(mm, _cre=cre):
                nonlocal filled
                lab = (mm.group(1) or "").strip()
                m = by_label.get(lab)
                if not m:
                    # 模糊
                    nk = _norm_key(lab)
                    for k, mv in by_label.items():
                        if _norm_key(k) == nk or nk in _norm_key(k) or _norm_key(k) in nk:
                            m = mv
                            break
                if m and m.get("value"):
                    filled += 1
                    return m["value"]
                return mm.group(0)

            out = cre.sub(repl, out)
        return out

    def handle_paragraph(p):
        nonlocal filled
        raw = p.text or ""
        if not raw.strip():
            return
        if any(cre.search(raw) for cre in _PLACEHOLDER_RES):
            new_t = fill_text_placeholders(raw)
            if new_t != raw:
                _replace_para_text(p, new_t)
            return
        m = _BLANK_LINE_RE.match(raw.strip())
        if m:
            label = m.group(1).strip()
            mv = by_label.get(label)
            if not mv:
                nk = _norm_key(label)
                for k, v in by_label.items():
                    if _norm_key(k) == nk or nk in _norm_key(k) or _norm_key(k) in nk:
                        mv = v
                        break
            if mv and mv.get("value"):
                _replace_para_text(p, "%s：%s" % (label, mv["value"]))
                filled += 1

    # 表格单元格映射
    for m in table_maps:
        ti = int(m.get("table_index") or 0)
        ri = int(m.get("row") or 0)
        ci = int(m.get("col") or 0)
        val = m.get("value") or ""
        if ti < 1 or ti > len(doc.tables):
            # 按 label 找两列表
            label = (m.get("label") or "").strip()
            for table in doc.tables:
                for row in table.rows:
                    cells = list(row.cells)
                    if len(cells) < 2:
                        continue
                    left = (cells[0].text or "").strip().rstrip("：:")
                    if _norm_key(left) == _norm_key(label) or label in left or left in label:
                        if cells[1].paragraphs:
                            _replace_para_text(cells[1].paragraphs[0], val)
                            for p in cells[1].paragraphs[1:]:
                                _replace_para_text(p, "")
                        filled += 1
                        break
            continue
        table = doc.tables[ti - 1]
        try:
            cell = table.rows[ri].cells[ci]
            if cell.paragraphs:
                _replace_para_text(cell.paragraphs[0], val)
                for p in cell.paragraphs[1:]:
                    _replace_para_text(p, "")
            filled += 1
        except Exception:
            continue

    for p in doc.paragraphs:
        handle_paragraph(p)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    handle_paragraph(p)

    # 兜底：完全没填时追加源映射正文
    if filled == 0 and by_label:
        whole = "\n\n".join(
            ["%s\n%s" % (k, m.get("value") or "") for k, m in list(by_label.items())[:20]]
        )
        for p in doc.paragraphs:
            raw = p.text or ""
            if any(cre.search(raw) for cre in _PLACEHOLDER_RES) or re.search(
                r"_{3,}|…{2,}", raw
            ):
                _replace_para_text(p, whole)
                filled += 1
                break
        if filled == 0:
            doc.add_paragraph(whole)
            filled += 1

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue(), filled


def analyze_and_map(
    source_bytes,
    template_bytes,
    *,
    use_ai=True,
    llm_key="",
    llm_base=DEFAULT_LLM_BASE,
    llm_model=DEFAULT_LLM_MODEL,
):
    """阶段1–3：扫描槽位 → 规则映射 → LLM 语义匹配。返回 (mappings, stats)。"""
    sections = extract_source_sections(source_bytes)
    slots = scan_template_slots(template_bytes)
    rule_maps, remaining = map_slots_with_rules(slots, sections)

    llm_maps = []
    llm_error = ""
    if use_ai and remaining:
        if not llm_key:
            llm_error = "未配置 DashScope API Key（input4 / DASHSCOPE_API_KEY），已跳过语义匹配"
        else:
            try:
                llm_maps = map_slots_with_llm(
                    remaining,
                    sections,
                    llm_key=llm_key,
                    llm_base=llm_base,
                    llm_model=llm_model,
                    structured_excerpt=_source_plain_excerpt(sections),
                )
            except Exception as e:
                llm_error = str(e)

    all_maps = rule_maps + llm_maps
    stats = {
        "slot_total": len(slots),
        "rule_count": len(rule_maps),
        "llm_count": len(llm_maps),
        "remaining": max(0, len(slots) - len(rule_maps) - len(llm_maps)),
        "llm_error": llm_error,
        "engine": "rule+llm" if llm_maps else ("rule" if rule_maps else "fallback"),
    }
    return all_maps, stats


def run_template_fill(
    source_bytes,
    template_bytes,
    *,
    use_ai=True,
    llm_key="",
    llm_base=DEFAULT_LLM_BASE,
    llm_model=DEFAULT_LLM_MODEL,
    out_format="docx",
    min_confidence=0.0,
):
    """分析 + 规则/LLM 映射 + 写回。返回 (bytes, stats)。"""
    all_maps, stats = analyze_and_map(
        source_bytes,
        template_bytes,
        use_ai=use_ai,
        llm_key=llm_key,
        llm_base=llm_base,
        llm_model=llm_model,
    )
    out_bytes, filled = apply_mappings_to_template(
        template_bytes, all_maps, min_confidence=min_confidence
    )
    engine = stats["engine"]

    # Aspose 可用时用同一套映射再写一次（不重复调 LLM）
    try:
        asp_bytes, asp_filled, asp_fmt = fill_with_aspose(
            source_bytes, template_bytes, all_maps, out_format=out_format
        )
        if asp_filled >= filled:
            out_bytes, filled = asp_bytes, asp_filled
            engine = "aspose+" + engine
            fmt = asp_fmt
        else:
            fmt = (out_format or "docx").lower()
            if fmt == "pdf":
                out_bytes = _try_docx_to_pdf(out_bytes)
                fmt = "pdf"
            else:
                fmt = "docx"
    except Exception:
        fmt = (out_format or "docx").lower()
        if fmt == "pdf":
            out_bytes = _try_docx_to_pdf(out_bytes)
            fmt = "pdf"
        else:
            fmt = "docx"

    stats = dict(stats)
    stats["filled"] = filled
    stats["engine"] = engine
    stats["format"] = fmt
    stats["mappings"] = all_maps
    return out_bytes, stats


def fill_with_aspose(source_bytes, template_bytes, mappings, out_format="docx"):
    """Aspose 写回：优先按映射替换占位符。"""
    import aspose.words as aw  # type: ignore

    tpl = aw.Document(io.BytesIO(template_bytes))
    filled = 0
    opts = aw.replacing.FindReplaceOptions()
    for m in mappings:
        val = (m.get("value") or "").strip()
        if not val:
            continue
        raw = (m.get("raw") or "").strip()
        label = (m.get("label") or "").strip()
        replaced = False
        if raw and raw in (tpl.get_text() or ""):
            n = tpl.range.replace(raw, val, opts)
            if n:
                filled += int(n) if isinstance(n, int) else 1
                replaced = True
        if not replaced and label:
            for cre in _PLACEHOLDER_RES:
                for mm in list(cre.finditer(tpl.get_text() or "")):
                    if _norm_key(mm.group(1)) == _norm_key(label) or label in mm.group(1):
                        n = tpl.range.replace(mm.group(0), val, opts)
                        if n:
                            filled += 1
                            replaced = True
                            break
                if replaced:
                    break
    out = io.BytesIO()
    if (out_format or "docx").lower() == "pdf":
        tpl.save(out, aw.SaveFormat.PDF)
        return out.getvalue(), filled, "pdf"
    tpl.save(out, aw.SaveFormat.DOCX)
    return out.getvalue(), filled, "docx"


def _try_docx_to_pdf(docx_bytes):
    try:
        import aspose.words as aw  # type: ignore

        doc = aw.Document(io.BytesIO(docx_bytes))
        out = io.BytesIO()
        doc.save(out, aw.SaveFormat.PDF)
        return out.getvalue()
    except Exception:
        pass
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError("无法导出 PDF（需要 Aspose 或 LibreOffice）")
    import tempfile

    tmp = tempfile.gettempdir()
    in_path = os.path.join(tmp, "fill_%s.docx" % uuid.uuid4().hex)
    try:
        with open(in_path, "wb") as f:
            f.write(docx_bytes)
        r = subprocess.run(
            [soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp, in_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        pdf_path = in_path[:-5] + ".pdf"
        if r.returncode == 0 and os.path.isfile(pdf_path):
            with open(pdf_path, "rb") as f:
                return f.read()
    finally:
        for p in (in_path, in_path[:-5] + ".pdf"):
            try:
                if os.path.exists(p):
                    os.unlink(p)
            except OSError:
                pass
    raise RuntimeError("PDF 导出失败")


def _upload_result(file_bytes, filename, mime, api_base, api_key):
    if not api_key:
        return None
    boundary = "----NwSrcTplFill%s" % uuid.uuid4().hex
    parts = [
        ("--%s" % boundary).encode(),
        ('Content-Disposition: form-data; name="file"; filename="%s"' % filename).encode(),
        ("Content-Type: %s" % mime).encode(),
        b"",
        file_bytes,
        ("--%s--" % boundary).encode(),
        b"",
    ]
    payload = b"\r\n".join(parts)
    try:
        data = _http_json(
            "POST",
            "%s/api/v1/file/upload?type=tmp" % api_base,
            headers={
                "Authorization": api_key,
                "Content-Type": "multipart/form-data; boundary=%s" % boundary,
                "Accept": "application/json",
            },
            body=payload,
            timeout=180,
        )
        if data.get("success") or str(data.get("code")) in ("0000", "0"):
            d = data.get("data")
            if isinstance(d, str) and d.startswith("http"):
                return d
            if isinstance(d, dict) and d.get("url"):
                return str(d["url"])
    except Exception:
        return None
    return None


def _parse_two_docs(merged):
    a = merged.get("input1") or merged.get("source") or merged.get("input")
    b = merged.get("input2") or merged.get("template")
    if isinstance(a, (list, tuple)) and len(a) >= 2 and (b is None or b == "" or isinstance(b, str)):
        if isinstance(b, str) and not re.search(r"https?://", b) and not (
            b.strip().startswith("[") or b.strip().startswith("{")
        ):
            return a[0], a[1], b
        if b is None or b == "":
            return a[0], a[1], merged.get("input3") or ""
    if isinstance(a, (list, tuple)) and len(a) == 1:
        a = a[0]
    if isinstance(b, (list, tuple)) and len(b) >= 1:
        b = b[0]
    return a, b, merged.get("input3") or ""


def main(args: dict) -> dict:
    raw_args = args if isinstance(args, dict) else {}
    params = raw_args.get("params") if isinstance(raw_args.get("params"), dict) else {}
    merged = dict(raw_args)
    merged.update(params)

    src_ref, tpl_ref, fmt_raw = _parse_two_docs(merged)
    if (
        isinstance(tpl_ref, str)
        and tpl_ref.strip()
        and not re.search(r"https?://", tpl_ref)
        and not tpl_ref.lower().endswith((".doc", ".docx"))
    ):
        if re.search(r"pdf|docx", tpl_ref, re.I) and not merged.get("template"):
            fmt_raw = tpl_ref
            tpl_ref = None

    if (src_ref is None or tpl_ref is None) and isinstance(merged.get("input"), (list, tuple)):
        arr = list(merged.get("input") or [])
        if len(arr) >= 2:
            src_ref, tpl_ref = arr[0], arr[1]

    api_base = _resolve_api_base(merged)
    api_key = _resolve_api_key(merged, raw_args)
    use_ai, llm_key, llm_base, llm_model = _resolve_llm_config(merged)

    fmt = "docx"
    sfmt = str(fmt_raw or merged.get("format") or "docx").lower()
    if "pdf" in sfmt:
        fmt = "pdf"

    try:
        if src_ref is None or src_ref == "":
            raise ValueError("请上传源文档到 input1（已写好内容的文档）")
        if tpl_ref is None or tpl_ref == "":
            raise ValueError("请上传模板文档到 input2（带版式/占位符的模板）")

        src = load_docx_bytes(src_ref, api_base, api_key, "源文档")
        tpl = load_docx_bytes(tpl_ref, api_base, api_key, "模板文档")

        # 主路径：规则 + LLM（对齐原站）→ 写回；Aspose 可用时复用同一映射
        out_bytes, stats = run_template_fill(
            src,
            tpl,
            use_ai=use_ai,
            llm_key=llm_key,
            llm_base=llm_base,
            llm_model=llm_model,
            out_format=fmt,
        )
        out_fmt = stats["format"]
        filled_count = stats["filled"]
        engine = stats["engine"]

        mime = (
            "application/pdf"
            if out_fmt == "pdf"
            else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        uploaded = _upload_result(
            out_bytes, "filled.%s" % out_fmt, mime, api_base, api_key
        )
        if uploaded:
            out_value = uploaded
        else:
            import base64

            out_value = "data:%s;base64,%s" % (
                mime,
                base64.b64encode(out_bytes).decode("utf-8"),
            )

        err = stats.get("llm_error") or ""
        ret = {
            "converted_data": out_value,
            "filled_count": str(filled_count),
            "llm_count": str(stats.get("llm_count") or 0),
            "output_format": out_fmt,
            "engine": engine,
            "error": err,
        }
        return ret
    except Exception as e:
        return {
            "converted_data": "ERROR: %s" % e,
            "filled_count": "0",
            "llm_count": "0",
            "output_format": "",
            "engine": "",
            "error": str(e),
        }
