# -*- coding: utf-8 -*-
"""DSL 核心 — 赋值脚本的语法、解析、函数表、求值与工程校验

纯计算层: 不连 OPC, 不依赖 Flask / viewer / runtime. viewer、CLI、离线脚本都从这里取.

    syntax     短码 <-> OPC 节点地址 (NT6000 约定)
    macro      设备模板展开 (DEFINE / USE / INCLUDE), 解析前的纯文本处理
    parser     脚本文本 -> [(lhs, rhs_ast)]
    functions  统一函数表 (内置函数 + 模型工厂): 解析校验 / 求值 / 前端高亮共用
    evaluator  RHS 求值 + 有状态函数 (RS / LAG / 模型实例) 的状态管理
    validate   结合当前工程点表做结构性诊断 (不连 OPC)
"""
from .errors import ParseError, SkipCycle
from .syntax import short_to_full, display_node
from .functions import FUNC_ARITY, SUPPORTED_FUNCS, function_catalog
from .macro import expand as expand_templates
from .parser import parse_script, parse_rhs, iter_logical_lines, check_script
from .evaluator import (
    EvalState, ModelHandle, eval_rhs, make_hashable, collect_nodes, collect_funcs,
)
from .validate import validate_project_script, var_issue_message, var_reference_issues

__all__ = [
    "ParseError", "SkipCycle",
    "short_to_full", "display_node",
    "FUNC_ARITY", "SUPPORTED_FUNCS", "function_catalog",
    "expand_templates", "parse_script", "parse_rhs", "iter_logical_lines", "check_script",
    "EvalState", "ModelHandle", "eval_rhs", "make_hashable", "collect_nodes", "collect_funcs",
    "validate_project_script", "var_reference_issues", "var_issue_message",
]
