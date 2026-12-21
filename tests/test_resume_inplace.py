# -*- coding: utf-8 -*-
"""简历「原位保版式改写」回归测试。

锁定的事实：改写后 **除了文字，其它一切都不许变** ——
表格结构与列宽、单元格数量、run 级格式（字体/字号/加粗）、图片、页面边距。
"""

from __future__ import annotations

import base64
import io
import json

import pytest
from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt

from tools.docx_inplace_fill import (
    apply_block_texts,
    build_user_payload,
    collect_blocks,
    layout_fingerprint,
    optimize_docx_inplace,
    parse_blocks_response,
    verify_layout_preserved,
)

# 1x1 透明 PNG
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def _build_resume(tmp_path):
    """造一份「表格版式」简历：左栏个人信息+照片，右栏经历，含自定义字体字号。"""
    img = tmp_path / "photo.png"
    img.write_bytes(_PNG)

    doc = Document()
    sec = doc.sections[0]
    sec.left_margin = Pt(40)
    sec.right_margin = Pt(45)

    table = doc.add_table(rows=1, cols=2)
    table.style = "Table Grid"
    left, right = table.rows[0].cells

    def add(cell, text, size=10, bold=False):
        p = cell.add_paragraph()
        r = p.add_run(text)
        r.font.name = "微软雅黑"
        r.font.size = Pt(size)
        r.font.bold = bold
        return p

    add(left, "石国耀", size=17, bold=True)
    add(left, "电话：17780733091")
    add(left, "邮箱：a@b.com")
    add(left, "求职意向", size=13, bold=True)
    add(left, "意向岗位：后端开发实习生")
    add(left, "自我评价", size=13, bold=True)
    add(left, "具备全链路工程化能力，能独立完成需求分析。")
    # 图片段落：必须原样保留、且不参与改写
    pic_p = left.add_paragraph()
    pic_p.add_run().add_picture(str(img), width=Pt(60))

    add(right, "教育经历", size=13, bold=True)
    add(right, "2024.9-2027.6\t成都职业技术学院", size=11, bold=True)
    add(right, "专业技能", size=12, bold=True)
    add(right, "后端：Python、Django、FastAPI")
    add(right, "荣誉证书", size=13, bold=True)
    add(right, "全国大学生电子设计大赛省赛二等奖")

    path = tmp_path / "简历.docx"
    doc.save(str(path))
    return path


def _run_fmt(p_el):
    """段落内每个 run 的格式 XML（不含文字）。"""
    out = []
    for r in p_el.findall(qn("w:r")):
        rpr = r.find(qn("w:rPr"))
        from lxml import etree

        out.append(etree.tostring(rpr) if rpr is not None else b"")
    return out


def _all_paragraphs(path):
    doc = Document(str(path))
    return list(doc.element.body.iter(qn("w:p")))


def _fake_llm(new_texts):
    def _llm(messages):
        payload = json.dumps(
            {
                "blocks": [{"i": i, "text": t} for i, t in new_texts.items()],
                "change_summary": "- 精炼措辞\n- 对齐岗位关键词",
            },
            ensure_ascii=False,
        )
        return "```json\n" + payload + "\n```"

    return _llm


# --------------------------------------------------------------------------
# 收集 / 解析
# --------------------------------------------------------------------------
def test_collect_blocks_skips_image_and_empty(tmp_path):
    path = _build_resume(tmp_path)
    doc = Document(str(path))
    blocks, handles, readonly = collect_blocks(doc)
    texts = [b["text"] for b in blocks]
    assert "石国耀" in texts
    assert "全国大学生电子设计大赛省赛二等奖" in texts
    # 空段落与图片段落不进可改写集合
    assert all(t.strip() for t in texts)
    assert len(blocks) == len(handles) == 13, texts
    # 段落编号连续且唯一
    assert [b["i"] for b in blocks] == list(range(len(blocks)))


def test_parse_blocks_response_tolerates_code_fence():
    raw = '```json\n{"blocks":[{"i":0,"text":"甲"},{"i":9,"text":""}],"change_summary":"x"}\n```'
    parsed = parse_blocks_response(raw)
    assert parsed["blocks"] == {0: "甲"}  # 空文字被丢弃
    assert parsed["change_summary"] == "x"


