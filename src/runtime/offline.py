# -*- coding: utf-8 -*-
"""离线运行 — 不连 OPC, 用常数输入把脚本跑 N 个周期 (看模型自洽 / 回归比对)

RHS 引用的 OPC 节点取 inputs 给定值 (缺省 0.0); 每周期写出的 LHS 回灌为下周期可读值,
模拟 DCS "写进去就能读回来". 求值与在线循环共用 engine.evaluate_cycle.
单行求值异常只跳过该行 (evaluate_cycle 内处理); 万一整周期仍抛异常, 与在线循环一样作废该周期、继续下一周期, 最近一次留在 state.last_error.
"""
import logging
from typing import Callable, Optional

from src.dsl.evaluator import collect_nodes

from .engine import evaluate_cycle
from .state import RuntimeState

logger = logging.getLogger(__name__)


def run_offline(pairs, cycles: int, dt: float = 1.0, inputs: Optional[dict] = None,
                on_cycle: Optional[Callable] = None) -> RuntimeState:
    """跑 cycles 个周期, 返回独立的 RuntimeState (不碰 viewer 用的全局运行态).

    inputs:   {完整节点: 值}, 未给的 RHS 节点按 0.0
    on_cycle: 每周期回调 on_cycle(k, state, writes), 记录数据用
    """
    s = RuntimeState()
    s.pairs = pairs
    s.dt = dt
    nodes: set = set()
    for _lhs, rhs in pairs:
        collect_nodes(rhs, nodes)
    val_by_node = {n: 0.0 for n in nodes}
    val_by_node.update(inputs or {})
    for k in range(cycles):
        try:
            writes = evaluate_cycle(pairs, val_by_node, s, dt)
        except Exception as e:          # 与在线循环一致: 本周期作废, 不中断
            s.last_error = f"周期 #{s.cycle_count + 1} 异常: {e}"
            logger.warning(s.last_error)
            continue
        val_by_node.update(writes)      # 模拟 DCS 回读
        s.last_read = dict(val_by_node)
        s.cycle_count += 1
        if on_cycle is not None:
            on_cycle(k, s, writes)
    return s
