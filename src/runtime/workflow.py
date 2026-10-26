# -*- coding: utf-8 -*-
"""运行前工作流与状态清理

    上载 reinit_lag_from_dcs   工程 -> 本程序: 读 DCS 现状, 锚定 LAG/RS/模型状态, 无扰起步
    预演 dryrun_preview        干算一周期, 报告每个 OPC LHS 的 (算出 vs DCS 现状 vs 风险)
    reinit_tracking_state      重置初值 (清 LAG/$var/模型, 保留 RS)
    prune_state_to_pairs       保存脚本时剪掉不再引用的状态
    reset_persistent_state     清空全部持久状态 + 镜像文件
"""
import logging
from typing import Optional

from src import project as proj
from src.dsl import ParseError, parse_script
from src.dsl.errors import SkipCycle
from src.dsl.evaluator import EvalState, ModelHandle, eval_rhs, make_hashable
from src.models.dsl_registry import MODEL_FACTORIES, get_factory_params
from src.models.steam import steam_h_from_Tp
from src.opc_client.client import OPCClient

from .endpoint import get_endpoint_config
from .events import log_event
from .snapshot import snapshot_path
from .state import get_state

logger = logging.getLogger(__name__)


def reinit_tracking_state() -> dict:
    """初始化"跟踪态" — 清 LAG / $var / last_written, 保留 RS 锁存和镜像文件.

    场景: 改了脚本系数 / 想让分离器温度从 0 爬变成立即跟踪当前燃水比 / 等等
    下周期所有 LAG 用 'y_prev = 当前 x' 初始化 (见 eval_rhs 注释), 立即稳态.
    RS 锁存保留 — 它们是事件状态 (开/关命令的历史), 不该当作初值清掉.
    """
    s = get_state()
    n = {"lag": len(s.lag_state), "var": len(s.intermediates),
         "written": len(s.last_written), "ccs": len(s.ccs_state)}
    s.lag_state = {}
    s.intermediates = {}
    s.last_written = {}
    # CCS 协调模型也是积分状态, 算作"初值"清掉, 下周期按 yaml seed 起步
    s.ccs_state = {}
    logger.info(f"跟踪状态已重置: {n}")
    log_event("state", f"⏮ 重置初值 (LAG {n['lag']} / $var {n['var']} / CCS {n['ccs']} 清, RS {len(s.rs_state)} 保留)", n)
    return n


def clear_ccs_model_state(reason: str = "模型参数调整") -> int:
    """仅清协调模型实例池, 保留 RS/LAG/$var。调参后让新参数立即用于后续计算。"""
    s = get_state()
    n = len(s.ccs_state)
    s.ccs_state = {}
    log_event("state", f"♻ {reason}: CCS 模型实例清 {n} 个, 下周期按新参数重建",
              {"ccs": n})
    return n