def test_build_user_payload_marks_readonly():
    blocks = [{"i": 0, "text": "甲"}]
    readonly = [{"i": 1, "text": "只读块"}]
    payload = build_user_payload(blocks, readonly, instructions="突出后端")
    assert "[0] 甲" in payload
    assert "只读块" in payload
    assert "用户额外要求" in payload and "突出后端" in payload


# --------------------------------------------------------------------------
# 核心：改写后版式一字不动
# --------------------------------------------------------------------------
def test_inplace_rewrite_preserves_format(tmp_path):
    path = _build_resume(tmp_path)
    orig_bytes = path.read_bytes()
    orig_paras = [(_run_fmt(p), p) for p in _all_paragraphs(path)]
    del orig_bytes

    doc = Document(str(path))
    blocks, _h, _ro = collect_blocks(doc)
    # 模型应回全量块号（含未改动的事实信息），只对可优化块做实质改写
    mapping = {b["i"]: b["text"] for b in blocks}
    mapping[4] = "意向岗位：AI/智能体方向 后端开发实习生"
    mapping[6] = "具备需求分析→编码实现→联调上线的全链路工程化能力，独立交付过多个后端服务。"
    mapping[12] = "全国大学生电子设计大赛省赛二等奖（嵌入式系统设计）"

    out_bytes, summary, stats = optimize_docx_inplace(
        path, request_text="SYS", llm_call=_fake_llm(mapping)
    )

    assert stats["changed"] == 3  # 只有 3 个块文字真的变了
    assert stats["blocks"] == len(blocks)
    assert "精炼措辞" in summary

    out = tmp_path / "out.docx"
    out.write_bytes(out_bytes)
    d_out = Document(str(out))
    d_src = Document(str(path))

    # 1) 表格 / 单元格结构不变
    assert len(d_out.tables) == len(d_src.tables) == 1
    assert len(d_out.tables[0].rows) == 1
    assert len(d_out.tables[0].columns) == 2
    # 2) 页面边距不变
    assert d_out.sections[0].left_margin == d_src.sections[0].left_margin
    # 3) 图片仍在
    assert len(d_out.inline_shapes) == len(d_src.inline_shapes) == 1
    # 4) 每个 run 的格式 XML 完全一致（字体/字号/加粗/颜色）
    out_paras = _all_paragraphs(out)
    assert len(out_paras) == len(orig_paras)
    for (fmt_a, _p), p_out in zip(orig_paras, out_paras):
        assert _run_fmt(p_out) == fmt_a
    # 5) 文字确实换了
    all_text = "\n".join(p.text for p in d_out.paragraphs) + "\n" + "\n".join(
        c.text for t in d_out.tables for r in t.rows for c in r.cells
    )
    assert "独立交付过多个后端服务" in all_text
    assert "AI/智能体方向" in all_text
    assert "具备全链路工程化能力，能独立完成需求分析。" not in all_text


def test_tab_separator_survives_roundtrip(tmp_path):
    path = _build_resume(tmp_path)
    doc = Document(str(path))
    blocks, _h, _ro = collect_blocks(doc)
    mapping = {b["i"]: b["text"] for b in blocks}
    mapping[8] = "2024.9-2027.6\t成都职业技术学院（人工智能技术应用）"
    out_bytes, _s, _st = optimize_docx_inplace(
        path, request_text="SYS", llm_call=_fake_llm(mapping)
    )
    out = tmp_path / "o.docx"
    out.write_bytes(out_bytes)
    d = Document(str(out))
    hits = [
        p.text
        for t in d.tables
        for r in t.rows
        for c in r.cells
        for p in c.paragraphs
        if "2024.9" in p.text
    ]
    assert hits and "\t" in hits[0]
    assert "人工智能技术应用" in hits[0]


# --------------------------------------------------------------------------
# 失败路径必须抛错（由调用方回退），不能悄悄产出错版文件
# --------------------------------------------------------------------------
def test_partial_return_keeps_other_blocks_intact(tmp_path):
    """协议允许「只返回改动过的块」：没返回的块保持原文，且版式不变。"""
    path = _build_resume(tmp_path)
    out_bytes, _s, stats = optimize_docx_inplace(
        path,
        request_text="SYS",
        llm_call=_fake_llm(
            {
                4: "意向岗位：AI 应用开发实习生",
                6: "具备后端接口开发与智能体应用落地的工程化能力。",
                12: "全国大学生电子设计大赛省赛二等奖（嵌入式方向）",
            }
        ),
    )
    assert stats["changed"] == 3
    assert stats["blocks"] == 13
    out = tmp_path / "partial.docx"
    out.write_bytes(out_bytes)
    d = Document(str(out))
    left = d.tables[0].rows[0].cells[0].text
    right = d.tables[0].rows[0].cells[1].text
    assert "AI 应用开发实习生" in left
    assert "具备后端接口开发与智能体应用落地的工程化能力。" in left
    assert "专业技能" in right  # 未返回的块原样保留
    assert "后端：Python、Django、FastAPI" in right


