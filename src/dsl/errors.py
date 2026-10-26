# -*- coding: utf-8 -*-
"""DSL 异常"""


class ParseError(Exception):
    """脚本语法错误 (消息里带行号, 直接给用户看)"""


class SkipCycle(Exception):
    """本周期数据不全 (引用的 OPC 节点 / 中间变量还没值), 跳过该 LHS 的写"""
