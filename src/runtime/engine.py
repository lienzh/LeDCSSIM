# -*- coding: utf-8 -*-
"""OPC 闭环运行引擎 — 读 -> 算 -> 写, 启停、在线下装、状态与诊断

执行语义 (每周期):
    1. 批量读所有 RHS 引用的 OPC 节点
    2. 按脚本行顺序逐对求值 (evaluate_cycle); $var 当周期即可被后续行引用
    3. 只写与 DCS 现值不同的 LHS (AI/DI 直接写 PV, 类型兜底在 OPCClient)
    4. 连续多周期不一致才判 "写后未生效" (NTVDPU 写入约 1 秒生效)
"""
import asyncio
import logging
import re
import threading
import time
from typing import Callable, List, Optional, Tuple, Union

from src import project as proj
from src.dsl.errors import SkipCycle
from src.dsl.evaluator import ModelHandle, collect_nodes, eval_rhs
from src.opc_client.client import OPCClient

from .endpoint import get_endpoint_config, probe_now
from .events import log_event, recent_logs
from .state import get_state, jsonable_value_map, reset_state

logger = logging.getLogger(__name__)


# 写后未生效判定: NTVDPU 写入有延迟,模拟量还会有工程量舍入/量化误差。
WRITE_INEFFECTIVE_GRACE_CYCLES = 5
WRITE_INEFFECTIVE_ABS_TOL = 0.1
WRITE_INEFFECTIVE_REL_TOL = 0.001


def write_effectively_equal(want, actual) -> bool:
    """判断 DCS 实际值是否已足够接近本周期写入目标。"""
    try:
        w = 1.0 if want is True else 0.0 if want is False else float(want)
        a = 1.0 if actual is True else 0.0 if actual is False else float(actual)
    except (TypeError, ValueError):
        return want == actual
    if isinstance(want, bool) or isinstance(actual, bool):
        return abs(w - a) < 0.5
    tol = max(WRITE_INEFFECTIVE_ABS_TOL, abs(w) * WRITE_INEFFECTIVE_REL_TOL)
    return abs(w - a) <= tol


def summarize_pairs(pairs) -> dict:
    """统计 LHS 分类 + 函数使用 (debug 用)"""
    from collections import Counter
    lhs_type = Counter()
    fn_use = Counter()
    for lhs, rhs in pairs:
        if isinstance(lhs, str):
            if lhs.startswith("$"): lhs_type["$中间变量"] += 1
            elif ".HW." in lhs:
                m = re.search(r"\.HW\.([A-Z]+)\d+\.PV", lhs)
                lhs_type[m.group(1) if m else "HW其他"] += 1
            elif ".SH" in lhs: lhs_type["SH段"] += 1
            else: lhs_type["其他"] += 1
        # 递归数函数
        def walk(node):
            if isinstance(node, tuple):
                fn_use[node[0]] += 1
                for a in node[1]: walk(a)
        walk(rhs)
    return {"lhs_by_type": dict(lhs_type), "function_usage": dict(fn_use)}


def _node_refs(expr):
    """表达式里引用的 OPC 节点 (按出现顺序, 找 skip 原因用)"""
    if isinstance(expr, str) and not expr.startswith("$"):
        yield expr
    elif isinstance(expr, tuple):
        for a in expr[1]:
            yield from _node_refs(a)