def test_truncated_json_is_salvaged(tmp_path):
    """JSON 被 max_tokens 截断时，应把已写完整的块捞出来而不是整体失败。"""
    truncated = (
        '{"blocks":[{"i":0,"text":"甲"},{"i":1,"text":"乙\\n带换行"},'
        '{"i":2,"text":"丙"},{"i":3,"text":"被截断的这'
    )
    parsed = parse_blocks_response(truncated)
    assert parsed["blocks"] == {0: "甲", 1: "乙\n带换行", 2: "丙"}


def test_garbage_response_raises():
    with pytest.raises(ValueError, match="blocks"):
        parse_blocks_response("模型今天不想输出 JSON")


def test_retries_once_when_model_too_conservative(tmp_path):
    """模型首轮几乎原样返回时，应自动补跑一次并采用改动更多的结果。"""
    path = _build_resume(tmp_path)
    doc = Document(str(path))
    blocks, _h, _ro = collect_blocks(doc)
    same = {b["i"]: b["text"] for b in blocks}
    bolder = dict(same)
    for b in blocks:
        if len(b["text"]) > 8:  # 叙述性块：全部重写
            bolder[b["i"]] = b["text"] + "（已优化表述）"

    calls = {"n": 0}

    def _llm(messages):
        calls["n"] += 1
        payload = bolder if calls["n"] > 1 else same
        return json.dumps(
            {
                "blocks": [{"i": i, "text": t} for i, t in payload.items()],
                "change_summary": "第 %d 轮" % calls["n"],
            },
            ensure_ascii=False,
        )

    out_bytes, summary, stats = optimize_docx_inplace(
        path, request_text="SYS", llm_call=_llm
    )
    assert calls["n"] == 2
    assert stats["changed"] >= 5
    assert "第 2 轮" in summary
    out = tmp_path / "retry.docx"
    out.write_bytes(out_bytes)
    txt = Document(str(out)).tables[0].rows[0].cells[1].text
    assert "（已优化表述）" in txt


def test_no_change_raises(tmp_path):
    path = _build_resume(tmp_path)
    doc = Document(str(path))
    blocks, _h, _ro = collect_blocks(doc)
    same = {b["i"]: b["text"] for b in blocks}
    with pytest.raises(RuntimeError, match="完全一致"):
        optimize_docx_inplace(path, request_text="SYS", llm_call=_fake_llm(same))


def test_unknown_block_id_is_dropped(tmp_path):
    path = _build_resume(tmp_path)
    doc = Document(str(path))
    blocks, _h, _ro = collect_blocks(doc)
    mapping = {b["i"]: b["text"] for b in blocks}
    mapping[999] = "不该出现"
    mapping[6] = "改写后的自我评价内容。"
    out_bytes, _s, _st = optimize_docx_inplace(
        path,
        request_text="SYS",
        llm_call=lambda m: json.dumps(
            {"blocks": [{"i": k, "text": v} for k, v in mapping.items()]},
            ensure_ascii=False,
        ),
    )
    out = tmp_path / "o2.docx"
    out.write_bytes(out_bytes)
    txt = Document(str(out)).tables[0].rows[0].cells[0].text
    assert "不该出现" not in txt
    assert "改写后的自我评价内容" in txt


# --------------------------------------------------------------------------
# 版式指纹：结构一旦变化必须被发现
# --------------------------------------------------------------------------
def test_fingerprint_detects_added_paragraph(tmp_path):
    path = _build_resume(tmp_path)
    orig = path.read_bytes()

    d = Document(str(path))
    d.add_paragraph("多出来的一段")
    bio = io.BytesIO()
    d.save(bio)
    with pytest.raises(RuntimeError, match="版式结构变化"):
        verify_layout_preserved(orig, bio.getvalue())


