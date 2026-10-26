# -*- coding: utf-8 -*-
"""模型库 — 工艺对象模型 (纯计算, 不依赖 viewer / OPC / Flask)

DSL 通过 dsl_registry 的工厂函数实例化模型: $YQ3 = CCS_660(uB, Dfw, ut), 管脚 $YQ3.PST / .HM / .NE
模型接口: step(*inputs, dt) -> tuple (顺序 = 注册表 pins); 可选 get_state() / set_state() 供上载锚定.
"""
from .ccs_usc_otbt import CcsUscOtbt, CcsUscOtbtBypass

__all__ = ["CcsUscOtbt", "CcsUscOtbtBypass"]
