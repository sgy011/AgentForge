# -*- coding: utf-8 -*-
"""文件上传限制的回归测试。

两条主线：
1. 危险/超限的东西必须被拦住（可执行的、超限的、空文件、伪装类型的）；
2. 正常学习资料不能被误伤（.py/.js/.ipynb/.zip/.csv 都得能传）。
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import upload_policy as UP  # noqa: E402

MB = 1024 * 1024


def _item(name, size, head=None):
    return {"name": name, "size": size, "head": head or b""}


def _rejected(fn, *a, **kw):
    with pytest.raises(UP.Reject) as e:
        fn(*a, **kw)
    return e.value


# ─────────────────────────────────────────────── 正常文件不能误伤

@pytest.mark.parametrize("name", [
    "notes.pdf", "train.csv", "data.zip", "main.py", "app.js",
    "run.sh", "实验.ipynb", "讲义.docx", "photo.png", "报告.md",
    "模型.ipynb", "数据集合集.tar.gz",
])
def test_normal_learning_files_pass(name):
    UP.check_files([_item(name, 1024)], user_id=1)


def test_multiple_files_within_limit_pass():
    UP.check_files([_item(f"f{i}.txt", 1000) for i in range(5)], user_id=1)


# ─────────────────────────────────────────────── 数量 / 大小

def test_too_many_files_rejected(monkeypatch):
    monkeypatch.setattr(UP, "MAX_FILES", 3)
    r = _rejected(UP.check_files, [_item(f"f{i}.txt", 10) for i in range(4)])
    assert r.code == "too_many"
    assert r.status == 400


def test_single_file_too_big_rejected(monkeypatch):
    monkeypatch.setattr(UP, "MAX_FILE_MB", 1)
    r = _rejected(UP.check_files, [_item("big.zip", 2 * MB)])
    assert r.code == "file_too_big"
    assert r.status == 413


def test_total_too_big_rejected(monkeypatch):
    monkeypatch.setattr(UP, "MAX_FILE_MB", 100)
    monkeypatch.setattr(UP, "MAX_TOTAL_MB", 10)
    r = _rejected(UP.check_files, [_item(f"f{i}.zip", 4 * MB) for i in range(4)])
    assert r.code == "total_too_big"
    assert r.status == 413


def test_empty_file_rejected():
    r = _rejected(UP.check_files, [_item("空.csv", 0)])
    assert r.code == "empty_file"


def test_no_file_rejected():
    r = _rejected(UP.check_files, [])
    assert r.code == "no_file"


# ─────────────────────────────────────────────── 文件名

def test_name_traversal_rejected():
    r = _rejected(UP.check_files, [_item("..\\evil.txt", 100)])
    assert r.code == "bad_name"


def test_name_bad_chars_rejected():
    r = _rejected(UP.check_files, [_item('a<b>.txt', 100)])
    assert r.code == "bad_name"


def test_name_too_long_rejected(monkeypatch):
    monkeypatch.setattr(UP, "MAX_NAME_LEN", 20)
    r = _rejected(UP.check_files, [_item("a" * 40 + ".txt", 100)])
    assert r.code == "bad_name"


def test_safe_name_strips_dir_and_chars():
    assert UP.safe_name("../../etc/passwd") == "passwd"
    assert UP.safe_name('a:b<c>.txt') == "abc.txt"
    assert UP.safe_name("dir\\sub\\file.txt") == "file.txt"
    assert UP.safe_name("   ") == "upload"


def test_safe_name_keeps_chinese():
    assert UP.safe_name("机器学习笔记.md") == "机器学习笔记.md"


def test_safe_name_truncates(monkeypatch):
    monkeypatch.setattr(UP, "MAX_NAME_LEN", 20)
    out = UP.safe_name("很长的中文文件名" * 10 + ".txt")
    assert len(out) <= 20
    assert out.endswith(".txt")


# ─────────────────────────────────────────────── 扩展名

@pytest.mark.parametrize("name", [
    "virus.exe", "setup.msi", "x.dll", "run.bat", "a.ps1", "b.vbs",
    "shell.php", "page.aspx", "lib.so", "c.jsp",
])
def test_blocked_ext_rejected(name):
    r = _rejected(UP.check_files, [_item(name, 100)])
    assert r.code == "ext_blocked"


def test_py_js_sh_not_blocked():
    """本平台就是学这些的，上传环节不能禁；能不能运行由创作空间开关管。"""
    UP.check_files([_item("train.py", 100), _item("a.js", 100), _item("b.sh", 100)])


def test_allowlist_rejects_others(monkeypatch):
    monkeypatch.setattr(UP, "ALLOWED_EXTS", ("pdf", "docx"))
    UP.check_files([_item("a.pdf", 100)])
    r = _rejected(UP.check_files, [_item("a.zip", 100)])
    assert r.code == "ext_not_allowed"


def test_extra_blocked_from_env(monkeypatch):
    monkeypatch.setattr(UP, "blocked_exts", lambda: ("exe", "mp4"))
    r = _rejected(UP.check_files, [_item("v.mp4", 100)])
    assert r.code == "ext_blocked"


# ─────────────────────────────────────────────── 内容嗅探

def test_sniff_mismatch_rejected():
    r = _rejected(UP.check_files, [_item("fake.png", 100, head=b"MZ\x90\x00" * 8)])
    assert r.code == "sniff_mismatch"


def test_sniff_match_passes():
    UP.check_files([_item("real.png", 100, head=b"\x89PNG\r\n\x1a\n" + b"x" * 20)])


def test_sniff_skips_unknown_types():
    """未知扩展名不做嗅探，避免误伤（比如各种自定义数据集格式）。"""
    UP.check_files([_item("data.bin2", 100, head=b"\x00\x01\x02")])


def test_sniff_can_be_disabled(monkeypatch):
    monkeypatch.setattr(UP, "SNIFF_ON", False)
    UP.check_files([_item("fake.png", 100, head=b"MZ\x90\x00" * 8)])


def test_sniff_off_when_no_head():
    UP.check_files([_item("x.png", 100, head=b"")])


# ─────────────────────────────────────────────── 配额

def test_quota_exceeded(monkeypatch):
    monkeypatch.setattr(UP, "QUOTA_MB", 10)
    monkeypatch.setattr(UP, "used_bytes", lambda uid: 9 * MB)
    r = _rejected(UP.check_files, [_item("a.zip", 2 * MB)], user_id=7)
    assert r.code == "quota_exceeded"
    assert r.status == 413


def test_quota_ok_when_disabled(monkeypatch):
    monkeypatch.setattr(UP, "QUOTA_MB", 0)
    monkeypatch.setattr(UP, "used_bytes", lambda uid: 999 * MB)
    UP.check_files([_item("a.zip", 2 * MB)], user_id=7)


def test_quota_within_budget(monkeypatch):
    monkeypatch.setattr(UP, "QUOTA_MB", 10)
    monkeypatch.setattr(UP, "used_bytes", lambda uid: 2 * MB)
    UP.check_files([_item("a.zip", 3 * MB)], user_id=7)


# ─────────────────────────────────────────────── 杂项

def test_policy_shape():
    p = UP.policy()
    for k in ("max_file_mb", "max_files", "max_total_mb", "quota_mb",
              "allow_ext", "block_ext", "sniff"):
        assert k in p
    assert isinstance(p["block_ext"], list)
    assert "exe" in p["block_ext"]


def test_reject_as_dict():
    d = UP.Reject("x", "不行", 413).as_dict()
    assert d == {"ok": False, "error": "不行", "code": "x"}


def test_ext_of():
    assert UP.ext_of("a.PDF") == "pdf"
    assert UP.ext_of("noext") == ""
    assert UP.ext_of("archive.tar.gz") == "gz"


def test_defaults_are_sane():
    """防手滑：默认值不能把正常学习资料挡在门外。"""
    assert UP.MAX_FILE_MB >= 20
    assert UP.MAX_FILES >= 5
    assert UP.MAX_TOTAL_MB >= UP.MAX_FILE_MB


# ─────────────────────────────────── 上线口径：最多 10 个 / 单个 ≤300MB / 单次 ≤3000MB

def test_limits_are_ten_files_and_three_hundred_mb():
    """对外承诺的口径锁在这里，改默认值必须同步改这里和前端提示。"""
    assert UP.MAX_FILES == 10
    assert UP.MAX_FILE_MB == 300


def test_total_limit_allows_full_ten_files():
    """单次总量必须 ≥ 单文件上限，否则一个合法单文件都传不上去。"""
    assert UP.MAX_TOTAL_MB >= UP.MAX_FILE_MB
    assert UP.MAX_TOTAL_MB == UP.MAX_FILES * UP.MAX_FILE_MB == 3000


def test_yoloe_model_file_60mb_passes():
    """YOLO 系列 .pt 权重常在 50–200MB，50MB 上限会把模型转 ONNX 主路径堵死（回归）。"""
    UP.check_files([_item("yoloe-11s.pt", 60 * MB)], user_id=1)


def test_model_file_at_exact_cap_passes():
    """恰好 300MB 的模型文件应放行（边界值）。"""
    UP.check_files([_item("yoloe-11x.pt", 300 * MB)], user_id=1)


def test_model_file_over_cap_rejected_with_hint():
    """超过 300MB 的模型文件被拒，且提示里写清上限与自救办法。"""
    r = _rejected(UP.check_files, [_item("huge.pt", 301 * MB)])
    assert r.code == "file_too_big"
    assert "300" in r.message


def test_total_over_three_thousand_rejected():
    """10 个 301MB 会先被单文件拦下；改为单文件合法但合计超总量时应报总量。"""
    with __import__("pytest").MonkeyPatch.context() as mp:
        mp.setattr(UP, "MAX_FILE_MB", 500)
        mp.setattr(UP, "MAX_TOTAL_MB", 3000)
        r = _rejected(UP.check_files, [_item(f"f{i}.pt", 400 * MB) for i in range(10)])
    assert r.code == "total_too_big"
    assert "3000" in r.message


def test_eleventh_file_rejected_by_default():
    r = _rejected(UP.check_files, [_item(f"f{i}.txt", 10) for i in range(11)])
    assert r.code == "too_many"
    assert "10" in r.message


def test_ten_files_pass_by_default():
    UP.check_files([_item(f"f{i}.txt", 10) for i in range(10)], user_id=1)


def test_file_over_three_hundred_mb_rejected_by_default():
    """超过 300MB 的单文件被拒；上限已从 50MB 上调（模型权重场景）。"""
    r = _rejected(UP.check_files, [_item("big.zip", 301 * MB)])
    assert r.code == "file_too_big"
    assert "300" in r.message


def test_three_hundred_mb_file_passes_by_default():
    UP.check_files([_item("big.zip", 300 * MB)], user_id=1)


def test_quota_is_generous_enough_for_one_max_file():
    """配额必须显著大于单次总量，否则「单次允许 3000MB、账号只装 1024MB」永远失败。"""
    assert UP.QUOTA_MB >= UP.MAX_TOTAL_MB


def test_total_floor_respected_when_env_smaller_than_file_cap(monkeypatch):
    """环境变量把总量配得比单文件还小属于自相矛盾，策略应兜到单文件上限。"""
    import importlib
    monkeypatch.setenv("AGENT_UPLOAD_MAX_FILE_MB", "300")
    monkeypatch.setenv("AGENT_UPLOAD_MAX_TOTAL_MB", "50")
    try:
        mod = importlib.reload(UP)
        assert mod.MAX_TOTAL_MB >= mod.MAX_FILE_MB == 300
    finally:
        monkeypatch.undo()
        importlib.reload(UP)


def test_quota_still_reported_to_frontend():
    p = UP.policy()
    assert p["max_files"] == UP.MAX_FILES
    assert p["max_file_mb"] == UP.MAX_FILE_MB
    assert p["max_total_mb"] == UP.MAX_TOTAL_MB