def evaluate_cycle(pairs, val_by_node: dict, s, dt: float) -> dict:
    """算一个周期: 按脚本行顺序逐对求值, 返回本周期要写 OPC 的 {lhs: value}.

    - $var 结果写进 s.intermediates, 同周期后续行即可引用
    - RHS 数据不全 (SkipCycle) 或求值异常的整对记入 s.skip_count / s.skip_cause, 不影响其它行
    - 每个 LAG 每周期最多推进一次 (多目标行 / 多处引用同一 LAG 不会加速)
    - 模型实例赋给 OPC 节点视为脚本写错, 记 skip
    在线循环与离线运行共用本函数, 两条路径语义一致.
    """
    writes: dict = {}
    s.lag_stepped = set()      # 新周期: 每个 LAG 最多推进一次
    for lhs, rhs in pairs:
        try:
            v = eval_rhs(rhs, val_by_node, s, dt)
        except SkipCycle:
            # 整对静默失败 — 记录 lhs + 找出第一个 None 的源
            s.skip_count[lhs] = s.skip_count.get(lhs, 0) + 1
            if lhs not in s.skip_cause:
                for node in _node_refs(rhs):
                    if val_by_node.get(node) is None:
                        s.skip_cause[lhs] = node
                        break
                else:
                    # 全是中间变量没值
                    for a in (rhs[1] if isinstance(rhs, tuple) else []):
                        if isinstance(a, str) and a.startswith("$") \
                                and a not in s.intermediates:
                            s.skip_cause[lhs] = a
                            break
            continue
        except Exception as e:
            # 单行异常 (如 0 的负数次幂、模型 step 抛错) 只跳过该行, 不作废整个周期
            s.skip_count[lhs] = s.skip_count.get(lhs, 0) + 1
            if lhs not in s.skip_cause:
                s.skip_cause[lhs] = f"求值异常: {type(e).__name__}: {e}"
                logger.warning(f"求值异常, 跳过 {lhs}: {type(e).__name__}: {e}")
            continue
        if v is None:
            continue
        s.last_values[lhs] = v
        if lhs.startswith("$"):
            s.intermediates[lhs] = v
        else:
            # 模型实例不能写到 OPC 节点 — 用户大概率写错了
            if isinstance(v, ModelHandle):
                s.skip_count[lhs] = s.skip_count.get(lhs, 0) + 1
                s.skip_cause[lhs] = "模型实例只能绑到 $var (如 $YQ3=CCS_660(...)), 读管脚用 $YQ3.PST"
                continue
            writes[lhs] = v
    return writes


def get_status() -> dict:
    s = get_state()
    avg = lambda lst: (sum(lst) / len(lst)) if lst else 0.0
    avg_read = avg(s.recent_read_ms)
    avg_write = avg(s.recent_write_ms)
    avg_cycle = avg(s.recent_cycle_ms)
    dt_ms = s.dt * 1000
    load_pct = (avg_cycle / dt_ms * 100) if dt_ms > 0 else 0.0
    n_write_ineffective = sum(
        1 for n in s.ineffective_streak.values()
        if n >= WRITE_INEFFECTIVE_GRACE_CYCLES
    )
    return {
        "running": s.running,
        "cycle_count": s.cycle_count,
        "read_count": s.read_count,
        "write_count": s.write_count,
        # 累计次数 + 涉及不同节点数 (区分: 1 个节点持续失败 vs 多个节点偶发失败)
        "write_fail_total": sum(s.node_write_fail.values()),
        "write_fail_nodes": len(s.node_write_fail),
        "read_fail_total": sum(s.node_read_fail.values()),
        "read_fail_nodes": len(s.node_read_fail),
        "write_ineffective": n_write_ineffective,
        # 当前内存里的持久状态计数 (镜像 save 前对比用)
        "memory_rs_count": len(s.rs_state),
        "memory_lag_count": len(s.lag_state),
        "memory_var_count": len(s.intermediates),
        # 静默跳过 (RHS 读不到, 整对赋值无效) — 最易被忽略
        "skipped_pairs": len(s.skip_count),
        "skipped_total": sum(s.skip_count.values()),
        "last_error": s.last_error,
        "started_at": s.started_at,
        "uptime_s": (time.time() - s.started_at) if s.started_at else 0,
        "pairs_count": len(s.pairs),
        "dt": s.dt,
        "opc_url": s.opc_url,
        "last_values": jsonable_value_map(s.last_values),
        "last_read": s.last_read,
        "avg_read_ms": round(avg_read, 1),
        "avg_write_ms": round(avg_write, 1),
        "avg_cycle_ms": round(avg_cycle, 1),
        "dt_ms": round(dt_ms, 0),
        "load_pct": round(load_pct, 1),
    }


def get_debug() -> dict:
    """完整 debug 包: 状态 + 摘要 + 失败 + 写后未生效 + 日志"""
    s = get_state()
    ineffective = []
    for k, streak in s.ineffective_streak.items():
        if streak < WRITE_INEFFECTIVE_GRACE_CYCLES:
            continue
        if isinstance(k, str) and k.startswith("$"): continue
        actual = s.last_read.get(k)
        want = s.last_values.get(k)
        if actual is None or want is None: continue
        ineffective.append({"node": k, "wrote": want, "actual": actual, "streak": streak})
    ineffective.sort(key=lambda x: -x["streak"])
    return {
        "running": s.running,
        "uptime_s": (time.time() - s.started_at) if s.started_at else 0,
        "cycle_count": s.cycle_count,
        "read_count": s.read_count,
        "write_count": s.write_count,
        "last_error": s.last_error,
        "opc_url": s.opc_url,
        "dt": s.dt,
        "pairs_count": len(s.pairs),
        "pairs_summary": summarize_pairs(s.pairs),
        # 写后未生效 (最严重的问题, 没报错但实际没生效)
        "write_ineffective": ineffective[:30],
        # 静默跳过 — RHS 节点读不到导致整对赋值跳过
        "top_skipped": sorted(
            [(lhs, s.skip_count[lhs], s.skip_cause.get(lhs, "?"))
             for lhs in s.skip_count],
            key=lambda x: -x[1])[:30],
        # 节点级 OPC 层面失败 (server 直接拒)
        "top_read_fail": sorted(s.node_read_fail.items(), key=lambda x: -x[1])[:20],
        "top_write_fail": sorted(s.node_write_fail.items(), key=lambda x: -x[1])[:20],
        "logs": recent_logs(100),
    }


