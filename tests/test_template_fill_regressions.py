# -*- coding: utf-8 -*-
"""模板填充回归测试：锁住评测中修掉的 4 个缺陷。

来源：scripts/bench_aspose_templates.py 合成测试集实测。
每个用例对应一个已复现过的真实缺陷，改动前先跑它。
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docx import Document  # noqa: E402

from vendor.docx_template_fill import (  # noqa: E402
    _resolve_source_table_index,
    apply_mappings_to_template,
    scan_template_slots,
)

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _pxml(s: str):
    from docx.oxml import parse_xml

    return parse_xml(s)


def _bytes(doc: Document) -> bytes:
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _bookmark(par, pid: int, name: str) -> None:
    par._p.insert(0, _pxml(f'<w:bookmarkStart {W} w:id="{pid}" w:name="{name}"/>'))
    par._p.append(_pxml(f'<w:bookmarkEnd {W} w:id="{pid}"/>'))


def _out_text(b: bytes) -> str:
    import aspose.words as aw  # noqa: PLC0415

    doc = aw.Document(io.BytesIO(b))
    return doc.get_text().replace("\r", "\n")


def test_placeholder_replace_keeps_label():
    """缺陷1：raw 缺失回退成裸 label 时，不得把字段名一起吞掉。

    复现：「编写人：{{编写人}}」曾被写成「孙七：{{孙七}}」——
    标签「编写人」被替换，读者看不出这栏是什么。
    """
    doc = Document()
    doc.add_paragraph("编写人：{{编写人}}")
    tpl = _bytes(doc)

    slots = scan_template_slots(tpl)
    target = [s for s in slots if s.label == "编写人"]
    assert target, "未识别出「编写人」占位符"

    mappings = [
        {
            "slot_id": target[0].slot_id,
            "label": "编写人",
            "kind": "placeholder",
            # 故意不传 raw，模拟 raw 缺失的回退路径
            "value": "孙七",
            "confidence": 1.0,
        }
    ]
    out = _out_text(apply_mappings_to_template(tpl, mappings, min_confidence=0.0))
    assert "孙七" in out
    assert "编写人：" in out, f"字段名被吞掉了，实际输出：{out!r}"
    assert "{{" not in out, f"花括号残留，实际输出：{out!r}"


def test_underline_slot_not_skipped_when_bookmark_filled():
    """缺陷2：书签填上后，带字段名的下划线空栏不得被连带跳过。

    复现：`.{0,40}[:：]\\s*_{3,}$` 也会命中「实验名称：________」，
    导致综合实验报告里实验名称一栏永远填不上。
    """
    doc = Document()
    doc.add_paragraph("操作系统实验报告")
    doc.add_paragraph("实验名称：________")
    p = doc.add_paragraph("实验目的：")
    _bookmark(p, 1, "实验目的")
    doc.add_paragraph("")
    tpl = _bytes(doc)

    slots = scan_template_slots(tpl)
    by_kind = {s.kind: s for s in slots}
    assert "bookmark" in by_kind

    mappings = [
        {
            "slot_id": by_kind["bookmark"].slot_id,
            "label": by_kind["bookmark"].label,
            "kind": "bookmark",
            "value": "掌握调度原理",
            "confidence": 1.0,
        }
    ]
    ul = [s for s in slots if "实验名称" in s.label]
    assert ul, f"未识别下划线空栏，检出槽位：{[s.label for s in slots]}"
    mappings.append(
        {
            "slot_id": ul[0].slot_id,
            "label": ul[0].label,
            "kind": "placeholder",
            "raw": ul[0].raw,
            "value": "进程调度模拟",
            "confidence": 1.0,
        }
    )
    out = _out_text(apply_mappings_to_template(tpl, mappings, min_confidence=0.0))
    assert "进程调度模拟" in out, f"下划线空栏未被填充：{out!r}"
    assert "实验名称：" in out, f"只填了值、丢了字段名：{out!r}"


def test_source_table_index_falls_back_to_same_index():
    """缺陷3：模板表与源表序号相同、列标题对不上时，应回退到序号对应。

    复现：此前直接返回 0（无对应表），导致「1 模板表 ↔ 1 源表」时整表填不上。
    """
    src = Document()
    t = src.add_table(rows=2, cols=2)
    t.cell(0, 0).text = "项目名称"
    t.cell(0, 1).text = "智能文档处理平台"
    t.cell(1, 0).text = "负责人"
    t.cell(1, 1).text = "王五"
    src_b = _bytes(src)

    tpl = Document()
    tt = tpl.add_table(rows=2, cols=2)
    tt.cell(0, 0).text = "项目名称"
    tt.cell(0, 1).text = ""
    tt.cell(1, 0).text = "负责人"
    tt.cell(1, 1).text = ""
    tpl_b = _bytes(tpl)

    from vendor.docx_template_fill import extract_table_grids_from_docx

    sg = extract_table_grids_from_docx(src_b)
    tg = extract_table_grids_from_docx(tpl_b)
    tpl_by_idx = {g.table_index: g for g in tg}
    resolved = _resolve_source_table_index(tg[0].table_index, tpl_by_idx, sg)
    assert resolved == sg[0].table_index, "同序号源表未被解析出来"


def test_no_false_positive_blank_marker():
    """缺陷4a：抽取器给空段落打的「(空白待填)」标记不算填充点。"""
    doc = Document()
    p = doc.add_paragraph("实验目的：")
    _bookmark(p, 1, "实验目的")
    doc.add_paragraph("")  # 空段落 → 抽取器会补 (空白待填)
    doc.add_paragraph("")
    labels = [s.label for s in scan_template_slots(_bytes(doc))]
    assert "(空白待填)" not in labels and "（空白待填）" not in labels, labels


def test_no_cross_paragraph_merged_slot():
    """缺陷4b：段落分隔符 \\r 被删掉会让段落粘连，产生跨段落的假槽位。

    复现：「课程名称：数据结构与算法」+「姓名：________」
    曾被拼成 '数据结构与算法姓名：________'。
    """
    doc = Document()
    doc.add_paragraph("课程名称：数据结构与算法")
    doc.add_paragraph("姓名：________")
    labels = [s.label for s in scan_template_slots(_bytes(doc))]
    bad = [l for l in labels if "数据结构与算法" in l and "姓名" in l]
    assert not bad, f"出现跨段落合并的假槽位：{bad}"
    assert any("姓名" in l for l in labels), f"下划线空栏反而没识别到：{labels}"


# ────────────────────────────────────────────────────────────────
# 缺陷 5 / 6：真实素材「实验七」实测发现的表格行数问题
# ────────────────────────────────────────────────────────────────


def _mk_table(doc, rows):
    t = doc.add_table(rows=len(rows), cols=max(len(r) for r in rows))
    for ri, r in enumerate(rows):
        for ci, v in enumerate(r):
            t.cell(ri, ci).text = v
    return t


def test_trim_keeps_filled_rows():
    """缺陷5：按源行数裁行时，不能把已经填好内容的行删掉。

    封面表是竖排「标签-值」（实验名称/姓名/学号/班级/日期），
    源表只有 1 行数据 → 曾被裁到 2 行，学号/班级/日期 整行丢失。
    """
    from vendor.docx_template_fill import (
        AsposeDocxProcessor,
        _trim_table_data_rows,
    )

    doc = Document()
    _mk_table(
        doc,
        [
            ["实验名称", "初探视觉问答（VQA）"],
            ["姓名", "张三"],
            ["学号", "24300000000"],
            ["班级", "人工智能243-2"],
        ],
    )
    b = _bytes(doc)
    proc = AsposeDocxProcessor()
    aw = proc._aw
    d = proc.load_document_bytes(b)
    # 目标只留 1 个数据行，但后 3 行都有值 → 一行都不许删
    _trim_table_data_rows(d, proc, table_index=1, data_row_count=1, header_rows=0)
    tbl = list(d.get_child_nodes(aw.NodeType.TABLE, True))[0].as_table()
    texts = [
        c.to_string(aw.SaveFormat.TEXT).strip()
        for r in tbl.rows
        for c in r.as_row().cells
    ]
    assert "24300000000" in texts, "有内容的行被裁掉了"
    assert "人工智能243-2" in texts, "有内容的行被裁掉了"


def test_label_value_table_exempt_from_row_sync():
    """缺陷5b：竖排标签-值表（header_cols>0）不参与「按源记录数」的行数同步。"""
    from vendor.docx_template_fill import (
        AsposeDocxProcessor,
        extract_table_grids_from_docx,
        _sync_tables_to_source,
    )

    doc = Document()
    _mk_table(
        doc,
        [
            ["实验名称", "初探视觉问答（VQA）"],
            ["姓名", ""],
            ["学号", ""],
            ["班级", ""],
            ["日期", ""],
        ],
    )
    b = _bytes(doc)
    tg = extract_table_grids_from_docx(b)
    # 源表只有 1 条记录（横排一行多字段）
    src = Document()
    _mk_table(
        src,
        [
            ["实验名称", "姓名", "学号", "班级", "日期"],
            ["初探视觉问答（VQA）", "张三", "24300000000", "人工智能243-2", "2026/5/00"],
        ],
    )
    sg = extract_table_grids_from_docx(_bytes(src))
    assert tg[0].header_cols >= 1, "模板应被识别为竖排标签-值表"

    proc = AsposeDocxProcessor()
    d = proc.load_document_bytes(b)
    _sync_tables_to_source(d, proc, template_grids=tg, source_grids=sg)
    tbl = list(d.get_child_nodes(proc._aw.NodeType.TABLE, True))[0].as_table()
    assert tbl.rows.count == 5, f"标签行被裁，只剩 {tbl.rows.count} 行"


def test_extra_source_rows_are_filled():
    """缺陷6：源数据行多于模板空行时，撑出来的行必须补上内容。

    槽位是在撑行之前扫的，新增行没有 slot；只 ensure 不补填 = 留一排空行。
    """
    from vendor.docx_template_fill import (
        AsposeDocxProcessor,
        extract_table_grids_from_docx,
        _ensure_table_data_rows,
        _fill_extra_rows_from_source,
    )

    # 模板：表头 + 1 个空数据行
    tpl = Document()
    _mk_table(tpl, [["图片", "问题", "模型答案", "置信度", "是否正确"], ["", "", "", "", ""]])
    tpl_b = _bytes(tpl)
    tg = extract_table_grids_from_docx(tpl_b)

    # 源：表头 + 2 条数据
    src = Document()
    _mk_table(
        src,
        [
            ["图片", "问题", "模型答案", "置信度", "是否正确"],
            ["1", "不准确", "Yes", "0.54", "否"],
            ["2", "无", "猫", "0.89", "是"],
        ],
    )
    sg = extract_table_grids_from_docx(_bytes(src))

    proc = AsposeDocxProcessor()
    d = proc.load_document_bytes(tpl_b)
    _ensure_table_data_rows(d, proc, table_index=1, data_row_count=2, header_rows=1)
    n = _fill_extra_rows_from_source(d, proc, template_grids=tg, source_grids=sg)
    assert n > 0, "没有补填任何单元格"

    tbl = list(d.get_child_nodes(proc._aw.NodeType.TABLE, True))[0].as_table()
    row2 = [
        c.to_string(proc._aw.SaveFormat.TEXT).strip() for c in tbl.rows[2].as_row().cells
    ]
    assert row2[:4] == ["2", "无", "猫", "0.89"], f"第 2 行未补填：{row2}"


# --------------------------------------------------------------------------
# 缺陷 5：两份文件都带「模板」字样时，_guess_roles 按体积乱猜 → 角色对调
#         （word/1 内容版 vs word 模板版同名，内容版更小 → 被当成模板 → 0 槽位）
# --------------------------------------------------------------------------
def test_guess_roles_keeps_order_when_both_look_like_templates(tmp_path):
    from tools.template_fill import _guess_roles

    a = tmp_path / "01_实验报告模板_内容稿.docx"
    b = tmp_path / "01_实验报告模板.docx"
    a.write_bytes(b"x" * 10)   # 故意更小
    b.write_bytes(b"x" * 5000)  # 故意更大
    src, tpl = _guess_roles(a, b)
    # 都含「模板」时尊重传入顺序（先源、后模板），不得按体积交换
    assert src == a
    assert tpl == b


def test_guess_roles_still_swaps_when_only_one_is_template(tmp_path):
    from tools.template_fill import _guess_roles

    a = tmp_path / "内容稿.docx"
    b = tmp_path / "某某模板.docx"
    a.write_bytes(b"x" * 5000)
    b.write_bytes(b"x" * 10)
    src, tpl = _guess_roles(a, b)
    assert src == a
    assert tpl == b


# --------------------------------------------------------------------------
# 缺陷 6：填表 LLM 调用未关思考 → 4096 token 全烧在 reasoning
#         → finish_reason=length、content='' → 「槽位识别到但一处都没写入」
# --------------------------------------------------------------------------
def test_template_fill_llm_disables_thinking(monkeypatch):
    """必须走 analysis_completion_kwargs（deepseek 下带 thinking:disabled）。"""
    from vendor.docx_template_fill import TemplateSlot, map_slots_with_llm

    captured: dict = {}

    class _FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)

            class _Msg:
                content = '[{"slot_id":"blank_line:1","value":"填好的内容","confidence":0.9}]'
                reasoning_content = None

            class _Ch:
                message = _Msg()
                finish_reason = "stop"

            class _Resp:
                choices = [_Ch()]

            return _Resp()

    class _FakeClient:
        class chat:
            completions = _FakeCompletions()

    slots = [
        TemplateSlot(
            slot_id="blank_line:1",
            kind="blank_line",
            label="结论",
            raw="结论：____",
            context="",
            table_index=0,
            row=0,
            col=0,
        )
    ]
    out = map_slots_with_llm(
        _FakeClient(), "deepseek-flash", slots, []
    )
    assert captured, "未调用 LLM"
    # 关键：max_tokens 要够大（4096 会被 reasoning 烧完），且必须带关思考的 extra_body
    assert captured["max_tokens"] >= 8192
    assert isinstance(captured.get("extra_body"), dict)
    assert out and out[0].value == "填好的内容"


# ---------------------------------------------------------------------------
# inline_blank（句内填空）规则兜底
# ---------------------------------------------------------------------------


def _sect(title: str, body: str):
    from vendor.docx_template_fill import SourceSection  # noqa: PLC0415

    return SourceSection(key=title, title=title, body=body)


def test_inline_blank_prefers_numeric_field_over_adjacent_person_field():
    """「提供不少于____P」不能取到同一行的联系人/电话。"""
    from vendor.docx_template_fill import _inline_blank_value  # noqa: PLC0415

    secs = [
        _sect("联系人", "联系人：王示例"),
        _sect("联系电话", "联系电话：0000-00000000"),
        _sect("算力资源不少于", "算力资源不少于：500"),
    ]
    raw = "1.基础设施。统筹建设市级智算中心，提供不少于____P 的算力资源，联系人：________，联系电话：____________。"
    assert _inline_blank_value("提供不少于", secs, {}, raw) == "500"


def test_inline_blank_person_slot_rejects_numeric_value():
    """「联系人____」不接受数字型候选。"""
    from vendor.docx_template_fill import _inline_blank_value  # noqa: PLC0415

    secs = [
        _sect("联系人", "联系人：王示例"),
        _sect("算力资源不少于", "算力资源不少于：500"),
    ]
    raw = "1.基础设施。提供不少于____P 的算力资源，联系人：________，联系电话：____________。"
    assert _inline_blank_value("联系人", secs, {}, raw) != "500"
    assert _inline_blank_value("联系电话", secs, {}, raw) != "500"


def test_inline_blank_keeps_time_prefix_label():
    """label 带时间前缀（「2026 年底前建成不少于」）也要能对上「建成示范场景数量」。"""
    from vendor.docx_template_fill import _inline_blank_value  # noqa: PLC0415

    secs = [_sect("建成示范场景数量", "建成示范场景数量：12")]
    raw = "二、会议强调，要坚持应用导向，聚焦政务、医疗、教育、制造等重点领域，2026 年底前建成不少于____个示范场景。"
    assert _inline_blank_value("2026 年底前建成不少于", secs, {}, raw) == "12"


def test_inline_blank_does_not_leak_other_sentence_field():
    """「每年遴选不少于____个」不能命中另一段落的「建成示范场景数量」。"""
    from vendor.docx_template_fill import _inline_blank_value  # noqa: PLC0415

    secs = [
        _sect("建成示范场景数量", "建成示范场景数量：10"),
        _sect("每年遴选典型应用场景数量", "每年遴选典型应用场景数量：20"),
    ]
    raw = "2.场景落地。每年遴选不少于____个典型应用场景并给予支持。"
    assert _inline_blank_value("每年遴选不少于", secs, {}, raw) == "20"


def test_inline_blank_amount_with_unit():
    """金额类空白取单一数值（1200），不能取到电话串。"""
    from vendor.docx_template_fill import _inline_blank_value  # noqa: PLC0415

    secs = [
        _sect("项目总投资", "项目总投资：1200"),
        _sect("联系电话", "联系电话：0000-00000000"),
    ]
    raw = "二、经费需求。项目总投资____万元，其中申请市级财政专项经费____万元，其余由我局自筹解决。"
    assert _inline_blank_value("项目总投资", secs, {}, raw) == "1200"


def test_unit_fit_rejects_phone_for_numeric_blank():
    from vendor.docx_template_fill import _unit_fit  # noqa: PLC0415

    raw = "提供不少于____P 的算力资源。"
    assert _unit_fit("500", raw, "提供不少于")[0] is True
    assert _unit_fit("0000-00000000", raw, "提供不少于")[0] is False
    assert _unit_fit("480,000", "总额____万元。", "总额")[0] is True


def test_value_shape_ok_rejects_date_for_person_slot():
    from vendor.docx_template_fill import _value_shape_ok  # noqa: PLC0415

    raw = "会议时间____，主持人____。"
    assert _value_shape_ok("2026 年 10 月 8 日上午 9:00", "主持人", raw) is False
    assert _value_shape_ok("2026 年 10 月 8 日", "成文日期", raw) is True


def test_inline_blank_scan_includes_table_rows():
    """表格里的句内空白（「实验日期：____ 年 ____ 月 ____ 日」）也要被扫成槽位。"""
    from vendor.docx_template_fill import scan_template_slots  # noqa: PLC0415

    doc = Document()
    tb = doc.add_table(rows=1, cols=1)
    tb.cell(0, 0).text = "实验日期：____ 年 ____ 月 ____ 日          指导教师：____________"
    raw = _bytes(doc)
    slots = scan_template_slots(raw)
    labels = [s.label for s in slots if s.kind == "inline_blank"]
    assert any("实验日期" in lb for lb in labels), labels
    assert any("指导教师" in lb for lb in labels), labels


def test_apply_inline_blank_fills_date_group_once():
    """日期组只填一次：整组替换成「YYYY 年 MM 月 DD 日」，不重复叠字。"""
    import aspose.words as aw  # noqa: PLC0415

    from vendor.aspose_docx_processor import AsposeDocxProcessor  # noqa: PLC0415
    from vendor.docx_template_fill import _apply_inline_blank  # noqa: PLC0415

    doc = Document()
    tb = doc.add_table(rows=1, cols=1)
    tb.cell(0, 0).text = "实验日期：____ 年 ____ 月 ____ 日          指导教师：____"
    proc = AsposeDocxProcessor()
    awdoc = proc.load_document_bytes(_bytes(doc))
    ok = _apply_inline_blank(
        awdoc, proc, "实验日期：", "实验日期：____ 年 ____ 月 ____ 日", "2026 年 09 月 18 日"
    )
    assert ok
    out = awdoc.get_text().replace("\r", "\n")
    assert "2026 年 09 月 18 日" in out
    assert out.count("年") == 1
    assert "____" not in out.split("指导教师")[0]


def _fill_inline_blank_prose(label: str, raw: str, value: str) -> str:
    """在普通段落上跑一次句内填空，返回产出正文。"""
    from vendor.aspose_docx_processor import AsposeDocxProcessor  # noqa: PLC0415
    from vendor.docx_template_fill import _apply_inline_blank  # noqa: PLC0415

    doc = Document()
    doc.add_paragraph(raw)
    proc = AsposeDocxProcessor()
    awdoc = proc.load_document_bytes(_bytes(doc))
    ok = _apply_inline_blank(awdoc, proc, label, raw, value)
    assert ok, f"inline blank 未命中：label={label!r} raw={raw!r}"
    return awdoc.get_text().replace("\r", "\n")


def test_inline_blank_strips_duplicated_label_in_value():
    """模板原句已带标签时，模型若把标签连同值一起返回，不得产生「X：X：值」。"""
    out = _fill_inline_blank_prose(
        "会议主题：", "会议主题：____", "会议主题：第三季度项目进度复盘"
    )
    assert "第三季度项目进度复盘" in out
    assert "会议主题：会议主题" not in out
    assert out.count("会议主题") == 1


def test_inline_blank_strips_duplicated_label_without_colon():
    """值以「标签+空格」开头时同样去重。"""
    out = _fill_inline_blank_prose("会议地点", "会议地点：____", "会议地点 会议室 A")
    assert "会议室 A" in out
    assert "会议地点：会议地点" not in out


def test_inline_blank_keeps_plain_value_untouched():
    """值本身不含标签时不得被误裁（防止过度剥离）。"""
    out = _fill_inline_blank_prose("会议主题：", "会议主题：____", "第三季度项目进度复盘")
    assert "会议主题：第三季度项目进度复盘" in out


def _fill_paragraph_placeholder(label: str, raw: str, value: str) -> str:
    """在普通段落上跑一次段落下划线空栏填充，返回产出正文。"""
    from vendor.aspose_docx_processor import AsposeDocxProcessor  # noqa: PLC0415
    from vendor.docx_template_fill import _apply_paragraph_placeholder  # noqa: PLC0415

    doc = Document()
    doc.add_paragraph(raw)
    proc = AsposeDocxProcessor()
    awdoc = proc.load_document_bytes(_bytes(doc))
    ok = _apply_paragraph_placeholder(awdoc, proc, label, raw, value)
    assert ok, f"placeholder 未命中：label={label!r} raw={raw!r}"
    return awdoc.get_text().replace("\r", "\n")


def test_paragraph_placeholder_strips_duplicated_label():
    """段落下划线空栏：模型把标签连值一起返回时，不得出现「X：X：值」。"""
    label = "会议主题：________________________________"
    out = _fill_paragraph_placeholder(
        label, label, "会议主题：第三季度项目进度复盘"
    )
    assert "第三季度项目进度复盘" in out
    assert "会议主题：会议主题" not in out
    assert out.count("会议主题") == 1


def test_paragraph_placeholder_keeps_plain_value():
    """段落下划线空栏：值不含标签时保持原样。"""
    label = "测试环境：________________________________"
    out = _fill_paragraph_placeholder(label, label, "预发布环境")
    assert "测试环境：预发布环境" in out


def test_paragraph_placeholder_numbered_prefix_strips_tail_label():
    """带序号前缀的整行 label（`6. 标签下划线：测试环境：____`）也要能去重。"""
    label = "6. 标签下划线：测试环境：____________"
    out = _fill_paragraph_placeholder(label, label, "测试环境：预发布环境")
    assert "6. 标签下划线：测试环境：预发布环境" in out
    assert "测试环境：测试环境" not in out


def test_paragraph_placeholder_strips_leading_bullet():
    """值带 markdown 列表符（`- 讨论内容：…`）时剥掉列表符与重复标签。"""
    label = "讨论内容：______________________________________"
    out = _fill_paragraph_placeholder(label, label, "- 讨论内容：各模块汇报进度")
    assert "讨论内容：各模块汇报进度" in out
    assert "- 讨论内容" not in out


def test_scan_recovers_blanks_dropped_by_aspose():
    """Aspose 的 text 抽取会丢掉纯下划线内容（抽成空段落），
    扫描器必须用 python-docx 补扫，否则这类空白永远成不了槽位。"""
    from vendor.docx_template_fill import scan_template_slots  # noqa: PLC0415

    doc = Document()
    doc.add_paragraph("以下占位符应被正确识别：____。")
    doc.add_paragraph("补充内容 A：____")
    slots = scan_template_slots(_bytes(doc))
    labels = [s.label for s in slots]
    assert any("应被正确识别" in lb for lb in labels), labels
    assert any("补充内容 A" in lb for lb in labels), labels
