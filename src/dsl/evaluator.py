# -*- coding: utf-8 -*-
"""DSL 求值: 单个 RHS 表达式 -> 值

有状态函数的状态放在 EvalState 里, 键 = 函数名 + 参数表达式:
  RS / RS_NOT  -> rs_state[("RS", args)]    (RS_NOT 与同参数 RS 共用一个锁存)
  LAG          -> lag_state[("LAG", args)]
  模型工厂     -> ccs_state[(fname, args)] = ModelHandle, 管脚经 $实例.PIN 读取
纯函数直接查统一函数表 (functions.BUILTINS).
"""
from src.models.dsl_registry import MODEL_FACTORIES, get_factory_params

from .errors import SkipCycle
from .functions import BUILTINS


def make_hashable(x):
    """把表达式树里的 list 递归转 tuple, 让 RS/LAG state 能用 args 当 key.
       不修这里 → 当 LAG/RS 的参数是嵌套表达式(ADD/MUL 等)时, raw_args 里
       带 list 直接 tuple() 还是 unhashable, 抛 'unhashable type: list'."""
    if isinstance(x, list):
        return tuple(make_hashable(e) for e in x)
    if isinstance(x, tuple):
        return tuple(make_hashable(e) for e in x)
    return x


class ModelHandle:
    """模型工厂函数返回的运行时把柄 — 装到 s.intermediates['$YQ3'] 里.
    持有: 模型对象 + 管脚名 + 上次输出 + 上次积分的 cycle (整周期只 step 一次)
    """
    __slots__ = ("model", "pins", "outputs", "last_cycle", "hold_once")

    def __init__(self, model, pins):
        self.model = model
        self.pins = tuple(pins)
        self.outputs: dict = {}        # {pin: float}
        self.last_cycle: int = -1
        self.hold_once: bool = False

    def step_if_needed(self, vals, dt: float, cycle: int) -> None:
        if self.last_cycle != cycle:
            self.last_cycle = cycle
            if self.hold_once and self.outputs:
                self.hold_once = False
                return
            outs = self.model.step(*vals, dt)
            self.outputs = dict(zip(self.pins, outs))


def clone_model_state(ccs_state: dict) -> dict:
    """复制 CCS 模型实例池, 供预演/上载刷新使用。

    不能直接 dict() 浅拷贝: ModelHandle 内部模型有积分状态, 干运行 step 会污染真实状态。
    """
    cloned = {}
    for key, handle in ccs_state.items():
        try:
            fname = key[0]
            spec = MODEL_FACTORIES[fname]
            params = get_factory_params(fname)
            if params is None:
                continue
            new_handle = ModelHandle(spec.make(params), spec.pins)
            if hasattr(handle.model, "get_state") and hasattr(new_handle.model, "set_state"):
                new_handle.model.set_state(handle.model.get_state())
            new_handle.outputs = dict(handle.outputs)
            new_handle.last_cycle = handle.last_cycle
            new_handle.hold_once = handle.hold_once
            cloned[key] = new_handle
        except Exception:
            continue
    return cloned


class EvalState:
    """求值状态: LAG / RS 锁存 / 模型实例 / 中间变量 + 当前周期号.

    - 运行态 RuntimeState (src.runtime.state) 继承它, 再加 OPC 循环相关字段.
    - 上载/预演用 EvalState(src_state) 复制一份干算, 不污染真实运行状态
      (模型实例深拷贝 — 干运行 step 会推进积分状态).
    """

    def __init__(self, src_state=None, cycle_count: int = 0):
        self.lag_state = dict(getattr(src_state, "lag_state", {}))
        self.rs_state = dict(getattr(src_state, "rs_state", {}))
        self.intermediates = {}
        self.ccs_state = clone_model_state(getattr(src_state, "ccs_state", {}))
        self.cycle_count = cycle_count
        # 本周期已推进过的 LAG 键 (evaluate_cycle 每周期开头清空):
        # 同一 LAG 被多处引用 (如一行多目标 A, B = LAG(x, T)) 时每周期只推进一次
        self.lag_stepped: set = set()


def resolve(arg, val_by_node: dict, s=None, dt: float = 0.2):
    """参数 → 实际值。
       tuple           → 嵌套函数, 递归求值
       str ($xxx)      → 中间变量
       str (节点)      → OPC 读值
       float           → 常数直返
    """
    if isinstance(arg, tuple):
        return eval_rhs(arg, val_by_node, s, dt)
    if isinstance(arg, str):
        if arg.startswith("$"):
            if s is None or arg not in s.intermediates:
                raise SkipCycle()
            return s.intermediates[arg]
        v = val_by_node.get(arg)
        if v is None:
            raise SkipCycle()
        return v
    return arg


