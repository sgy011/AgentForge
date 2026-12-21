# -*- coding: utf-8 -*-
"""多智能体「要文件」意图判定 —— 含续作继承。

线上真实故障（2026-10-08 用户截图）：
上一轮已导出《计算机系统原理_系统学习讲义.docx》，用户接着说
「要有导航栏点击跳转相关知识」。本轮消息里没有 Word/HTML/导出 字样，
交付意图只看当轮 → 判成「用户没要文件」→ 执行层被明确要求「不要落盘」
→ 用户只拿到一段带目录的文字，**一个字都没产出**。

这里把「续作必须继承交付意图与格式」锁死，并覆盖几个容易误伤的反例。
"""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import cosight_bridge as B  # noqa: E402


# ---------------------------------------------------------------- 素材

_DOCX_NAME = "计算机系统原理_系统学习讲义.docx"


def _history_with_docx(name: str = _DOCX_NAME):
    return [
        {"role": "user", "content": "帮我整理成系统学习讲义"},
        {
            "role": "assistant",
            "content": (
                "已整理完成。\n\n## 最终文档\n\n已生成可直接下载的最终文件：\n\n"
                f"- `workspace/downloads/{name}`\n"
            ),
        },
    ]


_H_FOLLOWUP = _history_with_docx()


# ---------------------------------------------------------------- 硬证据回溯

def test_prior_documents_from_assistant_download_path():
    assert B._prior_documents(_H_FOLLOWUP) == [_DOCX_NAME]


def test_prior_documents_from_user_attachment():
    h = [
        {"role": "user", "content": "整理这份资料\n文件路径: /srv/ws/users/9/uploads/讲义.docx"},
        {"role": "assistant", "content": "好的，正在处理。"},
    ]
    assert B._prior_documents(h) == ["讲义.docx"]


def test_prior_documents_ignores_plain_chat():
    h = [
        {"role": "user", "content": "什么是注意力机制"},
        {"role": "assistant", "content": "注意力机制是一种加权求和的建模方式。"},
    ]
    assert B._prior_documents(h) == []


def test_prior_documents_only_looks_at_latest_turn_with_evidence():
    h = _history_with_docx() + [
        {"role": "user", "content": "谢谢"},
        {"role": "assistant", "content": "不客气。"},
    ]
    # 最近一轮没有产物，但再往前一轮有 —— 仍然算「上一轮交付过」
    assert B._prior_documents(h) == [_DOCX_NAME]


# ---------------------------------------------------------------- 续作判定

@pytest.mark.parametrize(
    "q",
    [
        "要有导航栏点击跳转相关知识",   # ← 线上原话
        "把第三章再补充些例题",
        "目录里加上锚点",
        "这份讲义改成双栏排版",
        "导出成word",
        "再加上封面和页码",
    ],
)
def test_doc_followup_positive(q):
    assert B._looks_like_doc_followup(q, _H_FOLLOWUP) is True


@pytest.mark.parametrize(
    "q",
    [
        "要有导航栏点击跳转相关知识",   # 没有历史 → 不能凭空当续作
        "这份讲义里的缓存是什么",       # 自足型提问，不需要落盘
        "今天AI新闻有哪些",             # 新闻简报是纯文本交付
        "keyword 提取算法怎么做",       # 「keyword」里的 word 不算文件词
    ],
)
def test_doc_followup_negative(q):
    assert B._looks_like_doc_followup(q, []) is False


def test_doc_followup_ask_is_not_action():
    """有历史也要拦住纯提问，否则每次追问都会白落一份盘。"""
    assert B._looks_like_doc_followup("这份讲义里的缓存是什么", _H_FOLLOWUP) is False
    assert B._looks_like_doc_followup("为什么要有导航栏", _H_FOLLOWUP) is False


# ---------------------------------------------------------------- 交付意图

def test_wants_export_on_followup_with_history():
    assert B._user_wants_export_files("要有导航栏点击跳转相关知识", _H_FOLLOWUP) is True


def test_wants_export_off_without_history():
    assert B._user_wants_export_files("要有导航栏点击跳转相关知识", []) is False