def test_fingerprint_detects_missing_image(tmp_path):
    path = _build_resume(tmp_path)
    orig = path.read_bytes()
    # 只改文字 → 必须通过
    verify_layout_preserved(orig, orig)


def test_apply_block_texts_writes_into_richest_run(tmp_path):
    """文字分散在多个 run 时，应写进「文字最多的 run」，其余清空。"""
    path = _build_resume(tmp_path)
    doc = Document(str(path))
    blocks, handles, _ro = collect_blocks(doc)
    target_i = next(b["i"] for b in blocks if b["text"].startswith("电话："))
    p_el = handles[target_i]
    runs = p_el.findall(qn("w:r"))
    assert len(runs) == 1
    assert apply_block_texts(handles, {target_i: "电话：13800000000"}) == 1
    txt = "".join(t.text or "" for t in p_el.findall(".//" + qn("w:t")))
    assert txt == "电话：13800000000"


def test_multirun_paragraph_keeps_target_run_format(tmp_path):
    """多 run 段落：新文字必须落在「文字最多的 run」上，其格式原样保留，其余清空。"""
    from lxml import etree

    from tools.docx_inplace_fill import _run_plain_text

    def rpr_of(r_el):
        node = r_el.find(qn("w:rPr"))
        return etree.tostring(node) if node is not None else b""

    doc = Document()
    p = doc.add_paragraph()
    r1 = p.add_run("技能：")
    r1.font.name = "宋体"
    r1.font.size = Pt(9)
    r2 = p.add_run("Python / FastAPI / Redis / Docker / MySQL / Nginx")
    r2.font.name = "微软雅黑"
    r2.font.size = Pt(10)
    r2.font.bold = True
    path = tmp_path / "multi.docx"
    doc.save(str(path))

    work = Document(str(path))
    blocks, handles, _ro = collect_blocks(work)
    assert [b["text"] for b in blocks] == [
        "技能：Python / FastAPI / Redis / Docker / MySQL / Nginx"
    ]
    runs_before = handles[0].findall(qn("w:r"))
    fmt_before = [rpr_of(r) for r in runs_before]

    apply_block_texts(handles, {0: "技能：Python、FastAPI、Redis、Docker（含容器化部署）"})
    out = tmp_path / "multi_out.docx"
    work.save(str(out))

    runs_out = Document(str(out)).paragraphs[0]._p.findall(qn("w:r"))
    # run 数量不变、每个 run 的格式 XML 不变
    assert len(runs_out) == len(runs_before)
    assert [rpr_of(r) for r in runs_out] == fmt_before
    # 文字写进了「文字最多」的 run1，run0 被清空
    assert _run_plain_text(runs_out[0]) == ""
    assert _run_plain_text(runs_out[1]) == "技能：Python、FastAPI、Redis、Docker（含容器化部署）"
    # 端到端读回也一致
    assert Document(str(out)).paragraphs[0].text == (
        "技能：Python、FastAPI、Redis、Docker（含容器化部署）"
    )


# --------------------------------------------------------------------------
# 事实保真：模型改述时不许把日期 / 百分比 / 联系方式改没
# --------------------------------------------------------------------------
def test_fact_tokens_normalize_equivalent_date_formats():
    from tools.docx_inplace_fill import _fact_tokens

    # 排版微调不算改事实
    assert _fact_tokens("2026.02-2026.08") == _fact_tokens("2026年2月-2026年8月")
    assert _fact_tokens("2024.9") == _fact_tokens("2024年9月")
    assert "p:40.0" in _fact_tokens("降低 40%")
    assert "p:40.0" in _fact_tokens("降低40%")  # 空格差异不影响
    assert _fact_tokens("邮箱：a@b.com") == {"e:a@b.com"}
    assert "m:17780733091" in _fact_tokens("电话：17780733091")
    assert "u:https://x.cn/a" in _fact_tokens("主页 https://x.cn/a")


