# -*- coding: utf-8 -*-
"""社区 README 抽取金标对照。"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

CASES = Path(__file__).resolve().parents[1] / "evals" / "community" / "readme_extract_cases.json"


def _zip_bytes(layout: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in layout.items():
            zf.writestr(name, content)
    return buf.getvalue()


@pytest.mark.parametrize("case", json.loads(CASES.read_text(encoding="utf-8")), ids=lambda c: c["id"])
def test_readme_extract_gold_case(case):
    from services import community_readme

    data = _zip_bytes(case["zip_layout"])
    text, path = community_readme.find_readme_in_zip_bytes(data)
    assert text, case["id"]
    assert path, case["id"]
    assert case["expect_path_substr"].replace("\\", "/") in path.replace("\\", "/")
    assert case["expect_text_substr"] in text


def test_seed_post_excluded_from_peer_review(tmp_path, monkeypatch):
    from services import local_community as lc
    from services import learning_instrument as li

    lc.COMMUNITY_DB = tmp_path / "community.db"
    lc.ATTACH_DIR = tmp_path / "community_attachments"
    li.LEARNING_DB = tmp_path / "learning.db"
    lc.init_db()
    li.init_db()
    pid = lc.create_post(
        user_id=1,
        author="seed",
        title="种子",
        body="demo",
        is_seed=True,
    )
    out = li.submit_peer_review(
        post_id=pid,
        reviewer_id=2,
        scores={"clarity": 5, "correctness": 5, "completeness": 5},
    )
    assert out.get("ok") is False
    assert out.get("error") == "seed_post_excluded"