def switch_project(name: str) -> dict:
    """切换激活工程 — 仅停止态允许. 全量重建运行内存状态 + 立即探活新工程端点."""
    if get_state().running:
        return {"ok": False, "error": "OPC 循环运行中, 先点【■ 停止】再切工程"}
    try:
        proj.set_active(name)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    reset_state()      # RS/LAG/$var/模型实例全清 — 不能把 A 工程状态带进 B 工程
    log_event("project", f"📂 切换工程 → {name}")
    try:
        probe_now()
    except Exception:
        pass
    return {"ok": True, "active": name}


async def _opc_loop(initial_pairs: List[Tuple[str, Union[str, float]]], dt: float,
                    opc_url: str, on_cycle: Optional[Callable] = None):
    s = get_state()
    s.pairs = initial_pairs   # 保证 swap 入口拿到同一份
    client = OPCClient(opc_url)
    try:
        await client.connect(retry_count=3, retry_interval=2.0)
    except Exception as e:
        s.last_error = f"OPC 连接失败: {e}"
        s.running = False
        return
    logger.info(f"OPC 已连接, 进入循环 dt={dt}s, {len(initial_pairs)} 对")

    # 自动重连状态: 连续 N 周期全部读不到值 → 视为连接断, 尝试重连
    consec_fail = 0
    RECONNECT_THRESHOLD = 10   # 10 周期 (~2 秒) 全失败就重连
    BACKOFF_AFTER_FAIL = 5     # 重连失败后等 5 秒再试

    # 预解析:所有需要读的 OPC 节点 (去重)
    # 只收 RHS 引用的节点 — 求值要用. LHS 不读(用户的脚本范围外不浪费 OPC 通讯)
    def _rebuild_read_set(pairs_):
        rs = set()
        for _lhs, rhs in pairs_:
            collect_nodes(rhs, rs)
        return list(rs)
    # 初始 read_nodes + 引用追踪 (每周期看 s.pairs 是不是被 swap 了)
    read_nodes = _rebuild_read_set(initial_pairs)
    last_pairs_ref = initial_pairs

    try:
        while s.running:
            cycle_t0 = time.perf_counter()
            read_ms = 0.0
            write_ms = 0.0
            # ★ 在线下装: 看 s.pairs 是不是被 swap 了 (引用比较, O(1))
            # 是 → 重算 read_set, 后续步骤用新 pairs. 不停 OPC 连接, 不断流.
            current_pairs = s.pairs
            if current_pairs is not last_pairs_ref:
                read_nodes = _rebuild_read_set(current_pairs)
                logger.info(f"♻ 在线下装: pairs {len(last_pairs_ref)} → "
                            f"{len(current_pairs)} 对, read_set → {len(read_nodes)} 节点")
                last_pairs_ref = current_pairs
            try:
                # 1. 批量读 (计时)
                if read_nodes:
                    r_t0 = time.perf_counter()
                    raw = await client.read_values(read_nodes)
                    read_ms = (time.perf_counter() - r_t0) * 1000
                    val_by_node = dict(zip(read_nodes, raw))
                    s.last_read = {k: v for k, v in val_by_node.items() if v is not None}
                    s.read_count += len(read_nodes)
                    # 节点级读失败统计
                    n_ok = 0
                    for n, v in val_by_node.items():
                        if v is None:
                            s.node_read_fail[n] = s.node_read_fail.get(n, 0) + 1
                        else:
                            n_ok += 1
                    # 自动重连判定: 全部读不到 → 视为连接断
                    if n_ok == 0:
                        consec_fail += 1
                    else:
                        consec_fail = 0
                else:
                    val_by_node = {}

                # OPC 自动重连 — NTVDPU 重启 / 网络抖动恢复
                if consec_fail >= RECONNECT_THRESHOLD:
                    logger.warning(f"连续 {consec_fail} 周期全部读失败, 重连 OPC")
                    log_event("opc-err", f"⚠ OPC 断连: 连续 {consec_fail} 周期读失败, 重连中",
                              {"opc_url": opc_url})
                    try: await client.disconnect()
                    except Exception: pass
                    client = OPCClient(opc_url)
                    try:
                        await client.connect(retry_count=2, retry_interval=2.0)
                        # 重连后 NTVDPU 端所有值可能被重置, 清 last_written
                        # 让所有 LHS 强制重写一次, 避免"跳过未变化"误判
                        s.last_written = {}
                        logger.info(f"OPC 重连成功, RS/LAG 状态保持, "
                                    f"last_written 清空 → 下周期所有 LHS 重写")
                        log_event("opc", "🔗 OPC 重连成功 (RS/LAG/$var 保留, last_written 清)",
                                  {"opc_url": opc_url})
                        consec_fail = 0
                    except Exception as e:
                        logger.warning(f"OPC 重连失败, 等 {BACKOFF_AFTER_FAIL}s 再试: {e}")
                        s.last_error = f"OPC 断连: {e}"
                        log_event("opc-err", f"✗ OPC 重连失败 (等 {BACKOFF_AFTER_FAIL}s 再试)",
                                  {"opc_url": opc_url, "error": str(e)})
                        await asyncio.sleep(BACKOFF_AFTER_FAIL)
                        continue   # 跳过本周期的求值/写入

                # 2. 计算每个 lhs 的目标值 (用本周期开头捕获的 current_pairs, 避免 mid-cycle swap 错乱)
                writes = evaluate_cycle(current_pairs, val_by_node, s, dt)

                # 3. 批量写 (写规则: 实际值不等于目标才写, 避免被组态覆盖时永远不重试)
                def _eq(a, b):
                    """归一比较 (True/False/0/1 视为同类)"""
                    if a is None or b is None: return False
                    try:
                        na = 1 if a is True else 0 if a is False else float(a)
                        nb = 1 if b is True else 0 if b is False else float(b)
                        return abs(na - nb) < 0.01
                    except (TypeError, ValueError):
                        return str(a) == str(b)
                writes_changed = {}
                for lhs, v in writes.items():
                    actual = s.last_read.get(lhs)
                    if actual is not None and _eq(actual, v):
                        # DCS 实际值已经等于目标 → 跳过
                        continue
                    if actual is None and _eq(s.last_written.get(lhs), v):
                        # 读不回来 (如 SH 段), 退回 last_written 判定
                        continue
                    writes_changed[lhs] = v
                if writes_changed:
                    w_t0 = time.perf_counter()
                    write_results = await client.write_values(writes_changed)
                    write_ms = (time.perf_counter() - w_t0) * 1000
                    n_ok = 0
                    for lhs, ok in write_results.items():
                        if ok:
                            s.last_written[lhs] = writes_changed[lhs]
                            s.node_write_ok[lhs] = s.node_write_ok.get(lhs, 0) + 1
                            n_ok += 1
                        else:
                            s.node_write_fail[lhs] = s.node_write_fail.get(lhs, 0) + 1
                    s.write_count += n_ok

                # 4. 写后未生效持续判定: 连续多周期且超出模拟量容差才算
                for lhs_n, want in s.last_values.items():
                    if isinstance(lhs_n, str) and lhs_n.startswith("$"):
                        continue
                    actual = s.last_read.get(lhs_n)
                    if actual is None:
                        s.ineffective_streak[lhs_n] = 0
                        continue
                    if write_effectively_equal(want, actual):
                        s.ineffective_streak[lhs_n] = 0
                    else:
                        s.ineffective_streak[lhs_n] = s.ineffective_streak.get(lhs_n, 0) + 1

                s.cycle_count += 1
                s.last_error = None
                if on_cycle is not None:
                    # 周期完整结束后回调 (CLI 记录数据用); 在循环线程里执行, 不会读到半个周期
                    try:
                        on_cycle(s)
                    except Exception as e:
                        logger.warning(f"on_cycle 回调异常 (忽略): {e}")
            except Exception as e:
                s.last_error = f"周期 #{s.cycle_count + 1} 异常: {e}"
                logger.warning(s.last_error)

            # 周期总耗时 + 滚动统计 (最近 20 周期)
            cycle_ms = (time.perf_counter() - cycle_t0) * 1000
            s.recent_read_ms.append(read_ms)
            s.recent_write_ms.append(write_ms)
            s.recent_cycle_ms.append(cycle_ms)
            if len(s.recent_cycle_ms) > 20:
                s.recent_read_ms.pop(0)
                s.recent_write_ms.pop(0)
                s.recent_cycle_ms.pop(0)

            # 节拍
            sleep_s = max(0, dt - cycle_ms / 1000)
            await asyncio.sleep(sleep_s)
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
        logger.info(f"OPC 循环退出, 共 {s.cycle_count} 周期")


