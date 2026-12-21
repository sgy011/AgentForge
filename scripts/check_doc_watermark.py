# -*- coding: utf-8 -*-
"""文档处理「执行达标」核验脚本（口径 2026-10-08：执行达标优先，水印可接受）。

背景
----
Aspose.Words 评估版在 ``Document()`` **加载**与 ``save()`` **保存**时都会注入水印
（「Evaluation Only. Created with Aspose.Words…」），先删后存无效。**用户已确认：
输出文档可以有水印**，验收标准是智能体执行达标（任务成功、槽位正确填写）。
因此默认 ASPOSE_ALLOW_EVAL=1，装了 aspose-words 就走 Aspose（识别/保真最强，
PDF 模板唯一路径）。

本脚本核验**执行达标**：
- fill：产出文件存在、槽位真的写入（filled_count > 0）
- merge：产出文件存在、合并数正确
水印只作提示（评估版引擎属正常），不再判 FAIL。
scan 子命令仍可用于盘点哪些历史产出带水印（信息性）。

用法
----
    # 1) 盘点：扫描已有产出里有没有 Aspose 水印（退出码 0=无 1=有）
    python scripts/check_doc_watermark.py scan [目录或文件...]

    # 2) 模板填表：跑真实业务链路，核验槽位写入
    python scripts/check_doc_watermark.py fill <源.docx> <模板.docx>

    # 3) 合并：跑真实业务链路，核验合并成功
    python scripts/check_doc_watermark.py merge <a.docx> <b.docx> [...]

    # 4) PDF 模板：核验原先报错的场景现在能正常交付
    python scripts/check_doc_watermark.py fill <源.docx> <模板.pdf>
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Aspose 评估版水印的特征串（大小写不敏感）
_WATERMARK_RE = re.compile(
    r"evaluation\s+only"
    r"|created\s+with\s+(an\s+)?aspose"
    r"|aspose\s+pty"
    r"|temporary-license"
    r"|products\.aspose\.com",
    re.I,
)

# 参与扫描的 OOXML 部件（正文 + 页眉页脚 + 脚注尾注 + 批注）
_TEXT_PARTS = (
    "word/document.xml",
    "word/comments.xml",
)
_TEXT_PART_RE = re.compile(
    r"^word/(header\d*|footer\d*|footnotes|endnotes|comments)\.xml$"
)


def _iter_text_parts(zf: zipfile.ZipFile) -> list[str]:
    out = []
    for n in zf.namelist():
        if n in _TEXT_PARTS or _TEXT_PART_RE.match(n):
            out.append(n)
    return sorted(out)


def find_watermark(hits_in: str | Path) -> list[str]:
    """返回该文件命中的水印特征串（空列表 = 干净）。非 docx 返回 []。"""
    p = Path(hits_in)
    if not p.is_file() or p.suffix.lower() != ".docx":
        return []
    found: list[str] = []
    try:
        with zipfile.ZipFile(p) as zf:
            for name in _iter_text_parts(zf):
                try:
                    xml = zf.read(name).decode("utf-8", "ignore")
                except Exception:
                    continue
                for m in _WATERMARK_RE.finditer(xml):
                    found.append(m.group(0))
    except zipfile.BadZipFile:
        return []
    # 去重保序
    return list(dict.fromkeys(x.lower() for x in found))


def _report(path: Path, label: str) -> bool:
    """水印提示（不判 FAIL）：评估版引擎带水印属口径内正常。"""
    wm = find_watermark(path)
    if wm:
        print("  提示 %s 带评估水印（%s…）—— 口径内可接受" % (label, wm[0]))
    else:
        print("  OK   %s 无水印" % label)
    return True


def cmd_scan(targets: list[str]) -> int:
    files: list[Path] = []
    for t in targets or ["workspace"]:
        p = Path(t)
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            files.extend(sorted(p.rglob("*.docx")))
    files = [f for f in files if "_clean" not in f.stem]
    if not files:
        print("没有可扫描的 .docx")
        return 0

    dirty = []
    for f in files:
        if find_watermark(f):
            dirty.append(f)
    print("扫描 %d 个 .docx，含水印 %d 个" % (len(files), len(dirty)))
    for f in dirty[:20]:
        print("  - %s" % f)
    if len(dirty) > 20:
        print("  ...（其余 %d 个略）" % (len(dirty) - 20))
    return 1 if dirty else 0


def _bootstrap(user_id: int) -> None:
    from services.codec_fix import ensure_zip_codecs

    ensure_zip_codecs()
    from config import bind_request_user

    bind_request_user(user_id)


def cmd_fill(src: str, tpl: str, user_id: int, use_llm: bool = True) -> int:
    _bootstrap(user_id)

    from services.doc_gateway import resolve_engine
    from tools.template_fill import fill_template

    print("=" * 74)
    print("模板填表核验（执行达标优先，水印可接受）")
    print("  源：%s" % src)
    print("  模板：%s" % tpl)
    print("  选用引擎：%s" % resolve_engine("fill"))

    res = fill_template(
        source_path=src,
        template_path=tpl,
        use_llm=use_llm,
        file_paths=[src, tpl],
    )
    out = Path(res.get("download_path") or "")
    print("  实际引擎：%s  写入槽位：%s/%s"
          % (res.get("engine"), res.get("filled_count"), res.get("slot_count")))
    print("  产出：%s" % out)

    ok = True
    if not out.is_file():
        print("  FAIL 没有产出文件")
        return 1
    ok &= _report(out, "填表产出")
    if (res.get("filled_count") or 0) <= 0:
        print("  FAIL 一个槽位都没填上（内容为空）—— 执行不达标")
        ok = False
    print("结论：%s" % ("填表执行达标 ✅" if ok else "存在问题 ❌"))
    return 0 if ok else 1


def cmd_merge(paths: list[str], user_id: int) -> int:
    _bootstrap(user_id)

    from services.doc_gateway import resolve_engine
    from tools.word_merge import merge_word_docs

    print("=" * 74)
    print("文档合并核验（执行达标优先，水印可接受）")
    for p in paths:
        print("  %s" % p)
    print("  选用引擎：%s" % resolve_engine("merge"))

    res = merge_word_docs(file_paths=list(paths))
    out = Path(res.get("download_path") or "")
    print("  实际引擎：%s  合并数：%s" % (res.get("engine"), res.get("merged_count")))
    print("  产出：%s" % out)

    ok = True
    if not out.is_file():
        print("  FAIL 没有产出文件")
        return 1
    ok &= _report(out, "合并产出")
    if (res.get("merged_count") or 0) < len(paths):
        print("  FAIL 合并数与输入不符 —— 执行不达标")
        ok = False
    print("结论：%s" % ("合并执行达标 ✅" if ok else "存在问题 ❌"))
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="文档处理产出水印核验")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="扫描已有 .docx 是否含水印")
    s.add_argument("targets", nargs="*", help="目录或文件，默认 workspace")

    f = sub.add_parser("fill", help="跑模板填表并检查产出")
    f.add_argument("source")
    f.add_argument("template")
    f.add_argument("--user", type=int, default=1)
    f.add_argument("--no-llm", action="store_true", help="只用规则映射，不调用模型")

    m = sub.add_parser("merge", help="跑文档合并并检查产出")
    m.add_argument("docs", nargs="+")
    m.add_argument("--user", type=int, default=1)

    args = ap.parse_args()
    if args.cmd == "scan":
        return cmd_scan(args.targets)
    if args.cmd == "fill":
        return cmd_fill(args.source, args.template, args.user, not args.no_llm)
    return cmd_merge(args.docs, args.user)


if __name__ == "__main__":
    raise SystemExit(main())