def reinit_lag_from_dcs(opc_url: Optional[str] = None) -> dict:
    """上载: 工程 → 本项目. 4 步无扰跟踪起步.

    Step 1. 检查 OPC 状态 (连不通直接给清晰错误, 不再等读 retry)
    Step 2. 读 DCS 当前值 (所有直接写 OPC 的 LHS — 含 LAG / RS / RS_NOT)
    Step 3. 无扰跟踪处理:
         - LAG (含嵌套, 走 RHS 树穿过 $var/LIMIT 等): lag_state = DCS 值
         - RS:     Q = DCS 值       (rs_state)
         - RS_NOT: Q = NOT DCS 值   (因为输出是 NOT Q, 反算 Q)
         - last_written 清空, 强制下周期重写一遍同步 DCS
    Step 4. 用户接着点【▶ 运行】, 正常读写循环跑起来,
            第 1 周期写出去 = DCS 现状 → 零跳变, 后续按各 τ 平滑过渡到算法目标.

    前置: OPC 循环已停 (避免跟运行中的 connect 抢 NTVDPU session).
    典型场景: VM 镜像还原 / CCMStudio 重下组态 / 工程 AI 被人工改过 之后.
    """
    import asyncio
    s = get_state()
    if s.running:
        return {"ok": False, "error": "OPC 循环在运行, 请先点【■ 停止】再上载"}

    # s.pairs 只有点过 ▶ 运行 才填; 首次启动直接调本接口时为空 — 从 script.txt 重新 parse
    pairs = s.pairs
    if not pairs:
        script_path = proj.paths().script
        if not script_path.exists():
            return {"ok": False,
                    "error": f"{script_path} 不存在, 先编辑器里点【💾 保存】"}
        try:
            content = script_path.read_text(encoding="utf-8")
            pairs = parse_script(content)
        except Exception as e:
            return {"ok": False, "error": f"脚本解析失败: {e}"}
        if not pairs:
            return {"ok": False, "error": "脚本为空 (全是注释?)"}

    url = opc_url or get_endpoint_config()["url"]
    import time as _time
    steps = []

    # ════════ Step 1: 检查 OPC 状态 ════════
    t0 = _time.perf_counter()
    async def _probe():
        client = OPCClient(url)
        await client.connect(retry_count=2, retry_interval=1.0)
        try: await client.disconnect()
        except Exception: pass
    try:
        asyncio.run(_probe())
    except Exception as e:
        log_event("opc-err", f"✗ 上载 Step 1 — OPC 不通 ({url}): {e}")
        return {"ok": False, "step": 1, "error": f"OPC 不通 ({url}): {e}",
                "msg": f"✗ Step 1 OPC 检查失败: {e}"}
    probe_ms = (_time.perf_counter() - t0) * 1000
    steps.append(f"✓ Step 1: OPC 通 ({url}, {probe_ms:.0f}ms)")

    # ════════ Step 2: 收集要读的 LHS + 状态 keys (LAG 含嵌套, RS 含 RS_NOT 反相) ════════
    var_defs = {lhs: rhs for lhs, rhs in pairs
                if isinstance(lhs, str) and lhs.startswith("$")}

    def _collect_lag_keys(expr, depth=0):
        """走 RHS 树收集 LAG state key, 但**不跨 $var 边界**.

        Why: 跨 $var 等于跨物理量级. 例如:
            DPU.TC = LAG($T_sep, 10)                     ← 温度 °C
            $T_sep = LIMIT(LAG($T_sep_static, 120), ...)  ← 温度
            $T_sep_static = ... + 2200 * ($M_coal_tot / ...)
            $M_coal_tot = LAG(sum_of_AI, 120)            ← 煤量 t/h

        把所有 LAG 都锚到 TC 的 DCS 值 (472°C) 是错的 —
        $M_coal_tot LAG 不应该用 472 当初值. 不跨 $var 后:
            - TC 的外层 LAG → 锚 (LHS = DCS TC) ✓
            - $T_sep 里的 LAG → 不锚 (它跟外层 LAG 量级相同, 用 track-init 就行)
            - $M_coal_tot 的 LAG → 不锚, track-init = sum_of_DCS_AI 当前读
        $M_coal_tot 不再"温度起步漂到煤量", 而是直接从合理量级起步.
        """
        if depth > 12: return []
        keys = []
        if isinstance(expr, tuple):
            fname, args = expr
            if fname == "LAG":
                keys.append(("LAG", make_hashable(args)))
            for a in args:
                keys.extend(_collect_lag_keys(a, depth + 1))
        # 不跨 $var (原来这里会 recurse into var_defs[expr], 现已删除)
        return keys

    def _collect_rs_keys(expr, inverted=False, depth=0, seen=None):
        """走 RHS 树收集 RS state key, 支持跨 $var 和 NOT 反相。

        RS 是布尔锁存, 可以从合位/跳位反馈安全反算; 这和 LAG 不同, 不存在
        "把温度 DCS 值锚到煤量 LAG" 这种物理量级串线风险。
        """
        if seen is None:
            seen = set()
        if depth > 12:
            return []
        if isinstance(expr, str):
            if expr.startswith("$") and expr in var_defs and expr not in seen:
                seen.add(expr)
                return _collect_rs_keys(var_defs[expr], inverted, depth + 1, seen)
            return []
        if not isinstance(expr, tuple):
            return []
        fname, args = expr
        if fname == "RS":
            return [(("RS", make_hashable(args)), inverted)]
        if fname == "RS_NOT":
            return [(("RS", make_hashable(args)), not inverted)]
        if fname == "NOT" and args:
            return _collect_rs_keys(args[0], not inverted, depth + 1, seen)
        return []

    def _collect_ccs_pin_refs(expr, depth=0, seen=None):
        """收集 RHS 直接引用的模型输出管脚, 支持穿透 $var。

        仅处理直接传递关系, 如 AI=$SIM_MW、$SIM_MW=$YQ3.NE。
        不从 ADD/STEAM_T/LAG 等表达式反推, 避免非线性或量纲混合导致误锚定。
        """
        if seen is None:
            seen = set()
        if depth > 12:
            return []
        if isinstance(expr, str):
            if expr.startswith("$") and expr in var_defs and expr not in seen:
                seen.add(expr)
                return _collect_ccs_pin_refs(var_defs[expr], depth + 1, seen)
            return []
        if not isinstance(expr, tuple) or expr[0] != "INST_PIN":
            return []
        inst_name, pin = expr[1][0].split(".", 1)
        inst_rhs = var_defs.get(inst_name)
        if not (isinstance(inst_rhs, tuple) and inst_rhs[0] in MODEL_FACTORIES):
            return []
        spec = MODEL_FACTORIES[inst_rhs[0]]
        if pin not in spec.pins:
            return []
        key = (inst_rhs[0], make_hashable(inst_rhs[1]))
        return [(key, pin)]

    def _collect_ccs_temp_refs(expr, depth=0, seen=None):
        """收集可安全反算 HM 的温度输出: LAG/变量/STEAM_T(HM, p) 链路。"""
        if seen is None:
            seen = set()
        if depth > 12:
            return []
        if isinstance(expr, str):
            if expr.startswith("$") and expr in var_defs and expr not in seen:
                seen.add(expr)
                return _collect_ccs_temp_refs(var_defs[expr], depth + 1, seen)
            return []
        if not isinstance(expr, tuple):
            return []
        fname, args = expr
        if fname == "LAG" and args:
            return _collect_ccs_temp_refs(args[0], depth + 1, seen)
        if fname == "LIMIT" and args:
            return _collect_ccs_temp_refs(args[0], depth + 1, seen)
        if fname != "STEAM_T" or len(args) != 2:
            return []
        hm_refs = [(key, pin) for key, pin in _collect_ccs_pin_refs(args[0]) if pin == "HM"]
        return [(key, args[1]) for key, _pin in hm_refs]

    # 对每个 OPC LHS 收集: LAG (递归但不跨 $var) + RS (支持 $var/NOT/RS_NOT 反相)
    lhs_lag_keys = {}   # {lhs_full: [lag_key, ...]}
    lhs_rs = {}         # {lhs_full: [(rs_key, inverted), ...]}  inverted=True 表示 NOT/RS_NOT
    lhs_ccs_pins = {}   # {lhs_full: [(ccs_key, pin), ...]}
    lhs_ccs_temps = {}  # {lhs_full: [(ccs_key, pressure_expr), ...]}
    for lhs, rhs in pairs:
        if not isinstance(lhs, str) or lhs.startswith("$"):
            continue
        lag_keys = _collect_lag_keys(rhs)
        if lag_keys:
            lhs_lag_keys[lhs] = lag_keys
        rs_keys = _collect_rs_keys(rhs)
        if rs_keys:
            lhs_rs[lhs] = rs_keys
        ccs_pins = _collect_ccs_pin_refs(rhs)
        if ccs_pins:
            lhs_ccs_pins[lhs] = ccs_pins
        ccs_temps = _collect_ccs_temp_refs(rhs)
        if ccs_temps:
            lhs_ccs_temps[lhs] = ccs_temps

    # 除了 LHS 锚定用的节点, 也把脚本里所有 RHS 引用的 OPC 节点一起读
    # (跟正常 OPC 循环一样收集 read_set), 让面板"读取"列在停止状态下也能看到全貌
    def _collect_rhs_opc(expr, out):
        if isinstance(expr, str):
            if expr.startswith("ns="):
                out.add(expr)
        elif isinstance(expr, tuple):
            for a in expr[1]:
                _collect_rhs_opc(a, out)
    rhs_opc = set()
    for _lhs, rhs in pairs:
        _collect_rhs_opc(rhs, rhs_opc)
    nodes_to_read = sorted(set(lhs_lag_keys.keys()) | set(lhs_rs.keys()) |
                           set(lhs_ccs_pins.keys()) | set(lhs_ccs_temps.keys()) |
                           rhs_opc)
    if not nodes_to_read:
        log_event("state", "📥 上载 Step 2 — 脚本里没有 LHS=LAG/RS(...) 的直接写, 跳过")
        return {"ok": True, "synced_lag": 0, "synced_rs": 0,
                "msg": "脚本里没有 LHS=LAG/RS(...) 直接写, 无需同步"}

    steps.append(f"  收集到 {len(lhs_lag_keys)} 个 LAG-LHS + {len(lhs_rs)} 个 RS-LHS"
                 f" + {len(lhs_ccs_pins)} 个 CCS-LHS + {len(lhs_ccs_temps)} 个 CCS温度-LHS"
                 f" (合并去重 {len(nodes_to_read)} 个 OPC 节点)")

    # ════════ Step 3: 读 DCS 当前值 + 无扰跟踪处理 ════════
    t0 = _time.perf_counter()
    async def _read():
        client = OPCClient(url)
        await client.connect(retry_count=3, retry_interval=2.0)
        try:
            vals = await client.read_values(nodes_to_read)
            return dict(zip(nodes_to_read, vals))
        finally:
            try: await client.disconnect()
            except Exception: pass
    try:
        val_map = asyncio.run(_read())
    except Exception as e:
        log_event("error", f"✗ 上载 Step 2 — DCS 读取失败: {e}")
        return {"ok": False, "step": 2, "error": f"读 DCS 失败: {e}",
                "msg": f"✗ Step 2 读 DCS 失败: {e}"}
    read_ms = (_time.perf_counter() - t0) * 1000
    no_val = sum(1 for v in val_map.values() if v is None)
    steps.append(f"✓ Step 2: 读 {len(nodes_to_read)} 个 LHS DCS 当前值 ({read_ms:.0f}ms, {no_val} 读不到)")

    # 无扰跟踪: LAG (含嵌套) + RS (含 RS_NOT 反相)
    synced_lag = 0
    synced_rs = 0
    anchored_lag = set()
    for lhs_full, keys in lhs_lag_keys.items():
        v = val_map.get(lhs_full)
        if v is None: continue
        v_float = float(v)
        for k in keys:
            if k not in anchored_lag:
                s.lag_state[k] = v_float
                anchored_lag.add(k)
                synced_lag += 1
    anchored_rs = set()
    for lhs_full, keys in lhs_rs.items():
        v = val_map.get(lhs_full)
        if v is None: continue
        for rs_key, inverted in keys:
            if rs_key in anchored_rs:
                continue
            # NOT/RS_NOT 输出 = NOT Q, 所以从 LHS 反算 Q = NOT LHS
            q = (not bool(v)) if inverted else bool(v)
            s.rs_state[rs_key] = q
            anchored_rs.add(rs_key)
            synced_rs += 1

    synced_ccs = 0
    ccs_targets = {}  # {ccs_key: {pin: [actual, ...]}}
    for lhs_full, refs in lhs_ccs_pins.items():
        v = val_map.get(lhs_full)
        if v is None:
            continue
        try:
            v_float = float(v)
        except (TypeError, ValueError):
            continue
        for ccs_key, pin in refs:
            ccs_targets.setdefault(ccs_key, {}).setdefault(pin, []).append(v_float)

    def _ccs_pin_value_map():
        out = {}
        for key, pins in ccs_targets.items():
            for pin, vals_for_pin in pins.items():
                if vals_for_pin:
                    out[(key, pin)] = sum(vals_for_pin) / len(vals_for_pin)
        return out

    def _eval_anchor_expr(expr, ccs_pin_values, depth=0, seen=None):
        """用已锚定的模型管脚和本次 OPC 读值, 静态求表达式值。"""
        if seen is None:
            seen = set()
        if depth > 12:
            return None
        if isinstance(expr, (int, float)):
            return float(expr)
        if isinstance(expr, str):
            if expr.startswith("$"):
                if expr in var_defs and expr not in seen:
                    seen.add(expr)
                    return _eval_anchor_expr(var_defs[expr], ccs_pin_values, depth + 1, seen)
                return None
            v = val_map.get(expr)
            try:
                return None if v is None else float(v)
            except (TypeError, ValueError):
                return None
        if not isinstance(expr, tuple):
            return None
        if expr[0] == "INST_PIN":
            inst_name, pin = expr[1][0].split(".", 1)
            inst_rhs = var_defs.get(inst_name)
            if not (isinstance(inst_rhs, tuple) and inst_rhs[0] in MODEL_FACTORIES):
                return None
            key = (inst_rhs[0], make_hashable(inst_rhs[1]))
            return ccs_pin_values.get((key, pin))
        fname, args = expr
        vals = [_eval_anchor_expr(a, ccs_pin_values, depth + 1, seen) for a in args]
        if any(v is None for v in vals):
            return None
        try:
            if fname == "ADD": return vals[0] + vals[1]
            if fname == "SUB": return vals[0] - vals[1]
            if fname == "MUL": return vals[0] * vals[1]
            if fname == "DIV": return vals[0] / vals[1] if vals[1] != 0 else None
            if fname == "MAX": return max(vals[0], vals[1])
            if fname == "MIN": return min(vals[0], vals[1])
            if fname == "LIMIT": return max(vals[1], min(vals[2], vals[0]))
        except (TypeError, ValueError, ZeroDivisionError):
            return None
        return None

    ccs_pin_values = _ccs_pin_value_map()
    synced_ccs_hm_from_temp = 0
    for lhs_full, refs in lhs_ccs_temps.items():
        t_actual = val_map.get(lhs_full)
        if t_actual is None:
            continue
        try:
            t_actual = float(t_actual)
        except (TypeError, ValueError):
            continue
        for ccs_key, pressure_expr in refs:
            p_actual = _eval_anchor_expr(pressure_expr, ccs_pin_values)
            if p_actual is None:
                continue
            hm_actual = steam_h_from_Tp(t_actual, p_actual)
            if hm_actual is None:
                continue
            ccs_targets.setdefault(ccs_key, {}).setdefault("HM", []).append(hm_actual)
            ccs_pin_values[(ccs_key, "HM")] = hm_actual
            synced_ccs_hm_from_temp += 1

    for ccs_key, pin_vals in ccs_targets.items():
        fname = ccs_key[0]
        spec = MODEL_FACTORIES.get(fname)
        params = get_factory_params(fname)
        if spec is None or params is None:
            continue
        handle = s.ccs_state.get(ccs_key)
        if handle is None:
            handle = ModelHandle(spec.make(params), spec.pins)
            s.ccs_state[ccs_key] = handle
        if not hasattr(handle.model, "get_state") or not hasattr(handle.model, "set_state"):
            continue
        st = handle.model.get_state()
        anchored_outputs = dict(handle.outputs)
        changed = False
        for pin, vals_for_pin in pin_vals.items():
            actual = sum(vals_for_pin) / len(vals_for_pin)
            if pin == "NE":
                st["Ne"] = actual
                anchored_outputs["NE"] = actual
                changed = True
            elif pin == "HM":
                st["hm"] = actual
                anchored_outputs["HM"] = actual
                changed = True
            elif pin == "PST":
                dp = params.get("steam", {}).get("dp", {})
                a = float(dp.get("a", 0.0))
                b = float(dp.get("b", 0.0))
                if abs(1.0 - a) > 1e-9:
                    # pst = pm - (a*pm + b) = (1-a)*pm - b
                    st["pm"] = (actual + b) / (1.0 - a)
                    anchored_outputs["PST"] = actual
                    changed = True
        if changed:
            if "Ne" in st and "rB" in st and hasattr(handle.model, "curve_ub_from_ne"):
                try:
                    ub_ref = handle.model.curve_ub_from_ne(st["Ne"])
                except Exception:
                    ub_ref = None
                if ub_ref is not None:
                    # CCS_660 恢复论文结构后, rB/煤粉延迟会继续影响汽压动态。
                    # 上载锚定输出时也同步内部煤量, 避免旧 seed 或上一工况拖着模型漂移。
                    st["rB"] = float(ub_ref)
                    st["delay_q"] = []
                    st["delay_dt"] = 0.0
            handle.model.set_state(st)
            handle.outputs = {
                pin: anchored_outputs[pin]
                for pin in handle.pins
                if pin in anchored_outputs
            }
            handle.hold_once = bool(handle.outputs)
            handle.last_cycle = -1
            synced_ccs += 1

    # 清 last_written, 强制下周期重写一遍同步 DCS
    s.last_written = {}
    # 清掉没锚定的 LAG state — 否则旧 run 的残留 y_prev 可能在 LIMIT 门控下卡住, 让锚定值
    # 传不出去 (典型: DPU.TC = LAG($T_sep, 10); $T_sep = LIMIT(LAG(..., 120), 350, 480).
    # 外层锚 412, 但内层 LAG 旧残留 273 < 350, LIMIT 钳到 350, 外层 LAG 跌向 350).
    # 删掉非锚定 key 后下周期默认 y_prev=当前x (跟踪初始化), 算法链合理起步.
    cleared_lag = 0
    for k in list(s.lag_state.keys()):
        if k not in anchored_lag:
            del s.lag_state[k]; cleared_lag += 1
    # 把刚才读到的 DCS 现状直接灌进 last_read, 右侧"实时值"面板就能反映 (否则面板还是上次跑停残留)
    for node, v in val_map.items():
        if v is not None:
            try: s.last_read[node] = float(v)
            except (TypeError, ValueError):
                try: s.last_read[node] = v   # 非数值 (bool 等) 原样存
                except Exception: pass
    # 模拟一周期更新 $var + LHS 显示值 (用 sim 副本 + dt=0, 不影响真实 lag_state/rs_state)
    # 否则 panel 显示的 $M_X 等中间变量是上次跑停下来的 stale, 跟刚读的 DCS 对不上
    sim = EvalState(s, cycle_count=s.cycle_count + 1)
    refreshed = 0
    for lhs, rhs in pairs:
        try:
            v = eval_rhs(rhs, val_map, sim, dt=0.0)   # dt=0 → LAG y_prev 不前进
        except SkipCycle:
            continue
        if v is None: continue
        s.last_values[lhs] = v
        if isinstance(lhs, str) and lhs.startswith("$"):
            sim.intermediates[lhs] = v   # ★ 关键: 下一对 RHS 用 $var 时要在 sim 里找得到
            s.intermediates[lhs] = v
        refreshed += 1
    steps.append(f"✓ Step 3: 无扰跟踪同步 — {synced_lag} 个 LAG + {synced_rs} 个 RS + {synced_ccs} 个 CCS"
                 f" (温度反算 HM {synced_ccs_hm_from_temp} 点), last_written 清空, 非锚 LAG 清 {cleared_lag} 个")
    steps.append(f"  → 刷新面板显示值: {len(val_map)} 个 DCS 节点 → last_read, 算 {refreshed} 对 LHS → last_values/$var")
    steps.append("✓ Step 4: 现在可以点【▶ 运行】, 第 1 周期写出去 = DCS 现状, 后续按 τ 平滑过渡")

    log_event("state",
              f"📥 上载: LAG {synced_lag} (含嵌套) + RS {synced_rs} (含 RS_NOT) ← 工程当前值",
              {"synced_lag": synced_lag, "synced_rs": synced_rs,
               "synced_ccs": synced_ccs,
               "synced_ccs_hm_from_temp": synced_ccs_hm_from_temp,
               "no_val": no_val, "url": url, "probe_ms": int(probe_ms), "read_ms": int(read_ms)})
    return {"ok": True,
            "synced_lag": synced_lag, "synced_rs": synced_rs,
            "synced_ccs": synced_ccs,
            "synced_ccs_hm_from_temp": synced_ccs_hm_from_temp,
            "no_val": no_val,
            "lhs_count": len(nodes_to_read),
            "msg": "\n".join(steps)}