def swap_pairs(new_pairs: List[Tuple[str, Union[str, float]]]) -> dict:
    """在线下装 (hot swap): 原子替换 s.pairs, 不停 OPC 循环, 0 断流.

    机制:
        - _opc_loop 每周期开头都从 s.pairs 取最新引用 (`current_pairs = s.pairs`)
        - 引用变了 → 重算 read_set, 本周期就用新 pairs 算 LHS
        - GIL 保证 s.pairs = ... 是原子赋值, 不会读到半个 list

    没在跑时调用 → 等价于直接赋值 s.pairs, 下次点 ▶ 运行用它.

    状态影响:
        - 旧 LAG/RS key 在 lag_state/rs_state 里残留 (不被引用就不会更新, 无害)
        - 新 LAG/RS key 没锚定 → 按 eval_rhs 默认 track-init (y_prev = 当前输入)
        - last_written 不动 (老 LHS 已经写过的 DCS 端值仍记着; 新 LHS 第 1 周期会强制写)
    """
    s = get_state()
    old_count = len(s.pairs)
    new_count = len(new_pairs)
    s.pairs = new_pairs   # GIL 原子赋值, _opc_loop 下个周期开头就拿到
    if s.running:
        log_event("run",
                  f"♻ 在线下装 ({old_count} → {new_count} 对, 0 断流)",
                  {"old_count": old_count, "new_count": new_count})
        return {"ok": True, "hot_swapped": True, "old_count": old_count,
                "new_count": new_count,
                "msg": f"♻ 在线下装 {old_count} → {new_count} 对, OPC 不停顿"}
    else:
        return {"ok": True, "hot_swapped": False, "old_count": old_count,
                "new_count": new_count,
                "msg": f"已替换 pairs ({old_count} → {new_count} 对, 待 ▶ 运行)"}