@pytest.mark.parametrize(
    "q",
    [
        "修改一下上传的文档，要求统一黑色",
        "修改一下上传的文档，要求统一黑色\n文件路径: workspace/uploads/讲义.docx",
        "把返回的文档改成黑色字体",
        "调整一下这份文档的排版",
    ],
)
def test_wants_export_on_edit_uploaded_or_returned_doc(q):
    """改上传/返回文档未写「导出」也必须交回文件。"""
    assert B._is_edit_uploaded_or_returned_doc(q, []) is True
    assert B._user_wants_export_files(q, []) is True
    fmt, exts = B._export_formats_for_question(q, [])
    assert ".docx" in exts
    assert fmt


def test_edit_uploaded_with_attachment_prefers_docx():
    q = "修改一下上传的文档，要求统一黑色\n文件路径: workspace/uploads/讲义.docx"
    assert B._export_formats_for_question(q, []) == ("docx", (".docx",))


def test_edit_ask_about_upload_is_not_export():
    """纯提问不落盘。"""
    q = "上传的文档里缓存是什么"
    assert B._is_edit_uploaded_or_returned_doc(q, []) is False
    assert B._user_wants_export_files(q, []) is False


@pytest.mark.parametrize("q", ["导出成word", "给我一份html", "保存为文档"])
def test_wants_export_explicit_keywords(q):
    assert B._user_wants_export_files(q, []) is True


@pytest.mark.parametrize("q", ["导出成word", "只要word就行", "转成 Word 给我"])
def test_word_keyword_matches_next_to_chinese(q):
    """老实现用 ``\\bword\\b``：中文是 Unicode 词字符，边界判不出来，
    「导出成word」会被当成「没点名格式」。"""
    assert B._export_formats_for_question(q, []) == ("docx", (".docx",))


# ---------------------------------------------------------------- 格式继承

def test_formats_inherit_from_previous_turn():
    fmt, exts = B._export_formats_for_question("把第三章再补充些例题", _H_FOLLOWUP)
    assert fmt == "docx" and exts == (".docx",)


def test_formats_add_html_when_asking_for_navigation():
    """「点击跳转」是 HTML 的强项（左目录:右正文 + 锚点），上一轮只给 Word 时补一份。"""
    fmt, exts = B._export_formats_for_question("要有导航栏点击跳转相关知识", _H_FOLLOWUP)
    assert exts == (".docx", ".html") and fmt == "docx,html"


def test_formats_no_history_falls_back_to_both():
    assert B._export_formats_for_question("导出成文档", []) == ("html,docx", (".docx", ".html"))


def test_formats_empty_when_no_intent():
    assert B._export_formats_for_question("讲讲 Transformer", []) == ("", ())


# ---------------------------------------------------------------- 媒体增强：不要 Word

def test_media_augment_wants_zip_not_docx():
    q = "对上传图片做数据增强，每张生成 5 份\n文件路径: workspace/uploads/1.zip"
    assert B._is_media_convert_question(q) is True
    assert B._user_wants_export_files(q, []) is True
    assert B._export_formats_for_question(q, []) == ("zip", (".zip",))


def test_media_augment_not_doc_followup_even_with_prior_docx():
    """附件脚注含「文件路径」时，旧逻辑会误判续作并强要 .docx。"""
    q = "对上传图片做数据增强，每张生成 5 份\n文件路径: workspace/uploads/1.zip"
    assert B._looks_like_doc_followup(q, _H_FOLLOWUP) is False
    assert B._export_formats_for_question(q, _H_FOLLOWUP) == ("zip", (".zip",))


def test_file_path_attachment_alone_not_followup_hint():
    q = "帮我看看这个\n文件路径: workspace/uploads/a.png"
    assert B._looks_like_doc_followup(q, _H_FOLLOWUP) is False


def test_document_scan_expects_pdf_not_docx_html():
    q = "把这张证书扫描成 PDF\n文件路径: workspace/uploads/cert_fixed.jpg"
    assert B._is_document_scan_question(q) is True
    assert B._looks_like_doc_followup(q, _H_FOLLOWUP) is False
    assert B._export_formats_for_question(q, _H_FOLLOWUP) == ("pdf", (".pdf",))
    assert B._export_formats_for_question(q, []) == ("pdf", (".pdf",))