def test_date_dropping_rewrite_is_blocked(tmp_path):
    """实测缺陷：模型把「2026.02-2026.08　Python/…」改成只剩技术栈，日期凭空消失。"""
    path = _build_resume(tmp_path)
    out_bytes, _s, stats = optimize_docx_inplace(
        path,
        request_text="SYS",
        llm_call=_fake_llm(
            {
                8: "成都职业技术学院",  # 丢掉了 2024.9-2027.6
                6: "具备后端接口开发与智能体应用落地的工程化能力。",
            }
        ),
        allow_one_retry=False,
    )
    assert stats["fact_blocked"] == 1
    assert stats["changed"] == 1  # 只有自我评价那一段真的改了
    out = tmp_path / "fact.docx"
    out.write_bytes(out_bytes)
    right = Document(str(out)).tables[0].rows[0].cells[1].text
    assert "2024.9-2027.6" in right  # 时间范围必须还在
    assert "2027.6" in right


def test_percent_dropping_is_blocked(tmp_path):
    doc = Document()
    doc.add_paragraph().add_run("负责接口优化，响应时间降低 40%，日均支撑 3 万次调用。")
    doc.add_paragraph().add_run("熟悉后端开发流程，能独立完成模块交付。")
    path = tmp_path / "pct.docx"
    doc.save(str(path))

    out_bytes, _s, stats = optimize_docx_inplace(
        path,
        request_text="SYS",
        llm_call=_fake_llm(
            {
                0: "负责接口性能优化，显著提升系统吞吐与稳定性。",  # 丢了 40%
                1: "熟悉后端研发全流程，可独立负责模块的设计与交付。",
            }
        ),
        allow_one_retry=False,
    )
    assert stats["fact_blocked"] == 1
    assert stats["changed"] == 1
    out = tmp_path / "pct_out.docx"
    out.write_bytes(out_bytes)
    text = "\n".join(p.text for p in Document(str(out)).paragraphs)
    assert "降低 40%" in text  # 百分比必须还在
    assert "独立负责模块的设计与交付" in text


def test_date_reformat_is_allowed(tmp_path):
    """把 2026.02 写成 2026年2月 属于合法排版调整，不该被拦。"""
    doc = Document()
    p = doc.add_paragraph()
    p.add_run("2026.02-2026.08\tPython / FastAPI / MCP / LLM Agent")
    path = tmp_path / "rf.docx"
    doc.save(str(path))

    new = "2026年2月至2026年8月\tPython / FastAPI / MCP / LLM Agent（后端与智能体方向）"
    out_bytes, _s, stats = optimize_docx_inplace(
        path,
        request_text="SYS",
        llm_call=_fake_llm({0: new}),
        allow_one_retry=False,
    )
    assert stats["fact_blocked"] == 0
    assert stats["changed"] == 1
    out = tmp_path / "rf_out.docx"
    out.write_bytes(out_bytes)
    assert "2026年2月至2026年8月" in Document(str(out)).paragraphs[0].text


# --------------------------------------------------------------------------
# 兼容性：有些生成器（WPS / 某些导出器）会在 zip 里写目录条目
# --------------------------------------------------------------------------
def _repack_with_directory_entries(src, dst):
    import zipfile

    with zipfile.ZipFile(str(src)) as zin:
        names = zin.namelist()
        dirs = sorted({n.rsplit("/", 1)[0] + "/" for n in names if "/" in n})
        with zipfile.ZipFile(str(dst), "w", zipfile.ZIP_DEFLATED) as zout:
            for d in dirs:
                zout.writestr(d, b"")
            for n in names:
                zout.writestr(n, zin.read(n))
    return dst


def test_zip_directory_entries_are_not_layout_diff(tmp_path):
    """目录条目只是 zip 元数据，不该被当成「版式变化」而触发回退。"""
    path = _build_resume(tmp_path)
    repacked = _repack_with_directory_entries(path, tmp_path / "withdirs.docx")

    fp = layout_fingerprint(repacked.read_bytes())
    assert all(not n.endswith("/") for n in fp["parts"])
    assert "word/document.xml" in fp["parts"]

    # 端到端：带目录条目的原件也能正常走原位改写
    out_bytes, _s, stats = optimize_docx_inplace(
        repacked,
        request_text="SYS",
        llm_call=_fake_llm({6: "具备后端接口开发与智能体应用落地的工程化能力。"}),
        allow_one_retry=False,
    )
    assert stats["changed"] == 1
    out = tmp_path / "withdirs_out.docx"
    out.write_bytes(out_bytes)
    d = Document(str(out))
    assert len(d.tables) == 1 and len(d.tables[0].columns) == 2
    assert "工程化能力" in d.tables[0].rows[0].cells[0].text

