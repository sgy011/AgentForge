# -*- coding: utf-8 -*-
"""智能体「按模板编写文档」质量检测（批量）。

对 ``word/1``（素材）→ ``word``（模板）→ ``word/2``（成文）三件套逐份打分，
输出可直接判读的**质量报告**（每份文档 0–100 分 + 缺陷清单）。

检测维度（每个维度都是「可机检的事实」，不做主观判断）
------------------------------------------------------
1. **槽位覆盖**     模板里能识别的槽位，有多少条被真正填上（按 kind 分类统计）
2. **残留占位符**   产出里仍存在的 ``{{}}`` / ``${}`` / ``【】`` / ``<<>>`` / 长下划线
3. **内容保真**     素材里的有效数据行，有多少进了产出（漏了多少）
4. **拼接污染**     句内填空的典型脏结果：重复标签 / 重复量词 / 值里带 label / 长度失控
5. **版式保全**     产出与模板的部件表、图片、几何元素是否一致（版式没被破坏）
6. **素材泄漏**     产出里不应出现的「素材：…」抬头、`字段：值` 罗列式内容

用法::

    python scripts/qa_agent_fill_quality.py                 # 全部
    python scripts/qa_agent_fill_quality.py --only 10 13    # 指定
    python scripts/qa_agent_fill_quality.py --json out.json # 落盘机器可读结果
    python scripts/qa_agent_fill_quality.py --strict        # 有 P0 缺陷则以非零码退出
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TPL_DIR = ROOT / "word"
SRC_DIR = ROOT / "word" / "1"
OUT_DIR = ROOT / "word" / "2"

# 残留占位符形态（与扫描器口径一致）
PLACEHOLDER_RES = [
    (r"\{\{[^}]{1,40}\}\}", "双花括号"),
    (r"\$\{[^}]{1,40}\}", "美元花括号"),
    (r"【[^】]{1,20}】", "中文方括号"),
    (r"<<[^>]{1,20}>>", "双尖括号"),
    (r"_{4,}", "长下划线"),
]

# 拼接污染形态（每项必须有捕获组时才能用反向引用）
# 注：下划线残留单独由「空白未填」维度统计，不在此重复计分。
DIRTY_RES = [
    (r"([\u4e00-\u9fff]{2,12})[：:]\s*\1", "标签重复（「X：X」）"),
    (r"(个|万元|元|天|月|年|家|P)\s*\1", "量词重复（「个个」）"),
    (r"(不少于)\s*\1", "短语重复（「不少于不少于」）"),
]

# 素材抬头/罗列泄漏
LEAK_RES = [
    (r"素材[：:]", "素材抬头"),
    (r"^\s*-\s+", "要点列表符"),
]


@dataclass
class Defect:
    level: str      # P0 / P1 / P2
    kind: str       # 维度
    detail: str


@dataclass
class DocReport:
    name: str
    slot_total: int = 0
    slot_filled: int = 0
    slots_by_kind: dict = field(default_factory=dict)
    unfilled: list = field(default_factory=list)
    defects: list = field(default_factory=list)
    score: int = 100

    def add(self, level: str, kind: str, detail: str) -> None:
        self.defects.append(Defect(level, kind, detail))


# --------------------------------------------------------------------------
# 读取工具
# --------------------------------------------------------------------------
def _docx_text(path: Path) -> tuple[str, int, int]:
    """返回 (全文, 段落数, 表格数)。"""
    from docx import Document  # noqa: PLC0415

    d = Document(str(path))
    parts = [p.text for p in d.paragraphs]
    for t in d.tables:
        for r in t.rows:
            for c in r.cells:
                parts.append(c.text)
    return "\n".join(parts), len(d.paragraphs), len(d.tables)


def _layout_fingerprint(path: Path) -> dict:
    """版式指纹：部件表 / 图片 md5 / 元素标签序列。

    直接复用 ``tools/docx_inplace_fill.layout_fingerprint``，
    保证与项目既有「版式保全」判定完全同口径（含：
    过滤 ``/`` 结尾的 zip 目录条目、忽略行内文本节点、媒体哈希逐一比对）。
    """
    from tools.docx_inplace_fill import layout_fingerprint  # noqa: PLC0415

    try:
        return layout_fingerprint(path.read_bytes())
    except Exception as e:  # pragma: no cover
        return {"error": str(e), "parts": [], "media": {}, "tags": [], "geometry": []}


def _src_facts(path: Path) -> list[str]:
    """素材里的有效数据行（`字段：值` 与 `- 要点`）。"""
    text, _, _ = _docx_text(path)
    facts = []
    for line in text.splitlines():
        s = line.strip()
        if not s or "Aspose" in s:
            continue
        if re.match(r"^(?:素材|段落\d+|\（空白待填\）|\(空白待填\))", s):
            continue
        m = re.match(r"^([^：:\n]{1,20})[：:]\s*(\S.{0,80})$", s)
        if m:
            facts.append(m.group(2).strip())
            continue
        if s.startswith("- "):
            body = s[2:].strip()
            # 「- 字段：值」取「值」；否则整条
            m2 = re.match(r"^[^：:\n]{1,20}[：:]\s*(\S.{0,80})$", body)
            facts.append((m2.group(1) if m2 else body).strip())
    return [f for f in facts if len(f) >= 2]


def _scan_slots(tpl: Path):
    from vendor.docx_template_fill import scan_template_slots  # noqa: PLC0415

    return scan_template_slots(tpl.read_bytes())


def _template_prose(tpl: Path) -> str:
    """模板自身的正文（用于判断某条素材「模板里有没有落点」）。"""
    text, _, _ = _docx_text(tpl)
    return "\n".join(l for l in text.splitlines() if "Aspose" not in l)


def _hosted_facts(src_facts: list[str], tpl_prose: str, slots) -> tuple[list[str], list[str]]:
    """区分「模板能承载的素材」与「模板里没有落点的素材」。

    判定口径（保守，宁少报不误伤）：
    · 模板正文直接出现该值的前 6 字 → 可承载（说明模板里本就写了这句）
    · 该值能对应到某个**槽位的 label**（模板确有这个空要填）→ 可承载
    · 其余一律视为「模板没有落点」→ 不算智能体漏填
    """
    hosted, orphan = [], []
    # 槽位 label 归一到「字段名」形态，便于与素材值做对应
    slot_keys = set()
    for s in slots:
        for raw in (getattr(s, "label", "") or "", getattr(s, "raw", "") or ""):
            for k in re.findall(r"([\u4e00-\u9fff]{2,10})[：:]", raw):
                slot_keys.add(k)
            key = re.sub(r"[_…\s]+$", "", raw).rstrip("：:").strip()
            if key:
                slot_keys.add(key)
    for f in src_facts:
        if f[:6] and f[:6] in tpl_prose:
            hosted.append(f)
            continue
        if any(k and k in f for k in slot_keys):
            hosted.append(f)
            continue
        orphan.append(f)
    return hosted, orphan


# --------------------------------------------------------------------------
# 单份检测
# --------------------------------------------------------------------------
def check_one(stem: str) -> DocReport:
    tpl = TPL_DIR / f"{stem}.docx"
    src = SRC_DIR / f"{stem}.docx"
    out = OUT_DIR / f"{stem}.docx"
    rep = DocReport(name=f"{stem}.docx")

    if not out.exists():
        rep.add("P0", "产出缺失", f"未生成 {out.name}")
        rep.score = 0
        return rep

    out_text, out_paras, out_tables = _docx_text(out)
    out_body = "\n".join(
        l for l in out_text.splitlines() if "Aspose" not in l
    )

    # ---- 1) 槽位覆盖 ----
    slots = []
    try:
        slots = _scan_slots(tpl)
    except Exception as e:
        rep.add("P1", "槽位扫描", f"模板扫描失败：{e}")
    by_kind: dict[str, list[int]] = {}
    for s in slots:
        k = getattr(s, "kind", "?")
        probe = (getattr(s, "raw", "") or getattr(s, "label", "") or "").strip()
        # 判定「已填」：raw 整体不再原样出现，或 label 之后不再是纯空白
        still = bool(probe) and probe in out_body
        if k == "inline_blank" and probe:
            # 句内填空：允许「raw 的大骨架还在，但空白已被替换」
            still = bool(re.search(r"_{4,}", probe)) and bool(
                re.search(r"_{4,}", out_body)
            ) and probe in out_body
        by_kind.setdefault(k, [0, 0])
        by_kind[k][1] += 1
        if not still:
            by_kind[k][0] += 1
        else:
            rep.unfilled.append(f"[{k}] {(getattr(s, 'label', '') or '')[:36]}")
    rep.slot_total = len(slots)
    rep.slot_filled = sum(v[0] for v in by_kind.values())
    rep.slots_by_kind = {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_kind.items())}

    # ---- 2) 残留占位符 ----
    for pat, label in PLACEHOLDER_RES:
        hits = re.findall(pat, out_body)
        if hits:
            rep.add("P1", "残留占位符", f"{label} × {len(hits)}：{sorted(set(hits))[:3]}")

    # ---- 3) 内容保真（只算「模板能承载」的素材）----
    if src.exists():
        facts = _src_facts(src)
        hosted, orphan = _hosted_facts(facts, _template_prose(tpl), slots)
        miss = [f for f in hosted if f not in out_body and f[:12] not in out_body]
        if hosted:
            rate = (len(hosted) - len(miss)) / len(hosted)
            if rate < 0.7:
                rep.add(
                    "P0", "内容保真",
                    f"可承载素材仅 {rate:.0%} 进入产出，漏 {len(miss)}/{len(hosted)} 项：{miss[:3]}",
                )
            elif miss:
                rep.add(
                    "P1", "内容保真",
                    f"{len(miss)}/{len(hosted)} 项可承载素材未进产出：{miss[:3]}",
                )
        if orphan:
            rep.add(
                "P2", "内容保真",
                f"{len(orphan)} 项素材在模板中无落点（模板容量限制，非填表缺陷）",
            )
        rep.facts_total = len(hosted)  # type: ignore[attr-defined]
        rep.facts_missing = len(miss)  # type: ignore[attr-defined]

    # ---- 3b) 空白未填（模板本身含空白，但产出仍留空白）----
    tpl_blanks = len(re.findall(r"_{2,}", _template_prose(tpl)))
    out_blanks = len(re.findall(r"_{2,}", out_body))
    rep.tpl_blanks = tpl_blanks  # type: ignore[attr-defined]
    rep.out_blanks = out_blanks  # type: ignore[attr-defined]
    # 区分根因：模板里有空白、但扫描器**没识别成槽位** → 覆盖缺口（扫描器问题）；
    # 识别到了却没填上 → 填报失败。
    scanned_blank_slots = sum(
        1 for s in slots if re.search(r"_{2,}", getattr(s, "raw", "") or "")
    )
    if out_blanks:
        left = "全部" if out_blanks >= tpl_blanks else f"{out_blanks}/{tpl_blanks}"
        lvl = "P0" if out_blanks >= 2 else "P1"
        cause = (
            "空白未被扫描成槽位（覆盖缺口）"
            if scanned_blank_slots < tpl_blanks
            else "槽位已识别但未填充（填报失败）"
        )
        rep.add(
            lvl, "空白未填",
            f"产出仍留 {left} 处下划线空白（模板原 {tpl_blanks} 处；"
            f"扫描出 {scanned_blank_slots} 个含空白槽位）→ {cause}",
        )

    # ---- 4) 拼接污染 ----
    for pat, label in DIRTY_RES:
        for m in re.finditer(pat, out_body):
            frag = out_body[max(0, m.start() - 12) : m.end() + 12].replace("\n", " ")
            rep.add("P0", "拼接污染", f"{label}：「…{frag}…」")
    # 单段异常长（句内填空整段被替换的典型症状）
    for p in out_body.splitlines():
        if len(p) > 200 and re.search(r"[：:]", p):
            rep.add("P1", "段落失控", f"段落 {len(p)} 字（疑似整段替换）：{p[:60]}…")
            break

    # ---- 5) 版式保全（只判「填报是否破坏版式」）----
    #
    # 关键口径：产出经 Aspose 引擎过一遍，引擎自身会重排包结构 ——
    #   · 丢掉 `docProps/thumbnail.jpeg` / `word/stylesWithEffects.xml`（WPS 遗留部件）
    #   · 新增 `word/header*.xml` / `word/footer*.xml` + 水印图片（评估版水印）
    #   · settings.xml 增补兼容项 → 元素序列随之变化
    # 这些与「填表有没有写坏版式」无关，按项目口径**水印可接受**。
    # 因此这里只报「模板已有部件被删除」「已有图片被改动」这类真正的破坏；
    # 纯新增部件降级为 P2 备注，不参与扣分。
    try:
        fp_t, fp_o = _layout_fingerprint(tpl), _layout_fingerprint(out)
        if fp_t.get("error") or fp_o.get("error"):
            rep.add("P2", "版式保全", f"指纹比对跳过：{fp_t.get('error') or fp_o.get('error')}")
        else:
            dropped = sorted(set(fp_t["parts"]) - set(fp_o["parts"]))
            added = sorted(set(fp_o["parts"]) - set(fp_t["parts"]))
            # 引擎已知会丢的遗留部件 → 不算缺陷
            engine_drop = {
                n for n in dropped
                if n in ("docProps/thumbnail.jpeg", "word/stylesWithEffects.xml")
            }
            real_drop = [n for n in dropped if n not in engine_drop]
            if real_drop:
                rep.add("P0", "版式保全", f"模板部件丢失：{real_drop[:4]}")
            elif engine_drop or added:
                rep.add(
                    "P2", "版式保全",
                    f"引擎重排包结构（丢 {len(engine_drop)} 个遗留部件、新增 {len(added)} 个），"
                    "与填表无关，按项目口径可接受",
                )

            changed = [
                n for n in fp_t["media"]
                if n in fp_o["media"] and fp_t["media"][n] != fp_o["media"][n]
            ]
            if changed:
                rep.add("P0", "版式保全", f"模板原图片被改动：{changed[:4]}")
            new_media = sorted(set(fp_o["media"]) - set(fp_t["media"]))
            if new_media:
                rep.add(
                    "P2", "素材泄漏",
                    f"产出新增图片资源 {new_media[:3]}，通常为评估版水印，按项目口径可接受",
                )

            # 元素序列 / 几何：只在**减少**时才算破坏（增补来自引擎 settings/水印）
            if len(fp_o["tags"]) < len(fp_t["tags"]):
                rep.add(
                    "P0", "版式保全",
                    f"文档元素减少：{len(fp_t['tags'])} → {len(fp_o['tags'])}（版式被删减）",
                )
            if len(fp_o["geometry"]) < len(fp_t["geometry"]):
                rep.add(
                    "P0", "版式保全",
                    f"页面/表格几何项减少：{len(fp_t['geometry'])} → {len(fp_o['geometry'])}",
                )
    except Exception as e:
        rep.add("P2", "版式保全", f"指纹比对跳过：{e}")

    # ---- 6) 素材泄漏 ----
    for pat, label in LEAK_RES:
        hits = re.findall(pat, out_body, re.M)
        if label == "素材抬头" and hits:
            rep.add("P0", "素材泄漏", f"产出中残留「素材：」抬头 × {len(hits)}")
        if label == "要点列表符":
            n = len(hits)
            if n >= 5:
                rep.add("P1", "素材泄漏", f"产出中残留 {n} 条「- 」罗列式素材行")

    # ---- 计分 ----
    # P2 是「备注/可接受项」，不扣分；未填槽位按 kind 权重单独扣。
    pen = {"P0": 25, "P1": 8, "P2": 0}
    score = 100
    for d in rep.defects:
        score -= pen.get(d.level, 0)

    # 未填槽位：按 kind 权重扣（inline_blank/bookmark 权重高，table_cell 低）
    weights = {
        "bookmark": 6,
        "merge_field": 6,
        "placeholder": 5,
        "inline_blank": 5,
        "sdt": 4,
        "table_cell": 3,
    }
    lost = 0.0
    for k, (filled, total) in by_kind.items():
        lost += (total - filled) * weights.get(k, 3)
    score -= min(20, round(lost))
    rep.score = max(0, min(100, score))
    return rep


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def _stems(only: list[str] | None) -> list[str]:
    out = []
    for p in sorted(TPL_DIR.glob("*.docx")):
        if p.name.startswith("~$") or "附件" in p.name:
            continue
        if only and not any(p.stem.startswith(o) or o in p.stem for o in only):
            continue
        out.append(p.stem)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="智能体填表质量检测")
    ap.add_argument("--only", nargs="*", help="只检测指定编号（如 10 13）")
    ap.add_argument("--json", help="把结果写入 JSON")
    ap.add_argument("--strict", action="store_true", help="存在 P0 缺陷时返回非零码")
    args = ap.parse_args()

    stems = _stems(args.only)
    if not stems:
        print("没有可检测的文档")
        return 2

    reports = [check_one(s) for s in stems]

    W = 78
    print("=" * W)
    print("智能体「按模板编写文档」质量检测报告")
    print("=" * W)
    print(f"{'文档':38}{'槽位':>9}{'得分':>7}  缺陷")
    print("-" * W)
    p0 = p1 = p2 = 0
    for r in reports:
        for d in r.defects:
            if d.level == "P0":
                p0 += 1
            elif d.level == "P1":
                p1 += 1
            else:
                p2 += 1
        flag = "✅" if r.score >= 85 else ("⚠️" if r.score >= 60 else "❌")
        print(f"{flag} {r.name[:36]:36}{r.slot_filled:>4}/{r.slot_total:<4}{r.score:>7}")
    print("-" * W)

    total = sum(r.score for r in reports) / len(reports)
    print(f"平均分 {total:.1f}  |  P0 {p0}  P1 {p1}  P2 {p2}")

    # 逐份缺陷明细
    for r in reports:
        if not r.defects:
            continue
        print()
        print(f"### {r.name}  （{r.score} 分，槽位 {r.slots_by_kind}）")
        for d in sorted(r.defects, key=lambda x: x.level):
            print(f"   [{d.level}] {d.kind}：{d.detail}")
        if r.unfilled:
            print(f"   未填槽位 {len(r.unfilled)}：{r.unfilled[:6]}")

    if args.json:
        payload = {
            "average": round(total, 1),
            "summary": {"P0": p0, "P1": p1, "P2": p2},
            "docs": [
                {
                    **{k: v for k, v in asdict(r).items() if k != "defects"},
                    "facts_total": getattr(r, "facts_total", None),
                    "facts_missing": getattr(r, "facts_missing", None),
                    "defects": [asdict(d) for d in r.defects],
                }
                for r in reports
            ],
        }
        Path(args.json).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nJSON → {args.json}")

    if args.strict and p0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
