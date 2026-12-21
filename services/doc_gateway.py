# -*- coding: utf-8 -*-
"""
文档处理分层双栈网关（方案 B）。

- 简单路径：python-docx（新建规范稿、简易合并、开源填表）
- 保真路径：Aspose.Words（多节合并、复杂模板填表、docx→PDF）
- DOC_ENGINE=auto|python_docx|aspose
- ASPOSE_WORDS_LICENSE=许可证文件路径（可选）
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from urllib.parse import quote

from config import (
    ASPOSE_ALLOW_EVAL,
    ASPOSE_WORDS_LICENSE,
    DOC_ENGINE,
    DOC_PDF_BACKEND,
    DOC_PDF_TIMEOUT,
    DOWNLOAD_DIR,
    LIBREOFFICE_BIN,
)
from tools.file_utils import ensure_unique, public_result, resolve_local_path, safe_stem

logger = logging.getLogger(__name__)

_license_applied = False
_license_ok: Optional[bool] = None
_license_error: str = ""

_libreoffice_bin: Optional[str] = None


def _find_libreoffice() -> str:
    """探测 LibreOffice 可执行文件（结果缓存）。"""
    global _libreoffice_bin
    if _libreoffice_bin is not None:
        return _libreoffice_bin
    candidates: List[str] = []
    if LIBREOFFICE_BIN:
        candidates.append(LIBREOFFICE_BIN)
    candidates += [
        "soffice",
        "libreoffice",
        "/usr/bin/soffice",
        "/usr/bin/libreoffice",
        "/usr/lib/libreoffice/program/soffice",
        "/opt/libreoffice/program/soffice",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    ]
    found = ""
    for cand in candidates:
        p = cand if os.path.isabs(cand) else (shutil.which(cand) or "")
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            found = p
            break
    _libreoffice_bin = found
    return found


def libreoffice_available() -> bool:
    return bool(_find_libreoffice())


def _as_list(files: Union[str, List[str]]) -> List[str]:
    if isinstance(files, list):
        return [str(x) for x in files if str(x).strip()]
    text = (files or "").strip()
    if not text:
        return []
    if "\n" in text:
        return [ln.strip() for ln in text.splitlines() if ln.strip()]
    if "|" in text:
        return [p.strip() for p in text.split("|") if p.strip()]
    if ";" in text:
        return [p.strip() for p in text.split(";") if p.strip()]
    return [text]


_aspose_spec_cache: Optional[bool] = None


def aspose_importable() -> bool:
    """
    只探测模块是否可导入，**不真正 import**。

    真正的 import 会拉起 ~160MB 的 .NET 运行时；而本函数仅用于选路，
    常驻 worker 里为了「问一下能不能用」就付出这么大的常驻内存不划算。
    """
    global _aspose_spec_cache
    if _aspose_spec_cache is not None:
        return _aspose_spec_cache
    ok = False
    try:
        import importlib.util

        ok = importlib.util.find_spec("aspose.words") is not None
    except Exception:
        ok = False
    _aspose_spec_cache = ok
    return ok


def apply_aspose_license() -> bool:
    """加载 ASPOSE_WORDS_LICENSE；无文件时返回 False（仍可评估版运行）。"""
    global _license_applied, _license_ok, _license_error
    if _license_applied:
        return bool(_license_ok)

    _license_applied = True
    path = (ASPOSE_WORDS_LICENSE or "").strip()
    if not path:
        _license_ok = False
        _license_error = "未配置 ASPOSE_WORDS_LICENSE"
        return False
    lic_path = Path(path)
    if not lic_path.is_file():
        _license_ok = False
        _license_error = f"许可证文件不存在: {lic_path}"
        logger.warning(_license_error)
        return False
    try:
        import aspose.words as aw  # type: ignore

        lic = aw.License()
        lic.set_license(str(lic_path))
        _license_ok = True
        _license_error = ""
        logger.info("Aspose.Words license applied: %s", lic_path)
        return True
    except Exception as e:
        _license_ok = False
        _license_error = str(e)
        logger.warning("Aspose.Words license failed: %s", e)
        return False


def aspose_ready_for_output() -> bool:
    """可对外交付时是否允许走 Aspose：已安装且（有正式许可证 或 显式允许评估版）。"""
    if not aspose_importable():
        return False
    if apply_aspose_license():
        return True
    return bool(ASPOSE_ALLOW_EVAL)


def aspose_licensed_for_output() -> bool:
    """
    是否「已安装 **且** 有正式许可证」。

    仅用于 docx→PDF 的保真优先级排序（有证 Aspose > LibreOffice > 评估版）。
    注意（2026-10-08 口径）：**不要**再拿它当 merge/fill 的闸门 ——
    智能体执行达标优先，评估版水印可接受；误当闸门会让装了 aspose-words
    的机器白白降级到弱得多的 python-docx 路径，甚至让 PDF 模板任务直接报错。
    """
    return aspose_importable() and apply_aspose_license()


def resolve_engine(task: str = "merge") -> str:
    """
    返回实际引擎名：aspose | python_docx
    task: merge | fill | pdf | create
    """
    mode = (DOC_ENGINE or "auto").strip().lower()
    if mode in ("python", "python-docx", "python_docx", "docx"):
        return "python_docx"
    if mode in ("aspose", "aspose_words", "aw"):
        if not aspose_importable():
            raise RuntimeError(
                "DOC_ENGINE=aspose 但未安装 aspose-words。"
                "请执行: python -m pip install aspose-words"
            )
        apply_aspose_license()
        if not _license_ok and not ASPOSE_ALLOW_EVAL:
            raise RuntimeError(
                "DOC_ENGINE=aspose 但未配置有效 ASPOSE_WORDS_LICENSE。"
                "请配置正式许可证，或临时设 ASPOSE_ALLOW_EVAL=1（评估版会带水印）。"
            )
        return "aspose"

    # auto 分支
    if task == "pdf":
        return resolve_pdf_engine()

    # merge/fill 产出 .docx，评估版 Aspose 会带「Evaluation Only...」水印 ——
    # 但执行达标优先（2026-10-08 口径）：Aspose 槽位识别/格式保真远强于
    # python-docx（开源路径实测简单素材也会零写入），水印可接受。
    # 默认（ASPOSE_ALLOW_EVAL=1）装了就走 Aspose；显式设 0（拒绝水印）
    # 才回退 python-docx。
    if task in ("merge", "fill"):
        if aspose_ready_for_output():
            return "aspose"
        return "python_docx"
    return "python_docx"


def resolve_pdf_engine() -> str:
    """
    docx→PDF 的后端选择：aspose | libreoffice | python_docx（=不可用）。

    优先级（DOC_PDF_BACKEND=auto）：
      1. Aspose + 正式许可证 —— 保真度最高
      2. LibreOffice —— 开源、无水印
      3. Aspose 评估版 —— 可用但 PDF 带水印
    """
    pref = (DOC_PDF_BACKEND or "auto").strip().lower()
    if pref in ("none", "off", "disabled", "false", "0"):
        return "python_docx"
    if pref == "libreoffice":
        if not libreoffice_available():
            raise RuntimeError(
                "DOC_PDF_BACKEND=libreoffice 但未找到 soffice。"
                "请安装 libreoffice-writer，或用 LIBREOFFICE_BIN 指定路径。"
            )
        return "libreoffice"
    if pref == "aspose":
        if not aspose_importable():
            raise RuntimeError(
                "DOC_PDF_BACKEND=aspose 但未安装 aspose-words。"
                "请执行: python -m pip install aspose-words"
            )
        apply_aspose_license()
        if not _license_ok and not ASPOSE_ALLOW_EVAL:
            raise RuntimeError(
                "DOC_PDF_BACKEND=aspose 但未配置有效 ASPOSE_WORDS_LICENSE。"
                "请配置正式许可证，或临时设 ASPOSE_ALLOW_EVAL=1（评估版会带水印）。"
            )
        return "aspose"

    # auto
    if aspose_licensed_for_output():
        return "aspose"
    if libreoffice_available():
        return "libreoffice"
    if aspose_ready_for_output():
        return "aspose"
    return "python_docx"


def engine_status() -> Dict[str, Any]:
    installed = aspose_importable()
    if installed:
        apply_aspose_license()
    cfg = (DOC_ENGINE or "auto").strip().lower()
    try:
        merge_eng = resolve_engine("merge")
    except Exception:
        merge_eng = "python_docx"
    ready = aspose_ready_for_output()
    lic_ok = bool(_license_ok)
    fill_eng = (
        "python_docx"
        if cfg in ("python", "python-docx", "python_docx", "docx") or not ready
        else "aspose"
    )
    try:
        pdf_eng = resolve_pdf_engine()
    except Exception:
        pdf_eng = "python_docx"
    lo_ok = libreoffice_available()
    return {
        "doc_engine_config": cfg or "auto",
        "aspose_installed": installed,
        "aspose_license_configured": bool((ASPOSE_WORDS_LICENSE or "").strip()),
        "aspose_license_ok": lic_ok,
        "aspose_license_error": _license_error or "",
        "aspose_allow_eval": bool(ASPOSE_ALLOW_EVAL),
        "aspose_ready_for_output": ready,
        "merge_engine": merge_eng,
        "fill_engine": fill_eng,
        "libreoffice_available": lo_ok,
        "pdf_engine": pdf_eng,
        # 无水印=有证的 Aspose 或 LibreOffice；评估版 Aspose 出的 PDF 一定带水印
        "pdf_watermark_free": pdf_eng == "libreoffice" or (pdf_eng == "aspose" and lic_ok),
        "pdf_available": pdf_eng in ("aspose", "libreoffice"),
    }


def _merge_python(paths: List[Path], output_name: str) -> dict:
    from docx.oxml.ns import qn
    from services.codec_fix import open_docx

    master = open_docx(paths[0])
    for p in paths[1:]:
        src = open_docx(p)
        master.add_page_break()
        for element in src.element.body:
            if element.tag == qn("w:sectPr"):
                continue
            master.element.body.append(element)

    name = (output_name or "merged.docx").strip()
    if not name.lower().endswith(".docx"):
        name += ".docx"
    out = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(name)}.docx")
    master.save(str(out))
    result = public_result(out)
    result["merged_count"] = len(paths)
    result["engine"] = "python_docx"
    result["engine_note"] = "简易合并（不保证复杂节属性/页眉页脚）"
    return result


def _merge_aspose(paths: List[Path], output_name: str) -> dict:
    import aspose.words as aw  # type: ignore

    apply_aspose_license()
    master = aw.Document(str(paths[0]))
    for p in paths[1:]:
        src = aw.Document(str(p))
        # KeepSourceFormatting：尽量保留源文档样式与节
        master.append_document(src, aw.ImportFormatMode.KEEP_SOURCE_FORMATTING)

    name = (output_name or "merged.docx").strip()
    if not name.lower().endswith(".docx"):
        name += ".docx"
    out = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(name)}.docx")
    master.save(str(out))
    try:
        from vendor.aspose_watermark_remover import remove_evaluation_watermark_bytes

        raw = out.read_bytes()
        cleaned = remove_evaluation_watermark_bytes(raw)
        if cleaned and cleaned != raw:
            out.write_bytes(cleaned)
    except Exception:
        pass

    result = public_result(out)
    result["merged_count"] = len(paths)
    result["engine"] = "aspose"
    result["engine_note"] = (
        "保真合并（KeepSourceFormatting）"
        + ("" if _license_ok else "；未加载正式许可证，评估版可能含水印")
    )
    result["aspose_license_ok"] = bool(_license_ok)
    return result


def merge_word_docs(
    file_paths: Union[str, List[str]],
    output_name: str = "merged.docx",
) -> dict:
    """按顺序合并多个 Word；auto 下优先 Aspose 保真合并。"""
    raw = _as_list(file_paths)
    if len(raw) < 2:
        raise ValueError("至少需要 2 个 Word 文件路径")
    resolved = [resolve_local_path(p) for p in raw]
    for p in resolved:
        if p.suffix.lower() != ".docx":
            raise ValueError(f"仅支持 .docx: {p}")

    engine = resolve_engine("merge")
    if engine == "aspose":
        try:
            return _merge_aspose(resolved, output_name)
        except Exception as e:
            logger.warning("Aspose merge failed, fallback python_docx: %s", e)
            if (DOC_ENGINE or "").lower() in ("aspose", "aspose_words", "aw"):
                raise
            result = _merge_python(resolved, output_name)
            result["engine_fallback_from"] = "aspose"
            result["engine_fallback_reason"] = str(e)
            return result
    return _merge_python(resolved, output_name)


def fill_word_template(
    source_path: str = "",
    template_path: str = "",
    output_name: str = "",
    use_llm: bool = True,
    file_paths: Any = None,
) -> dict:
    """
    模板填表：经网关按 DOC_ENGINE 分流。
    - python_docx：tools.template_fill_docx
    - aspose / auto+已安装：vendor Aspose 填表
    """
    import re

    from tools.template_fill import _guess_roles
    from tools.template_fill_docx import fill_template_docx

    mode = (DOC_ENGINE or "auto").strip().lower()
    force_py = mode in ("python", "python-docx", "python_docx", "docx")
    force_aw = mode in ("aspose", "aspose_words", "aw")

    def _resolve_src_tpl() -> tuple[Path, Path]:
        paths: list[str] = []
        if file_paths:
            if isinstance(file_paths, str):
                text = file_paths.replace("，", ",").replace(";", ",").replace("\n", ",")
                paths = [x.strip() for x in re.split(r"[,|]", text) if x.strip()]
            elif isinstance(file_paths, (list, tuple)):
                paths = [str(x).strip() for x in file_paths if str(x).strip()]
        src_raw = (source_path or "").strip()
        tpl_raw = (template_path or "").strip()
        if (not src_raw or not tpl_raw) and len(paths) >= 2:
            src_raw, tpl_raw = paths[0], paths[1]
        if not src_raw or not tpl_raw:
            raise ValueError(
                "需要源文档与模板两个路径。source_path=已写内容的文档，"
                "template_path=模板文档（文件名常含「模板」）。"
            )
        src = resolve_local_path(src_raw)
        tpl = resolve_local_path(tpl_raw)
        return _guess_roles(src, tpl)

    # 与 resolve_engine("fill") 同口径：默认（ASPOSE_ALLOW_EVAL=1）装了 Aspose
    # 就走 Aspose（执行达标优先，评估水印可接受）；显式设 0 才回退 python-docx。
    if force_py or (not force_aw and not aspose_ready_for_output()):
        src, tpl = _resolve_src_tpl()
        # PDF 模板必须经 Aspose 转 Word；开源栈无法直接填 PDF
        need_pdf = (
            src.suffix.lower() == ".pdf"
            or tpl.suffix.lower() == ".pdf"
            or (src.is_file() and src.read_bytes()[:4] == b"%PDF")
            or (tpl.is_file() and tpl.read_bytes()[:4] == b"%PDF")
        )
        if need_pdf:
            if not aspose_importable():
                raise RuntimeError(
                    "模板或源是 PDF，需要先转成 Word 才能填表，但未安装 aspose-words。"
                    "请把模板/源另存为 .docx 后重试。"
                )
            if not apply_aspose_license() and not ASPOSE_ALLOW_EVAL:
                # 仅当显式设 ASPOSE_ALLOW_EVAL=0（主动拒绝水印）才会走到这里：
                # PDF 模板没有无水印的替代路径（LibreOffice 转换会把内容全塞
                # 文本框，槽位识别无从谈起），只能报错并给出指引。
                # 默认（=1）时 PDF 模板直接用评估版交付 —— 执行达标优先。
                raise RuntimeError(
                    "模板或源是 PDF：转 Word 需要 Aspose.Words，而当前 "
                    "ASPOSE_ALLOW_EVAL=0 且无正式许可证。PDF 模板没有无水印的"
                    "替代路径：请设 ASPOSE_ALLOW_EVAL=1（接受评估版水印）、"
                    "把模板/源另存为 .docx，或配置 ASPOSE_WORDS_LICENSE。"
                )
            apply_aspose_license()
            from tools.template_fill import fill_template_impl

            return fill_template_impl(
                source_path=str(src),
                template_path=str(tpl),
                output_name=output_name,
                use_llm=use_llm,
            )
        result = fill_template_docx(
            source_path=str(src),
            template_path=str(tpl),
            output_name=output_name,
            use_llm=use_llm,
        )
        result = dict(result)
        result["engine"] = result.get("engine") or "python_docx"
        if aspose_importable() and not apply_aspose_license() and not ASPOSE_ALLOW_EVAL:
            result["engine_note"] = (
                result.get("engine_note")
                or "未配置正式 Aspose 许可证，已用开源填表以避免评估水印"
            )
        return result

    if force_aw and not aspose_importable():
        raise RuntimeError(
            "DOC_ENGINE=aspose 但未安装 aspose-words。"
            "请执行: python -m pip install aspose-words"
        )
    if force_aw and not apply_aspose_license() and not ASPOSE_ALLOW_EVAL:
        raise RuntimeError(
            "DOC_ENGINE=aspose 但未配置有效 ASPOSE_WORDS_LICENSE。"
            "请配置正式许可证，或临时设 ASPOSE_ALLOW_EVAL=1（评估版会带水印）。"
        )

    apply_aspose_license()
    from tools.template_fill import fill_template_impl

    return fill_template_impl(
        source_path=source_path,
        template_path=template_path,
        output_name=output_name,
        use_llm=use_llm,
        file_paths=file_paths,
    )


def export_pdf(
    file_path: str,
    output_name: str = "",
) -> dict:
    """docx→PDF。后端由 resolve_pdf_engine() 决定（Aspose 有证 > LibreOffice > Aspose 评估版）。"""
    src = resolve_local_path(file_path)
    if src.suffix.lower() != ".docx":
        raise ValueError(f"仅支持 .docx 转 PDF: {src}")

    engine = resolve_engine("pdf")
    stem = safe_stem(output_name or src.stem)
    out = ensure_unique(DOWNLOAD_DIR / f"{stem}.pdf")

    if engine == "libreoffice":
        return _export_pdf_libreoffice(src, out)

    if engine != "aspose":
        raise RuntimeError(
            "转 PDF 需要 Aspose.Words 或 LibreOffice。请二选一："
            "pip install aspose-words，或安装 libreoffice-writer。"
        )

    try:
        import aspose.words as aw  # type: ignore
    except Exception as e:  # 探测通过但真实加载失败（缺系统依赖等）
        if libreoffice_available():
            logger.warning("Aspose 加载失败，改用 LibreOffice：%s", e)
            return _export_pdf_libreoffice(src, out)
        raise RuntimeError(f"Aspose.Words 加载失败：{e}")

    apply_aspose_license()
    doc = aw.Document(str(src))
    if not _license_ok:
        _strip_eval_watermark(doc, aw)
    doc.save(str(out), aw.SaveFormat.PDF)
    result = public_result(out)
    result["engine"] = "aspose"
    result["source"] = str(src)
    result["aspose_license_ok"] = bool(_license_ok)
    if not _license_ok:
        result["engine_note"] = "未加载正式许可证，评估版 PDF 会带 Aspose 水印"
    return result


def _strip_eval_watermark(doc: Any, aw: Any) -> None:
    """
    就地移除评估版注入的水印段落。

    注意：Aspose 在 Document() **加载时**注入水印段落，且 PDF **渲染时**还会再叠加一次，
    因此这里的清理对 .docx 有效、对 PDF 只是尽力而为（真要无水印请用 LibreOffice 或正式许可证）。
    """
    try:
        from vendor.aspose_watermark_remover import _strip_watermarks_in_document

        _strip_watermarks_in_document(doc, aw)
    except Exception as e:
        logger.warning("评估水印清理失败（忽略）：%s", e)


def _export_pdf_libreoffice(src: Path, out: Path) -> dict:
    """
    用 LibreOffice 无头模式把 .docx 转 PDF。

    每次调用分配独立 UserInstallation，避免并发转换抢同一个用户配置锁。
    """
    bin_path = _find_libreoffice()
    if not bin_path:
        raise RuntimeError("未找到 LibreOffice（soffice），无法转 PDF。")

    with tempfile.TemporaryDirectory(prefix="lo_pdf_") as td:
        profile = os.path.join(td, "profile")
        os.makedirs(profile, exist_ok=True)
        cmd = [
            bin_path,
            "--headless",
            "--norestore",
            "--invisible",
            f"-env:UserInstallation=file://{quote(profile)}",
            "--convert-to",
            "pdf",
            "--outdir",
            td,
            str(src),
        ]
        try:
            cp = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=max(30, DOC_PDF_TIMEOUT),
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                f"LibreOffice 转 PDF 超时（>{DOC_PDF_TIMEOUT}s）：{src.name}"
            )
        produced = Path(td) / (src.stem + ".pdf")
        if not produced.is_file():
            detail = (cp.stderr or cp.stdout or "").strip()[:300]
            raise RuntimeError(f"LibreOffice 转换失败：{detail or '未产出 PDF'}")
        shutil.move(str(produced), str(out))

    result = public_result(out)
    result["engine"] = "libreoffice"
    result["source"] = str(src)
    result["aspose_license_ok"] = False
    result["engine_note"] = "开源 LibreOffice 渲染，无评估水印"
    return result
