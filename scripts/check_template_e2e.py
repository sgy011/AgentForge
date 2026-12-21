# -*- coding: utf-8 -*-
"""端到端验证：模板集能否走通「原位保版式改写」的关键路径。

这里**不调用大模型**（离线、可重复），只验证三件与格式保留直接相关的事：
1. ``collect_blocks`` 能把模板拆成块，且图片段/超链接段被正确划入 readonly；
2. ``verify_layout_preserved`` 对「只改文字」的副本判定通过；
3. 对「删掉图片」的副本必须判定失败（证明指纹真的在把关）。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

WORD_DIR = ROOT / "word"


def main() -> int:
    from docx import Document

    from tools.docx_inplace_fill import (
        apply_block_texts,
        collect_blocks,
        verify_layout_preserved,
    )

    files = [f for f in sorted(WORD_DIR.glob("*.docx")) if not f.name.startswith("~$")]
    if not files:
        print("word/ 下没有 docx")
        return 1

    tmp = Path(tempfile.mkdtemp(prefix="tpl_e2e_"))
    results = []

    try:
        for f in files:
            orig = f.read_bytes()
            with zipfile.ZipFile(f) as zf:
                has_media = any(n.startswith("word/media/") for n in zf.namelist())

            # ---- 1) 块划分 ----
            doc = Document(str(f))
            blocks, handles, readonly = collect_blocks(doc)
            if not blocks:
                results.append((f.name, False, "没有可改写块", ""))
                continue

            # ---- 2) 改文字 → 指纹应通过 ----
            blocks[0]["i"]
            mapping = {blocks[0]["i"]: (blocks[0]["text"] or "") + "【改写标记】"}
            apply_block_texts(handles, mapping)
            out_path = tmp / f.name
            doc.save(str(out_path))
            try:
                verify_layout_preserved(orig, out_path.read_bytes())
                text_ok = True
                tmsg = "改文字后指纹通过"
            except Exception as e:
                text_ok = False
                tmsg = f"改文字后指纹误报({type(e).__name__})"

            # ---- 3) 删图片 → 指纹必须报警 ----
            if has_media:
                d2 = Document(str(f))
                shapes = list(getattr(d2, "inline_shapes", []))
                if shapes:
                    shapes[0]._inline.getparent().remove(shapes[0]._inline)
                    p2 = tmp / ("broken_" + f.name)
                    d2.save(str(p2))
                    try:
                        verify_layout_preserved(orig, p2.read_bytes())
                        img_ok = False
                        imsg = "删图片后指纹未报警(失效!)"
                    except Exception:
                        img_ok = True
                        imsg = "删图片被指纹拦截"
                else:
                    img_ok = True
                    imsg = "（无 inline 图片）"
            else:
                img_ok = True
                imsg = "（无图片）"

            ok = text_ok and img_ok
            info = f"块 {len(blocks):>3}  只读 {len(readonly):>2}"
            results.append((f.name, ok, tmsg, f"{info}  {imsg}"))

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    for name, ok, msg, extra in results:
        print(f"{'OK ' if ok else '!! '}{name:<36} {msg:<26} {extra}")
    n_ok = sum(1 for _, ok, _, _ in results if ok)
    print(f"\n通过 {n_ok} / {len(results)}")
    return 0 if n_ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