def test_document_scan_word_when_explicit():
    q = "扫描成 Word 文档"
    assert B._export_formats_for_question(q, []) == ("docx", (".docx",))


def test_template_fill_only_docx_not_html():
    """按模板填写：只验收一份 Word，禁止默认 Word+HTML 一堆中间稿。"""
    q = "请按模板填写我上传的内容稿填充模板文档，尽量保留原版式"
    assert B._is_template_fill_question(q) is True
    assert B._user_wants_export_files(q, []) is True
    assert B._export_formats_for_question(q, []) == ("docx", (".docx",))


def test_table_scan_to_excel_not_pdf():
    """图片表格整理成 Excel：必须验收 .xlsx，不能误成影像 PDF。"""
    q = "把图片表格扫描出来整理成excel表格\n文件路径: workspace/uploads/paste-mv7rct22.png"
    assert B._is_table_excel_question(q) is True
    assert B._is_document_scan_question(q) is True
    assert B._export_formats_for_question(q, []) == ("xlsx", (".xlsx",))
    assert B._user_wants_export_files(q, []) is True


def test_scan_source_paths_collects_all_images():
    q = (
        "扫描图片内容整理成word文档\n"
        "文件路径: workspace/uploads/paste-mv7rs733.png\n"
        "文件路径: workspace/uploads/paste-mv7rsgob.png\n"
        "文件路径: workspace/uploads/paste-mv7rsnnn.png"
    )
    paths = B._scan_source_paths(q)
    assert len(paths) == 3
    assert paths[0].endswith("paste-mv7rs733.png")
    assert paths[2].endswith("paste-mv7rsnnn.png")
    assert B._export_formats_for_question(q, []) == ("docx", (".docx",))


def test_scan_tool_format_forces_scan_document():
    from services.cosight_bridge import _scan_tool_format

    fmt = _scan_tool_format()
    assert "scan_document" in fmt
    assert "execute_code" in fmt or "空转" in fmt
    # 已放宽硬性 1 步，改为技能包多步剧本
    assert "只允许 1 步" not in fmt


def test_strip_execute_code_invoke_dump():
    """线上泄漏：无 DSML 标签的 Summary: invoke name=\"execute_code\" …"""
    from services.cosight_bridge import (
        _extract_code_from_dsml_dump,
        _strip_dsml_tool_dump,
    )

    dump = (
        "文件已就绪。\n\n"
        "Summary: invoke name=\"execute_code\" parameter name=\"code\" string=\"true\" "
        "import os\ntarget = \"sandbox_probe.txt\"\n"
        "expected = \"PROBE_OK\\n1+2+3+...+100=\" + str(sum(range(1, 101)))\n"
        "print(expected)\n"
    )
    out = _strip_dsml_tool_dump(dump)
    assert "invoke name" not in out
    assert "parameter name" not in out
    assert "文件已就绪" in out

    exec_dump = (
        "交付完成。\n\n"
        "Executed the code below:\n```py\nprint(1)\n```\n"
        "> Executed Results:\n1\n"
    )
    out2 = _strip_dsml_tool_dump(exec_dump)
    assert "Executed the code below" not in out2
    assert "交付完成" in out2

    # 线上真实形态：竖线两侧带空格的 DSML + 代码围栏
    spaced = (
        'Summary: < | DSML | | calls> < | DSML | | invoke name="execute_code"> '
        '< | DSML | | parameter name="code" string="true">\n'
        "```python\nimport os\nprint('PROBE_OK')\n```\n"
        "</ | DSML | | parameter> </ | DSML | | invoke> </ | DSML | | calls>"
    )
    out3 = _strip_dsml_tool_dump(spaced)
    assert "DSML" not in out3.upper().replace(" ", "")
    assert "invoke" not in out3.lower()
    assert "import os" not in out3
    code = _extract_code_from_dsml_dump(spaced)
    assert "PROBE_OK" in code
    assert "import os" in code


def test_code_exec_export_prefers_txt():
    from services.cosight_bridge import (
        _export_formats_for_question,
        _user_wants_export_files,
    )

    q = "没有现成工具时用 execute_code 写 sandbox_probe.txt 并给出下载"
    assert _user_wants_export_files(q) is True
    fmt, exts = _export_formats_for_question(q)
    assert ".txt" in exts
    assert ".docx" not in exts


