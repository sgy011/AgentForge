# -*- coding: utf-8 -*-
"""路由模块（阶段 3 · 拆分主文件）。

`app.py` 目前仍是装配层 + 大部分业务路由。本包用于**逐步**把业务域拆出来，
约定：

  1. 每个模块只导出一个 `router = APIRouter()`，由 `app.py` 在末尾 `include_router`。
  2. **不**在模块顶层 `from app import ...`（会循环导入）；需要主应用的辅助函数时，
     在**处理函数内部**惰性导入（请求到达时 app 早已加载完成）。
  3. 拆分优先级（按收益/风险比，见 docs/refactor-plan.md）：
     system → auth → community → kb → studio → analysis → wiki
"""
from .system import router as system_router  # noqa: F401
from .admin import router as admin_router  # noqa: F401
from .learning import router as learning_router  # noqa: F401

__all__ = ["system_router", "admin_router", "learning_router"]
