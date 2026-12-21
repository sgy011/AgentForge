# -*- coding: utf-8 -*-
"""本机 LabelImg 启动：启动前校验依赖，用 pythonw/startfile 拉起可见 GUI。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import List, Optional, Tuple


def _python() -> str:
    return sys.executable or "python"


def _pythonw() -> str:
    """Windows GUI 用 pythonw，避免隐藏控制台导致 Qt 无窗。"""
    py = Path(_python())
    cand = py.with_name("pythonw.exe")
    if cand.is_file():
        return str(cand)
    return str(py)


def ensure_labelimg_importable() -> None:
    """确认当前服务所用 Python 能 import labelImg。"""
    py = _python()
    try:
        r = subprocess.run(
            [py, "-c", "from labelImg.labelImg import main"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception as e:
        raise RuntimeError(f"无法检测 LabelImg：{e}") from e
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()
        raise RuntimeError(
            "当前 Python 环境未安装 LabelImg，无法启动桌面标注窗口。\n"
            f"请在本机执行：\n  \"{py}\" -m pip install labelImg PyQt5 lxml\n"
            "安装后重启服务再试。\n"
            + (f"详情：{err[:400]}" if err else "")
        )


def _build_argv(img: Path, out: Optional[Path]) -> str:
    img_s = str(img)
    if out:
        return f"['labelImg', r'''{img_s}''', '', r'''{str(out)}''']"
    return f"['labelImg', r'''{img_s}''', '']"


def launch_labelimg(*, images_dir: str, save_dir: Optional[str] = None) -> Tuple[int, List[str]]:
    """
    启动本机 LabelImg GUI（可见桌面窗口，不是浏览器跳转）。
    Windows：预检通过后写临时脚本，用 pythonw + startfile 脱离 Web 进程拉起前台窗。
    """
    img = Path(images_dir).expanduser().resolve()
    if not img.exists() or not img.is_dir():
        raise RuntimeError(f"图片目录不存在或不是文件夹：{img}")
    out: Optional[Path] = None
    if save_dir:
        out = Path(save_dir).expanduser().resolve()
        out.mkdir(parents=True, exist_ok=True)

    ensure_labelimg_importable()

    argv_str = _build_argv(img, out)
    code = (
        "import sys\n"
        "from labelImg.labelImg import main\n"
        f"sys.argv = {argv_str}\n"
        "main()\n"
    )

    if sys.platform == "win32":
        pyw = _pythonw()
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".py", delete=False, encoding="utf-8"
        ) as f:
            f.write(code)
            tmp_py = f.name
        bat = tmp_py[:-3] + ".bat"
        # start "" 让窗口独立；不用 pause，避免假成功黑窗
        with open(bat, "w", encoding="utf-8") as f:
            f.write("@echo off\n")
            f.write(f'start "LabelImg" "{pyw}" "{tmp_py}"\n')
        try:
            os.startfile(bat)  # type: ignore[attr-defined]
        except Exception as e:
            raise RuntimeError(f"启动失败：{e}") from e
        time.sleep(1.2)
        return 0, [bat, pyw, tmp_py, str(img)]

    # 非 Windows
    py = _python()
    p = subprocess.Popen(
        [py, "-c", code],
        env=os.environ.copy(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    time.sleep(0.8)
    if p.poll() is not None:
        raise RuntimeError(
            "LabelImg 进程立即退出。请确认已安装 labelImg / PyQt5 / lxml，且有图形界面。"
        )
    return int(p.pid or 0), [py, "-c", "labelImg…", str(img)]