def test_strip_rework_and_plan_noise():
    from services.cosight_bridge import _strip_orchestration_noise

    leaked = (
        "Task: 【验收未通过·定向返工】上一轮执行已被交付验收拦截。\n"
        "用户原始需求：写 sandbox_probe.txt\n"
        "验收报告：no_export_file\n"
        "Plan Status: Plan: 用 Python 生成文件\n"
        "Progress: 2/2 steps completed (100.0%)\n"
        "Steps:\n"
        "Step0: [✓] 已生成 sandbox_probe.txt\n"
        "Notes: 内容正确\n"
    )
    out = _strip_orchestration_noise(leaked)
    assert "验收未通过" not in out
    assert "Plan Status" not in out
    assert "Step0" not in out


def test_repair_code_exec_txt(tmp_path, monkeypatch):
    from services import cosight_bridge as cb

    monkeypatch.setattr(
        "config.user_download_dir",
        lambda uid: tmp_path / "dl",
    )
    q = "用 Python 生成 sandbox_probe.txt，首行 PROBE_OK，次行 1+2+3+...+100="
    pubs = cb._repair_code_exec_txt(q, tmp_path / "ws", user_id=1)
    assert pubs
    p = tmp_path / "dl" / "sandbox_probe.txt"
    assert p.is_file()
    text = p.read_text(encoding="utf-8")
    assert "PROBE_OK" in text
    assert "5050" in text


def test_code_exec_reply_ignores_old_docx(tmp_path, monkeypatch):
    """代码执行终稿不得挂上历史调查报告 Word。"""
    from services import cosight_bridge as cb

    dl = tmp_path / "dl"
    dl.mkdir()
    (dl / "AI近期新闻与项目调查报告_20261021.docx").write_bytes(b"PK\x03\x04old")
    (dl / "sandbox_probe.txt").write_text("PROBE_OK\n1+2+3+...+100=5050\n", encoding="utf-8")
    monkeypatch.setattr("config.user_download_dir", lambda uid: dl)

    q = "用 Python 生成 sandbox_probe.txt 并给出下载"
    out = cb._prefer_code_exec_reply(
        tmp_path / "ws",
        user_id=1,
        since_ts=0.0,
        question=q,
        fallback_body="代码已在沙箱执行，文件已生成。",
    )
    assert "sandbox_probe.txt" in out
    assert "调查报告" not in out
    assert ".docx" not in out


def test_strip_dsml_and_prefer_scan_reply():
    from services.cosight_bridge import _prefer_scan_tool_reply, _strip_dsml_tool_dump

    dump = (
        "Summary: <|DSML|calls> <|DSML|invoke name=\"scan_document\">"
        "<|DSML|parameter name=\"input_path\">/x.jpg</|DSML|parameter>"
        "</|DSML|invoke></|DSML|calls>"
    )
    assert "scan_document" not in _strip_dsml_tool_dump(dump) or "DSML" not in _strip_dsml_tool_dump(dump)
    cleaned = _strip_dsml_tool_dump("已完成。\n\n" + dump)
    assert "DSML" not in cleaned
    assert "已完成" in cleaned

    reply = _prefer_scan_tool_reply(
        [
            {
                "tool": "scan_document",
                "ok": True,
                "result": {
                    "message": "已处理证书（certificate 增强）。格式：pdf。",
                    "filename": "cert_fixed_扫描.pdf",
                    "downloads": [{"filename": "cert_fixed_扫描.pdf"}],
                },
            }
        ]
    )
    assert "cert_fixed_扫描.pdf" in reply
    assert "/api/download/" in reply
    assert "workspace/downloads" not in reply

    # Excel + 内部预览图：回复只保留 xlsx，不出现空「下载：」或 _增强.jpg
    xlsx_reply = _prefer_scan_tool_reply(
        [
            {
                "tool": "scan_document",
                "ok": True,
                "result": {
                    "message": (
                        "已处理1页（photo 增强），版面结构保真 OCR 完成。"
                        "格式: xlsx。下载: paste_表格.xlsx、paste_增强.jpg"
                    ),
                    "filename": "paste_表格.xlsx",
                    "downloads": [
                        {"filename": "paste_表格.xlsx"},
                        {"filename": "paste_增强.jpg"},
                    ],
                },
            }
        ]
    )
    assert "paste_表格.xlsx" in xlsx_reply
    assert "/api/download/" in xlsx_reply
    assert "workspace/downloads" not in xlsx_reply
    assert "_增强" not in xlsx_reply
    assert re.search(r"- 下载：\s*$", xlsx_reply, re.M) is None


