# -*- coding: utf-8 -*-
"""运行态单例

RuntimeState = 求值状态 (继承 dsl.EvalState: LAG/RS/模型实例/$var/周期号)
             + OPC 循环线程、计数、读写缓存、失败统计.
全进程一个实例; 切工程时 reset_state() 整体重建 — A 工程状态绝不带进 B 工程.
其它模块每次用 get_state() 取, 不要长期缓存引用.
"""
import asyncio
import threading
from typing import List, Optional, Tuple, Union

from src.dsl.evaluator import EvalState, ModelHandle

from .endpoint import DEFAULT_OPC_URL


class RuntimeState(EvalState):
    """运行态 (字段含义见行尾注释)"""

    def __init__(self):
        super().__init__()   # lag_state / rs_state / intermediates / ccs_state / cycle_count
        self.running: bool = False
        self.thread: Optional[threading.Thread] = None
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.read_count: int = 0
        self.write_count: int = 0
        self.last_error: Optional[str] = None
        self.started_at: Optional[float] = None
        self.pairs: List[Tuple[str, Union[str, float]]] = []
        self.dt: float = 1.0
        self.opc_url: str = DEFAULT_OPC_URL
        self.last_values: dict = {}     # {full_node: latest_value} 已写入(LHS)
        self.last_read: dict = {}       # {full_node: latest_value} 读到的(RHS 源)
        # 实时通讯负荷统计 (最近 20 周期滚动平均)
        self.recent_read_ms: list = []
        self.recent_write_ms: list = []
        self.recent_cycle_ms: list = []
        # 上次写入值 (用于跳过未变化的写,降低通讯负荷)
        self.last_written: dict = {}
        # 节点级失败/成功累计 (debug 用)
        self.node_read_fail: dict = {}     # {node: 累计读失败次数}
        self.node_write_fail: dict = {}    # {node: 累计写失败次数}
        self.node_write_ok: dict = {}      # {node: 累计写成功次数}
        # SkipCycle 跟踪 — 因 RHS 读不到导致整对被跳过 (最常见的"安静失效")
        self.skip_count: dict = {}         # {lhs: 累计跳过次数}
        self.skip_cause: dict = {}         # {lhs: 第一个 None 的源节点}
        # "写后未生效" 持续不一致计数 (NTVDPU 写入有 ~1 秒延迟, 需要稳定判定)
        self.ineffective_streak: dict = {}  # {lhs: 连续不一致周期数}


_STATE = RuntimeState()


def get_state() -> RuntimeState:
    """当前运行态 (切工程后是新对象)"""
    return _STATE


def reset_state() -> RuntimeState:
    """整体重建运行态: RS/LAG/$var/模型实例/计数全清 (切工程用)"""
    global _STATE
    _STATE = RuntimeState()
    return _STATE


def jsonable_value_map(d: dict) -> dict:
    """把 last_values / intermediates 序列化前先把 ModelHandle 转成 outputs dict.
    Flask jsonify 不认识自定义对象, 直接喂会 500. 前端拿到 $YQ3 -> {PST,HM,NE}
    反而更直观, 一行就能在实时值面板里看到三个管脚.
    """
    return {k: (v.outputs if isinstance(v, ModelHandle) else v)
            for k, v in d.items()}
