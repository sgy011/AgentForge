# -*- coding: utf-8 -*-
"""「重新发送 / 重新生成」不能重复插入用户消息（`static/index.html`）。

线上真实反馈（用户截图）：同一句「整理成PDF文件」在对话里出现了两条气泡，
下面跟着一条网络超时提示。根因是 `regenerateFromBot()` 只删掉 bot 气泡，
却调用 `send()` 重发——而 `send()` 会**无条件再 addMsg('user', ...)**，
于是用户气泡凭空多出一条。

聊天 UI 没法在无浏览器环境下跑单测，所以这里做**源码契约断言**：
把「重发路径必须复用已有气泡」这件事锁死，避免以后又被改回去。
浏览器侧的真实交互由 `scripts/check_resend_no_duplicate_ui.py` 在线上核对。
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")


def _fn_body(name: str) -> str:
    """截出 `function name(...) { ... }` 的函数体（按花括号配对，够用且不引依赖）。"""
    m = re.search(rf"\n    (?:async )?function {name}\(", HTML)
    assert m, f"index.html 里找不到函数 {name}"
    i = HTML.index("{", m.end())
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[i:j]
    raise AssertionError(f"{name} 花括号不配对")


def test_send_supports_reuse_user_flag():
    body = _fn_body("send")
    assert "reuseUser" in body, "send() 缺少 reuseUser 开关"
    # reuseUser 必须参与「要不要追加用户气泡」的判定
    assert re.search(r"canReuse\s*=\s*reuseUser\s*&&", body), \
        "reuseUser 没参与 canReuse 判定"
    assert re.search(r"if \(!canReuse\)\s*\{\s*addMsg\('user'", body), \
        "addMsg('user', ...) 没有被 reuseUser 守卫，重发会多出一条用户消息"


def test_all_resend_paths_ask_for_reuse():
    for name in ("regenerateFromBot", "commitEditedUserMsg", "resendFromUser"):
        body = _fn_body(name)
        assert "reuseUser: true" in body, f"{name} 没传 reuseUser: true，会重复插入用户气泡"
        assert "truncateAfter(" in body, f"{name} 没有先清掉该条之后的残留"


def test_edited_message_reuses_its_own_bubble():
    """编辑重发要原地改文案，不能「删掉再插一条」。"""
    body = _fn_body("commitEditedUserMsg")
    assert "exitMsgEdit(msgEl, text)" in body
    assert not re.search(r"msgEl\.remove\(\)", body), \
        "编辑重发把原气泡删掉了，必然再插一条新气泡"


def test_user_bubble_has_resend_action_wired():
    assert 'data-act="resend"' in HTML, "用户消息缺少「重新发送」按钮"
    assert re.search(r"act === 'resend'\)\s*resendFromUser\(", HTML), \
        "「重新发送」按钮没有接到 resendFromUser()"


def test_dead_resend_helpers_removed():
    """旧的 resendTask / rewriteTask 从没被调用过，留着只会让人以为重发走的是它。"""
    assert "function resendTask" not in HTML
    assert "function rewriteTask" not in HTML


def test_inline_scripts_are_syntactically_valid():
    """三块内联脚本能被 JS 引擎解析（node 不在就跳过）。"""
    import json
    import shutil
    import subprocess
    import tempfile

    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("本机没有 node，跳过 JS 语法检查")

    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", HTML, re.I)
    assert scripts, "没找到内联脚本，index.html 结构变了？"
    with tempfile.TemporaryDirectory() as td:
        for k, code in enumerate(scripts):
            (Path(td) / f"s{k}.js").write_text(code, encoding="utf-8")
        out = subprocess.run(
            [node, "-e",
             "const fs=require('fs'),p=require('path'),d=process.argv[1];"
             "let bad=0;for(const f of fs.readdirSync(d)){try{new Function("
             "fs.readFileSync(p.join(d,f),'utf8'));}catch(e){bad++;"
             "console.log(f+': '+e.message);}}"
             "console.log('errors='+bad);",
             td],
            capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
    assert "errors=0" in out.stdout, f"内联脚本语法错误：{out.stdout}{out.stderr}"