def dryrun_preview(opc_url: Optional[str] = None) -> dict:
    """干运行预演: 读 DCS 现状 → 用脚本算一遍 → 对每个 OPC LHS 报告
    (算出来要写的值 vs DCS 现在的实际值 vs 差值 vs 风险等级).

    用法:
    - 状态量 (LAG/RS): 已被 upload 锚到 DCS → 算出 ≈ DCS, diff 应该 0
    - 非状态量 (SEL/直通/算术): diff 大 = 公式 bug 或量纲不一致
    - 前置: OPC 循环已停; 建议先点 上载 把 lag_state/rs_state 锚好
    """
    import asyncio
    s = get_state()
    if s.running:
        return {"ok": False, "error": "OPC 循环在运行, 请先点【■ 停止】再预演"}
    pairs = s.pairs
    if not pairs:
        sp = proj.paths().script
        if not sp.exists():
            return {"ok": False, "error": f"{sp} 不存在"}
        try:
            pairs = parse_script(sp.read_text(encoding="utf-8"))
        except ParseError as e:
            return {"ok": False, "error": f"脚本 parse 失败: {e}"}
    url = opc_url or get_endpoint_config()["url"]

    # 收集所有 OPC 节点 (LHS + RHS)
    all_opc = set()
    def _collect(expr):
        if isinstance(expr, str):
            if expr.startswith("ns="): all_opc.add(expr)
        elif isinstance(expr, tuple):
            for a in expr[1]: _collect(a)
    for lhs, rhs in pairs:
        if isinstance(lhs, str) and lhs.startswith("ns="):
            all_opc.add(lhs)
        _collect(rhs)

    # 读 DCS
    async def _read():
        client = OPCClient(url)
        await client.connect(retry_count=2, retry_interval=1.0)
        try:
            nodes = sorted(all_opc)
            vals = await client.read_values(nodes)
            return dict(zip(nodes, vals))
        finally:
            try: await client.disconnect()
            except Exception: pass
    try:
        val_map = asyncio.run(_read())
    except Exception as e:
        return {"ok": False, "error": f"OPC 读失败: {e}"}

    # 模拟一个周期 (用当前 lag_state/rs_state 副本, intermediates 从空算起)
    sim = EvalState(s, cycle_count=s.cycle_count + 1)

    def _classify(rhs):
        if isinstance(rhs, tuple): return rhs[0]
        if isinstance(rhs, (int, float)): return "const"
        if isinstance(rhs, str): return "var" if rhs.startswith("$") else "direct"
        return "?"

    def _risk(diff_rel, kind):
        # 状态量: 锚定后算出 ≈ DCS, 容忍度更紧
        if kind in ("LAG", "RS", "RS_NOT"):
            if diff_rel < 0.005: return "ok"
            if diff_rel < 0.05:  return "info"
            return "warning"
        # 非状态量: 容忍度宽
        if diff_rel < 0.01: return "ok"
        if diff_rel < 0.1:  return "info"
        if diff_rel < 0.5:  return "warning"
        return "risk"

    results = []
    skipped = 0
    for lhs, rhs in pairs:
        try:
            v = eval_rhs(rhs, val_map, sim, dt=0.2)
        except SkipCycle:
            skipped += 1; continue
        if v is None: continue
        if isinstance(lhs, str) and lhs.startswith("$"):
            sim.intermediates[lhs] = v
            continue
        # OPC LHS
        actual = val_map.get(lhs)
        kind = _classify(rhs)
        item = {
            "lhs": lhs,
            "lhs_short": lhs.replace("ns=0;s=", "").replace(".HW.", ".").replace(".PV", ""),
            "kind": kind,
        }
        if isinstance(v, bool):
            item["computed"] = bool(v); item["computed_num"] = 1.0 if v else 0.0
        elif isinstance(v, (int, float)):
            item["computed"] = float(v); item["computed_num"] = float(v)
        else:
            item["computed"] = str(v); item["computed_num"] = None
        if isinstance(actual, bool):
            item["actual"] = bool(actual); item["actual_num"] = 1.0 if actual else 0.0
        elif isinstance(actual, (int, float)):
            item["actual"] = float(actual); item["actual_num"] = float(actual)
        elif actual is None:
            item["actual"] = None; item["actual_num"] = None
        else:
            item["actual"] = str(actual); item["actual_num"] = None
        # 计算 diff + 风险
        if item["computed_num"] is not None and item["actual_num"] is not None:
            diff = item["computed_num"] - item["actual_num"]
            item["diff"] = diff
            denom = max(abs(item["actual_num"]), 1.0)
            item["rel"] = abs(diff) / denom
            item["risk"] = _risk(item["rel"], kind)
        else:
            item["diff"] = None; item["rel"] = None
            item["risk"] = "no_actual" if item["actual"] is None else "non_numeric"
        results.append(item)

    # 排序: 风险大在前
    risk_order = {"risk": 0, "warning": 1, "info": 2, "non_numeric": 3, "no_actual": 4, "ok": 5}
    results.sort(key=lambda x: (risk_order.get(x.get("risk", "ok"), 99), -(x.get("rel") or 0)))

    summary = {"total": len(results), "skipped": skipped, "url": url, "nodes_read": len(val_map)}
    for r in ("risk", "warning", "info", "non_numeric", "no_actual", "ok"):
        summary[r] = sum(1 for x in results if x.get("risk") == r)
    return {"ok": True, "items": results, "summary": summary}