def start(pairs: List[Tuple[str, Union[str, float]]],
          dt: float = 1.0, opc_url: Optional[str] = None,
          on_cycle: Optional[Callable] = None) -> Tuple[bool, str]:
    """启动 OPC 循环线程. on_cycle(state): 可选, 每个完整周期结束后在循环线程里调用 (viewer 不用)."""
    s = get_state()
    if s.running:
        return False, "已在运行,请先停止"
    s.pairs = pairs
    s.dt = dt
    # 优先用调用方指定的 URL; 否则按 endpoint 配置 (mode=local|vm) 解析
    s.opc_url = opc_url or get_endpoint_config()["url"]
    # 运行时计数清零, 但持久状态 (rs/lag/中间变量) 不清 —
    # 用户在线组态/热重启脚本时, RS 锁存等保持的量不丢
    s.cycle_count = 0
    s.read_count = 0
    s.write_count = 0
    s.last_error = None
    # 失败统计每次启动重新累计
    s.node_read_fail = {}
    s.node_write_fail = {}
    s.node_write_ok = {}
    s.skip_count = {}
    s.skip_cause = {}
    s.ineffective_streak = {}
    s.started_at = time.time()
    s.running = True
    # 持久状态: rs_state / lag_state / intermediates / last_values / last_read / last_written
    # 均保留. 改脚本后, 旧 key 残留无害 (新脚本用新 key)

    def _runner():
        try:
            s.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(s.loop)
            s.loop.run_until_complete(_opc_loop(s.pairs, s.dt, s.opc_url, on_cycle))
        finally:
            if s.loop:
                s.loop.close()
            s.loop = None
            s.running = False

    s.thread = threading.Thread(target=_runner, daemon=True, name="opc-runtime")
    s.thread.start()
    log_event("run", f"▶ 启动 OPC 循环 ({len(pairs)} 对, dt={dt*1000:.0f}ms)",
              {"pairs": len(pairs), "dt_ms": dt * 1000, "opc_url": s.opc_url})
    return True, f"已启动 {len(pairs)} 对,周期 {dt*1000:.0f}ms"


def stop() -> Tuple[bool, str]:
    s = get_state()
    if not s.running:
        return False, "未在运行"
    s.running = False
    log_event("stop", f"■ 停止 OPC 循环 (执行 {s.cycle_count} 周期)",
              {"cycles": s.cycle_count})
    # 等线程退出(最多 2 秒)
    if s.thread:
        s.thread.join(timeout=2.0)
    return True, f"已停止,共执行 {s.cycle_count} 周期"