def test_scan_source_path_and_trace_has_file():
    from services.cosight_bridge import (
        _prune_tools_for_document_scan,
        _scan_source_path,
        _scan_trace_has_file,
    )

    q = "请把 `workspace/uploads/cert_fixed.jpg` 扫描成 PDF"
    assert "cert_fixed.jpg" in _scan_source_path(q)
    assert _scan_trace_has_file(
        [
            {
                "tool": "scan_document",
                "ok": True,
                "result": {"filename": "cert_fixed_扫描.pdf"},
            }
        ]
    )
    assert not _scan_trace_has_file(
        [{"tool": "scan_document", "ok": True, "result": {"message": "空"}}]
    )

    class _A:
        tools = [
            {"type": "function", "function": {"name": "execute_code"}},
            {"type": "function", "function": {"name": "scan_document"}},
            {"type": "function", "function": {"name": "deep_search"}},
            {"type": "function", "function": {"name": "mark_step"}},
        ]
        functions = {
            "execute_code": lambda: None,
            "scan_document": lambda: None,
            "deep_search": lambda: None,
            "mark_step": lambda: None,
        }

    a = _A()
    _prune_tools_for_document_scan(a)
    names = {(t.get("function") or {}).get("name") for t in a.tools}
    assert "scan_document" in names
    assert "mark_step" in names
    assert "execute_code" not in names
    assert "deep_search" not in names
    assert "execute_code" not in a.functions


# ---------------------------------------------------------------- 知识整理继承

def test_knowledge_organize_inherited_on_followup():
    assert B._is_knowledge_organize_question("要有导航栏点击跳转相关知识", _H_FOLLOWUP) is True


def test_knowledge_organize_not_inherited_without_history():
    assert B._is_knowledge_organize_question("要有导航栏点击跳转相关知识", []) is False


# ---------------------------------------------------------------- 落盘兜底

def test_ensure_final_documents_adopts_tool_written_file(workspace):
    """工具把 .docx 直接写进 downloads（工作目录里没有 .md 过程稿）时，
    也必须能认领成最终文档 —— 否则回复里既不列下载路径、验收也扫不到。"""
    from config import user_download_dir

    uid = 7788
    ws = workspace / "users" / str(uid) / "cosight" / "run_test"
    ws.mkdir(parents=True, exist_ok=True)
    src = ws / "速记宝典.docx"
    src.write_bytes(b"PK\x03\x04" + b"x" * 4096)

    docs = B._ensure_final_documents(
        ws, user_id=uid, question="导出成word", history=[], since_ts=0.0
    )
    assert docs == ["workspace/downloads/速记宝典.docx"], docs
    assert (Path(user_download_dir(uid)) / "速记宝典.docx").is_file()


def test_ensure_final_documents_no_files_returns_empty(workspace):
    uid = 7789
    ws = workspace / "users" / str(uid) / "cosight" / "run_empty"
    ws.mkdir(parents=True, exist_ok=True)
    assert B._ensure_final_documents(ws, user_id=uid, question="导出成word", history=[]) == []


def test_ensure_final_documents_followup_keeps_footer(workspace):
    """续作场景：历史里的 docx 让本轮仍然被认为要文件，兜底认领不能失效。"""
    uid = 7790
    ws = workspace / "users" / str(uid) / "cosight" / "run_followup"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / _DOCX_NAME).write_bytes(b"PK\x03\x04" + b"x" * 4096)

    docs = B._ensure_final_documents(
        ws,
        user_id=uid,
        question="要有导航栏点击跳转相关知识",
        history=_H_FOLLOWUP,
        since_ts=0.0,
    )
    assert docs, "续作必须仍然给出下载路径"
    assert docs[0].endswith(_DOCX_NAME)
