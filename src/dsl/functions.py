# -*- coding: utf-8 -*-
"""统一函数表 — DSL 内置函数 + 模型工厂

一处定义, 三处共用:
  - parser    : 函数名 / 参数个数校验 (FUNC_ARITY)
  - evaluator : 纯函数直接调 impl; 有状态函数 (RS / RS_NOT / LAG / 模型工厂) 由 evaluator 管状态
  - viewer    : 编辑器语法高亮与函数提示 (function_catalog)

加内置函数 = BUILTINS 加一条 FuncSpec (纯函数给 impl);
加模型     = src/models/dsl_registry.py 注册工厂, 本文件不动.
"""
from dataclasses import dataclass
from typing import Callable, Optional

from src.models.dsl_registry import MODEL_FACTORIES
from src.models.steam import steam_T_from_ph

from .errors import SkipCycle


@dataclass(frozen=True)
class FuncSpec:
    name: str
    arity: int                        # 参数个数; -1 = 变长
    category: str                     # 分组 (帮助/提示用)
    signature: str                    # 调用形式, 如 "LAG(x, T)"
    doc: str                          # 一句话说明
    impl: Optional[Callable] = None   # 纯函数 impl(vals) -> value; None = 有状态, evaluator 处理


# ---------- 纯函数实现 (vals = 已求值的参数列表) ----------

def _f_not(v):
    return not bool(v[0])


def _f_and(v):
    return bool(v[0]) and bool(v[1])


def _f_or(v):
    return bool(v[0]) or bool(v[1])


def _f_add(v):
    return float(v[0]) + float(v[1])


def _f_sub(v):
    return float(v[0]) - float(v[1])


def _f_mul(v):
    return float(v[0]) * float(v[1])


def _f_div(v):
    a, b = float(v[0]), float(v[1])
    return a / b if b != 0 else 0.0


def _f_pow(v):
    return float(v[0]) ** float(v[1])


def _f_sqrt(v):
    x = float(v[0])
    return x ** 0.5 if x >= 0 else 0.0


def _f_abs(v):
    return abs(float(v[0]))


def _f_max(v):
    return max(float(v[0]), float(v[1]))


def _f_min(v):
    return min(float(v[0]), float(v[1]))


def _f_limit(v):
    x, lo, hi = float(v[0]), float(v[1]), float(v[2])
    return max(lo, min(hi, x))


def _f_sel(v):
    return v[1] if bool(v[0]) else v[2]


def _f_char(v):
    """折线特性 CHAR(x, x0,y0, x1,y1, ..., xN,yN): 端点外取最近值, 段内线性插值"""
    x = float(v[0])
    pts = []
    for i in range(1, len(v) - 1, 2):
        pts.append((float(v[i]), float(v[i + 1])))
    pts.sort(key=lambda p: p[0])
    if x <= pts[0][0]:
        return pts[0][1]
    if x >= pts[-1][0]:
        return pts[-1][1]
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        if x0 <= x <= x1:
            if x1 == x0:
                return y0
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


def _f_steam_t(v):
    """水蒸气热力性质 — IAPWS-IF97 自动选区 (亚饱和水/过热/超临界)"""
    h, p = float(v[0]), float(v[1])
    T = steam_T_from_ph(h, p)
    if T is None:
        raise SkipCycle()   # 越界 / iapws 求解失败 -> 跳过本周期, 状态面板查原因
    return T


# ---------- 内置函数表 (顺序 = 帮助/报错里的列出顺序) ----------

BUILTINS = {spec.name: spec for spec in (
    # 锁存/逻辑
    FuncSpec("RS", 2, "锁存/逻辑", "RS(S, R)",
             "SR 锁存: S 真置位, R 真复位, 同时为真 S 优先, 都假保持"),
    FuncSpec("RS_NOT", 2, "锁存/逻辑", "RS_NOT(S, R)",
             "RS 的反相输出 (NOT Q), 与同参数 RS 共用一个锁存"),
    FuncSpec("NOT", 1, "锁存/逻辑", "NOT(x)", "逻辑非", _f_not),
    FuncSpec("AND", 2, "锁存/逻辑", "AND(a, b)", "逻辑与", _f_and),
    FuncSpec("OR", 2, "锁存/逻辑", "OR(a, b)", "逻辑或", _f_or),
    # 算术 (中缀 + - * / ^ 解析后也落到这些函数)
    FuncSpec("ADD", 2, "算术", "ADD(a, b)", "a + b", _f_add),
    FuncSpec("SUB", 2, "算术", "SUB(a, b)", "a - b", _f_sub),
    FuncSpec("MUL", 2, "算术", "MUL(a, b)", "a * b", _f_mul),
    FuncSpec("DIV", 2, "算术", "DIV(a, b)", "a / b, b=0 时输出 0", _f_div),
    FuncSpec("POW", 2, "算术", "POW(a, b)", "a 的 b 次方 (中缀 ^ 或 **)", _f_pow),
    FuncSpec("SQRT", 1, "算术", "SQRT(x)", "平方根, x<0 时输出 0", _f_sqrt),
    FuncSpec("ABS", 1, "算术", "ABS(x)", "绝对值", _f_abs),
    # 取值/选择
    FuncSpec("MAX", 2, "取值/选择", "MAX(a, b)", "取大", _f_max),
    FuncSpec("MIN", 2, "取值/选择", "MIN(a, b)", "取小", _f_min),
    FuncSpec("LIMIT", 3, "取值/选择", "LIMIT(x, lo, hi)", "限幅", _f_limit),
    FuncSpec("SEL", 3, "取值/选择", "SEL(cond, a, b)",
             "cond 真取 a, 否则取 b (两个分支都会计算)", _f_sel),
    # 动态
    FuncSpec("LAG", 2, "动态", "LAG(x, T)",
             "一阶惯性, 时间常数 T 秒; 首周期输出 = 输入 (跟踪初始化)"),
    # 折线特性
    FuncSpec("CHAR", -1, "特性", "CHAR(x, x0,y0, x1,y1, ...)",
             "折线插值, 端点外取端值; 至少 2 个点, 可跨行书写", _f_char),
    # 物性
    FuncSpec("STEAM_T", 2, "物性", "STEAM_T(h, p)",
             "水蒸气温度 C (IAPWS-IF97), h kJ/kg, p MPa", _f_steam_t),
)}

# 解析器用: 函数名 -> 参数个数 (内置 + 模型工厂). 加模型只改注册表, 这里自动合并.
FUNC_ARITY = {name: spec.arity for name, spec in BUILTINS.items()}
FUNC_ARITY.update({name: spec.arity for name, spec in MODEL_FACTORIES.items()})
SUPPORTED_FUNCS = tuple(FUNC_ARITY.keys())


def function_catalog() -> list:
    """全部 DSL 函数清单 (viewer 编辑器高亮/提示用)."""
    out = []
    for spec in BUILTINS.values():
        out.append({
            "name": spec.name, "arity": spec.arity, "category": spec.category,
            "signature": spec.signature, "doc": spec.doc,
            "kind": "pure" if spec.impl else "stateful",
        })
    for name, mspec in MODEL_FACTORIES.items():
        out.append({
            "name": name, "arity": mspec.arity, "category": "模型工厂",
            "signature": f"$实例 = {name}(...)",
            "doc": "模型实例, 读管脚: " + " / ".join(f"$实例.{p}" for p in mspec.pins),
            "kind": "model", "pins": list(mspec.pins),
        })
    return out