def prune_state_to_pairs(pairs: list) -> dict:
    """保存脚本时调用 — 清掉新脚本不再引用的 LAG/RS/CCS state key,
    保留还在用的状态量. 让镜像保存不带历史脚本残留的死状态.

    收集策略: 走 pairs 的 RHS 树, 看到 LAG/RS/RS_NOT/模型工厂就记下其 state_key,
    然后对 lag_state/rs_state/ccs_state 三个 dict 做白名单过滤.

    INST_PIN 的 args 是 ["$YQ3.PST"], 不会触发 LAG/RS/CCS 收集.

    返回各类被剪掉的条目数.
    """
    s = get_state()
    live: set = set()

    def _walk(expr):
        if not isinstance(expr, tuple):
            return
        fname, args = expr
        if fname == "INST_PIN":
            return
        if fname == "LAG":
            live.add(("LAG", make_hashable(args)))
        elif fname in ("RS", "RS_NOT"):
            live.add(("RS", make_hashable(args)))
        elif fname in MODEL_FACTORIES:
            live.add((fname, make_hashable(args)))
        for a in args:
            _walk(a)

    for _, rhs in pairs:
        _walk(rhs)

    before = {"lag": len(s.lag_state), "rs": len(s.rs_state), "ccs": len(s.ccs_state)}
    s.lag_state = {k: v for k, v in s.lag_state.items() if k in live}
    s.rs_state  = {k: v for k, v in s.rs_state.items()  if k in live}
    s.ccs_state = {k: v for k, v in s.ccs_state.items() if k in live}
    pruned = {
        "lag": before["lag"] - len(s.lag_state),
        "rs":  before["rs"]  - len(s.rs_state),
        "ccs": before["ccs"] - len(s.ccs_state),
    }
    total = sum(pruned.values())
    if total > 0:
        log_event("state",
                  f"🧹 保存时清理过期状态 (LAG {pruned['lag']} / RS {pruned['rs']} / CCS {pruned['ccs']})",
                  pruned)
    return pruned


def reset_persistent_state() -> dict:
    """显式清空持久状态 (RS/LAG/中间变量/CCS 模型) — 用户想"从头开始"时调用"""
    s = get_state()
    n = {"rs": len(s.rs_state), "lag": len(s.lag_state),
         "var": len(s.intermediates), "ccs": len(s.ccs_state)}
    s.rs_state = {}
    s.lag_state = {}
    s.intermediates = {}
    s.ccs_state = {}
    s.last_values = {}
    s.last_read = {}
    s.last_written = {}
    try:
        snapshot_path().unlink(missing_ok=True)
    except Exception:
        pass
    logger.info(f"持久状态已清空: {n}")
    log_event("state", f"🔥 清空状态 (RS {n['rs']} / LAG {n['lag']} / $var {n['var']} / CCS {n['ccs']})", n)
    return n