def eval_rhs(rhs, val_by_node: dict, s, dt: float):
    """计算右边表达式的当前值。
    rhs 形态:
      - str(节点):直接读
      - float/int:常数
      - (fname, [args]):函数调用
      - ("INST_PIN", ["$YQ3.PST"]):实例管脚访问
    数据不全时抛 SkipCycle.
    """
    # 实例管脚访问 $YQ3.PST -> 查 s.intermediates['$YQ3'] (必须是 ModelHandle)
    # AST 形态: ("INST_PIN", ["$YQ3.PST"]) — args 列表里唯一元素是 "$inst.pin"
    if isinstance(rhs, tuple) and rhs[0] == "INST_PIN":
        inst_name, pin = rhs[1][0].split(".", 1)
        handle = s.intermediates.get(inst_name)
        if not isinstance(handle, ModelHandle):
            raise SkipCycle()
        if pin not in handle.outputs:
            raise SkipCycle()
        return handle.outputs[pin]

    if isinstance(rhs, str):
        # 中间变量直读
        if rhs.startswith("$"):
            if rhs not in s.intermediates:
                raise SkipCycle()
            return s.intermediates[rhs]
        v = val_by_node.get(rhs)
        if v is None:
            raise SkipCycle()
        return v
    if isinstance(rhs, (int, float)):
        return rhs
    if not isinstance(rhs, tuple):
        return None

    fname, raw_args = rhs
    # 参数全部先求值 (SEL 两个分支都算, 分支里的 LAG/RS 照常推进)
    vals = [resolve(a, val_by_node, s, dt) for a in raw_args]

    # 锁存/逻辑
    if fname in ("RS", "RS_NOT"):
        set_v, reset_v = vals
        key = ("RS", make_hashable(raw_args))
        last = s.rs_state.get(key, False)
        if bool(set_v):     q = True
        elif bool(reset_v): q = False
        else:               q = last
        s.rs_state[key] = q
        return q if fname == "RS" else (not q)

    # 一阶滞后
    if fname == "LAG":
        x, T = float(vals[0]), float(vals[1])
        key = ("LAG", make_hashable(raw_args))
        stepped = getattr(s, "lag_stepped", None)
        if stepped is not None and key in stepped and key in s.lag_state:
            return s.lag_state[key]      # 本周期已推进过 — 直接复用, 不重复积分
        # 首次跟踪初始化: 默认 y_prev=x -> 第一周期输出就等于输入, 跳过 N·τ 爬升期.
        # DCS 厂家算法块的标准做法 — 防止开机时分离器温度从 0 一路爬到 380℃,
        # 触发越限报警 / 控制器误动.  后续周期照常按 (dt/T) 滞后.
        y_prev = s.lag_state.get(key, x)
        y = y_prev + (dt / T) * (x - y_prev) if T > 0 else x
        s.lag_state[key] = y
        if stepped is not None:
            stepped.add(key)
        return y

    # 模型工厂 (dsl_registry 注册) — $YQ3 = CCS_660(uB, Dfw, ut)
    # 返回 ModelHandle 把柄, 后续 $YQ3.PST 等从把柄读管脚
    # 入参 hashable 作 key -> 同一脚本里多次写 $YQ3 = CCS_660(...) 用同一份模型
    if fname in MODEL_FACTORIES:
        spec = MODEL_FACTORIES[fname]
        key = (fname, make_hashable(raw_args))
        handle = s.ccs_state.get(key)
        if handle is None:
            params = get_factory_params(fname)
            if params is None:
                raise SkipCycle()    # 参数 yaml 没加载成功, 跳过 (诊断面板可查错因)
            handle = ModelHandle(spec.make(params), spec.pins)
            s.ccs_state[key] = handle
        handle.step_if_needed([float(v) for v in vals], dt, s.cycle_count)
        return handle

    # 纯函数: 查统一函数表
    spec = BUILTINS.get(fname)
    if spec is not None and spec.impl is not None:
        return spec.impl(vals)
    return None


# ---------- 表达式树遍历 ----------

def collect_nodes(expr, out: set) -> None:
    """收集表达式里引用的 OPC 节点 (跳过 $中间变量 和 $实例.管脚)."""
    if isinstance(expr, tuple):
        for arg in expr[1]:
            collect_nodes(arg, out)
    elif isinstance(expr, str) and not expr.startswith("$"):
        out.add(expr)


def collect_funcs(expr, out: set) -> None:
    """收集表达式里用到的函数 / 模型工厂名."""
    if isinstance(expr, tuple):
        out.add(expr[0])
        for arg in expr[1]:
            collect_funcs(arg, out)
