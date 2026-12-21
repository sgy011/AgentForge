# -*- coding: utf-8 -*-
"""数据标注入口与实训台回归：导航恢复、页面结构、ZIP 准备、划分与启动。"""
from __future__ import annotations

import io
import zipfile

from services import labelimg_launch


def _image_zip(count: int = 6) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for i in range(count):
            zf.writestr(f"images/img_{i:02d}.png", b"\x89PNG\r\n\x1a\n" + bytes([i]))
    return buf.getvalue()


def test_annotate_entry_restored_in_desktop_and_mobile_navigation(login_client):
    response = login_client.get("/")
    assert response.status_code == 200
    html = response.text

    assert html.count('href="/annotate"') >= 2
    assert '<span class="nav-label">数据标注</span>' in html
    assert 'title="数据标注 · 图像标注实训台"' in html or 'title="数据标注"' in html
    assert "</svg>标注" in html


def test_annotate_page_exposes_full_workbench_and_nonce(login_client):
    response = login_client.get("/annotate")
    assert response.status_code == 200
    html = response.text

    for marker in (
        'id="dropzone"',
        'id="imagesDir"',
        'id="saveDir"',
        'id="btnPrepare"',
        'id="btnLaunch"',
        'id="splitFile"',
        'id="btnSplit"',
        "/api/annotate/prepare",
        "/api/annotate/labelimg",
        "/api/annotate/split",
    ):
        assert marker in html

    csp = response.headers.get("content-security-policy", "")
    assert "nonce-" in csp
    nonce = csp.split("nonce-")[1].split("'")[0]
    assert f'<style nonce="{nonce}">' in html
    assert f'<script nonce="{nonce}">' in html


def test_annotate_prepare_then_split_download_round_trip(login_client):
    prepared = login_client.post(
        "/api/annotate/prepare",
        files={"file": ("cats_demo.zip", _image_zip(6), "application/zip")},
    )
    assert prepared.status_code == 200, prepared.text
    data = prepared.json()
    assert data["ok"] is True
    assert data["image_count"] == 6
    assert data["images_dir"]
    assert data["save_dir"]
    assert data["zip_path"]

    split = login_client.post(
        "/api/annotate/split",
        json={
            "file_path": data["zip_path"],
            "train": 0.5,
            "val": 0.3,
            "test": 0.2,
            "seed": 7,
            "name": "cats_split",
        },
    )
    assert split.status_code == 200, split.text
    result = split.json()
    assert result["ok"] is True
    assert result["mode"] == "images_only"
    assert sum(result["counts"].values()) == 6
    assert result["counts"] == {"train": 3, "val": 2, "test": 1}
    assert result["download_url"].startswith("/api/download/")

    downloaded = login_client.get(result["download_url"])
    assert downloaded.status_code == 200
    with zipfile.ZipFile(io.BytesIO(downloaded.content)) as zf:
        names = zf.namelist()
    assert len(names) == 6
    assert sum(name.startswith("train/") for name in names) == 3
    assert sum(name.startswith("val/") for name in names) == 2
    assert sum(name.startswith("test/") for name in names) == 1


def test_annotate_labelimg_endpoint_passes_both_directories(login_client, tmp_path, monkeypatch):
    images = tmp_path / "images"
    labels = tmp_path / "labels"
    images.mkdir()
    labels.mkdir()
    captured = {}

    def fake_launch(*, images_dir, save_dir=None):
        captured["images_dir"] = images_dir
        captured["save_dir"] = save_dir
        return 4321, ["labelImg", images_dir]

    monkeypatch.setattr(labelimg_launch, "launch_labelimg", fake_launch)
    response = login_client.post(
        "/api/annotate/labelimg",
        json={"images_dir": str(images), "save_dir": str(labels)},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ok"] is True
    assert data["pid"] == 4321
    assert captured == {"images_dir": str(images), "save_dir": str(labels)}


def test_annotate_prepare_rejects_non_zip_and_image_free_archive(login_client):
    not_zip = login_client.post(
        "/api/annotate/prepare",
        files={"file": ("notes.txt", b"plain text", "text/plain")},
    )
    assert not_zip.status_code == 400
    assert not_zip.json()["ok"] is False

    empty_buf = io.BytesIO()
    with zipfile.ZipFile(empty_buf, "w") as zf:
        zf.writestr("README.txt", "no images here")
    no_images = login_client.post(
        "/api/annotate/prepare",
        files={"file": ("empty.zip", empty_buf.getvalue(), "application/zip")},
    )
    assert no_images.status_code == 400
    assert "未找到图片" in no_images.json()["error"]
