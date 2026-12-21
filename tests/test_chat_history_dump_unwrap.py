# -*- coding: utf-8 -*-
"""多智能体误把「打印聊天 JSON」当最终回复时，应拆出助手报告正文。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


_DUMP = '''```python
import json
p="/tmp/chat.json"
data=json.load(open(p))
w=data["windows"][0]
for m in w["messages"]:
    print("###", m["role"], "len:", len(m["text"]))
    print(m["text"])
    print()
```

### user len: 68
请对上传的项目源码做详细项目分析，导出 Word。

### bot len: 7581
# 智能差旅报销单生成系统（TripAgent）项目分析报告

## 1. 总体评分
总分 82。完成度与架构较好。

## 2. 项目速览
TripAgent 是多模态差旅报销 Agent 系统。

user len: 4
bot len: 0
'''


def test_unwrap_extracts_bot_report():
    from services.cosight_bridge import _unwrap_chat_history_dump

    out = _unwrap_chat_history_dump(_DUMP)
    assert "import json" not in out
    assert "### user" not in out
    assert "TripAgent" in out
    assert "总体评分" in out
    assert "user len:" not in out


def test_normalize_answer_also_unwraps():
    from services.kb_tutor import normalize_answer

    out = normalize_answer(_DUMP)
    assert "json.load" not in out
    assert "总体评分" in out


def test_clean_text_passthrough():
    from services.cosight_bridge import _unwrap_chat_history_dump

    s = "## 1. 总体评分\n\n正常报告正文。"
    assert _unwrap_chat_history_dump(s) == s
