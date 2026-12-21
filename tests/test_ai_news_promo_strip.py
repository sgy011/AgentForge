# -*- coding: utf-8 -*-
"""摘要去电商促销句。"""
from tools.ai_news_summary import _normalize_summary, _strip_promo


def test_strip_promo_keeps_product_facts():
    src = (
        "小米发布扫拖机器人7 Max，支持50℃热水喷淋定点拖地，售价4999元起。"
        "预售赠送价值448元礼包，下单返20元京豆，券后价4498.96元。"
        "机器搭载AI避障。"
    )
    out = _strip_promo(src)
    assert "4999" in out
    assert "热水喷淋" in out or "AI避障" in out
    assert "京豆" not in out
    assert "礼包" not in out
    assert "券后" not in out


def test_normalize_summary_strips_promo():
    src = "OpenAI发布新模型。下单即送优惠券。该模型支持长上下文。"
    out = _normalize_summary(src)
    assert "OpenAI" in out
    assert "优惠券" not in out
