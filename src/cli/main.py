# -*- coding: utf-8 -*-
"""CLI — 不开 viewer, 直接跑当前工程的 DSL 脚本

    py -3.12 -m src.cli run --duration 60             # 离线: 不连 OPC, 输入取常数 (默认 0, 或 --inputs)
    py -3.12 -m src.cli run --online --duration 60    # 在线: 连 NTVDPU 闭环, 与 viewer【▶ 运行】同一引擎
    py -3.12 -m src.cli verify                        # 联机验证: 批量读脚本引用的全部 OPC 节点
    py -3.12 -m src.cli expand -n                     # 打印设备模板展开后的脚本

工程:    当前激活工程 (config/active_project.yaml, 与 viewer 顶栏一致); --script 可换脚本文件.
OPC URL: --opc-url > 工程 opc_endpoints.yaml (与 viewer 顶栏 [本地]/[VM] 共享).
注意:    在线运行会写 DCS, 不要和 viewer 的【▶ 运行】同时开 — 两边会抢写同一批点.
"""
import argparse
import asyncio
import logging
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Optional

import yaml

SAMPLE_N = 6   # 每个 DPU 最多列出几个读失败节点


def _setup_output() -> None:
    # Windows PowerShell 默认 GBK 解码 stdout, 中文日志乱码; 强制 UTF-8
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    # force: src.runtime 导入时给根 logger 挂了诊断缓冲 handler, 不 force 的话这里不生效
    logging.basicConfig(level=logging.INFO, force=True,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")


def _load_pairs(script: Optional[str], log: logging.Logger):
    """读脚本 → 工程级诊断 (只报告, 与 viewer 一致不拦截) → 解析. 解析失败返回 None."""
    from src import project as proj
    from src.dsl import parse_script, validate_project_script

    pp = proj.paths()
    path = Path(script) if script else pp.script
    if not path.exists():
        log.error(f"脚本不存在: {path}")
        return None
    text = path.read_text(encoding="utf-8")
    diag = validate_project_script(text, pp)
    for e in diag["errors"]:
        log.error(f"诊断: {e.get('message')}")
    for w in diag["warnings"][:20]:
        log.warning(f"诊断: {w.get('node', '')} {w.get('message')}")
    if any(e.get("type") == "parse" for e in diag["errors"]):
        return None
    pairs = parse_script(text)
    log.info(f"工程 {pp.name}: {path} → {len(pairs)} 对赋值")
    return pairs


def _row(values: dict) -> dict:
    """last_values → CSV 一行: 节点用短码, 模型实例展开成 $实例.管脚, 布尔转 0/1"""
    from src.dsl import ModelHandle, display_node

    row = {}
    for k, v in values.items():
        name = k if k.startswith("$") else display_node(k)
        if isinstance(v, ModelHandle):
            for pin, pv in v.outputs.items():
                row[f"{name}.{pin}"] = float(pv)
        elif isinstance(v, bool):
            row[name] = 1.0 if v else 0.0
        elif isinstance(v, (int, float)):
            row[name] = float(v)
    return row


def _report(s, log: logging.Logger) -> None:
    """运行结束后的汇总 (循环线程已停, 可安全遍历状态)"""
    opc_lhs = sum(1 for k in s.last_values if not k.startswith("$"))
    log.info(f"共 {s.cycle_count} 周期, {len(s.pairs)} 对; 有值 LHS {len(s.last_values)}"
             f" (OPC {opc_lhs}); 被跳过 {len(s.skip_count)} 对")
    for lhs, n in sorted(s.skip_count.items(), key=lambda x: -x[1])[:10]:
        log.warning(f"  跳过 {lhs} ×{n}  原因: {s.skip_cause.get(lhs, '?')}")
    if s.last_error:
        log.error(f"最近异常: {s.last_error}")


def _load_inputs(path: str) -> dict:
    """离线输入: yaml {短码或完整节点: 值}"""
    from src.dsl import short_to_full

    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(doc, dict):
        raise ValueError(f"{path} 顶层必须是 mapping")
    return {short_to_full(str(k)): v for k, v in doc.items()}


def _run_offline(pairs, n: int, args, rec, log: logging.Logger) -> int:
    from src.runtime.offline import run_offline

    inputs = _load_inputs(args.inputs) if args.inputs else {}
    log.info(f"离线运行 {n} 周期 (dt={args.dt}s), 给定输入 {len(inputs)} 个, 其余 RHS 节点取 0")

    def on_cycle(k, s, _writes):
        if rec is not None:
            rec.record(round((k + 1) * args.dt, 6), _row(s.last_values))

    s = run_offline(pairs, n, dt=args.dt, inputs=inputs, on_cycle=on_cycle)
    _report(s, log)
    return 0 if not s.last_error else 1


def _run_online(pairs, n: int, args, rec, log: logging.Logger) -> int:
    from src import runtime as rt

    url = args.opc_url or rt.get_endpoint_config()["url"]

    def on_cycle(s):
        # 在循环线程里、周期完整结束后记录 — 不会读到半个周期的数据
        if rec is not None and s.started_at:
            rec.record(round(time.time() - s.started_at, 3), _row(dict(s.last_values)))

    ok, msg = rt.start(pairs, dt=args.dt, opc_url=url, on_cycle=on_cycle)
    log.info(f"{msg} → {url}")
    if not ok:
        return 1
    t_end = time.time() + args.duration
    next_report = time.time() + 5
    try:
        while time.time() < t_end:
            s = rt.get_state()
            if not s.running:
                log.error(f"OPC 循环已退出: {s.last_error}")
                break
            if time.time() >= next_report:
                # 只读原子量 (len/标量), 不在主线程遍历循环线程正在改的字典
                log.info(f"  周期 {s.cycle_count}, 写失败节点 {len(s.node_write_fail)}, "
                         f"跳过 {len(s.skip_count)} 对"
                         + (f", 异常: {s.last_error}" if s.last_error else ""))
                next_report += 5
            time.sleep(args.dt)
    except KeyboardInterrupt:
        log.warning("Ctrl+C, 停止")
    finally:
        rt.stop()
    _report(rt.get_state(), log)
    return 0 if not rt.get_state().last_error else 1


def _cmd_run(args: argparse.Namespace) -> int:
    from src.runtime.recorder import DataRecorder

    _setup_output()
    log = logging.getLogger("cli.run")
    pairs = _load_pairs(args.script, log)
    if not pairs:
        log.error("脚本解析失败或为空")
        return 2
    n = max(1, int(round(args.duration / args.dt)))
    rec = DataRecorder() if args.csv else None
    code = (_run_online if args.online else _run_offline)(pairs, n, args, rec, log)
    if rec is not None and rec.count:
        Path(args.csv).parent.mkdir(parents=True, exist_ok=True)
        rec.to_csv(args.csv)
        log.info(f"已写 {rec.count} 行 → {args.csv}")
    return code


def _cmd_verify(args: argparse.Namespace) -> int:
    from src.dsl import collect_nodes, display_node
    from src.opc_client.client import OPCClient
    from src.runtime import get_endpoint_config

    _setup_output()
    log = logging.getLogger("cli.verify")
    logging.getLogger("src.opc_client").setLevel(logging.ERROR)   # 逐点读失败日志太吵
    pairs = _load_pairs(args.script, log)
    if not pairs:
        return 2
    nodes = set()
    for lhs, rhs in pairs:
        if not lhs.startswith("$"):
            nodes.add(lhs)
        collect_nodes(rhs, nodes)
    nodes = sorted(nodes)
    url = args.opc_url or get_endpoint_config()["url"]
    log.info(f"读 {len(nodes)} 个 OPC 节点 (LHS + RHS) ← {url}")

    async def _read():
        client = OPCClient(url)
        await client.connect(retry_count=3, retry_interval=2.0)
        try:
            return await client.read_values(nodes)
        finally:
            await client.disconnect()

    try:
        vals = asyncio.run(_read())
    except Exception as e:
        log.error(f"OPC 连接/读取失败: {e}")
        return 4
    by_dpu = defaultdict(lambda: {"ok": 0, "fail": 0, "samples": []})
    for node, v in zip(nodes, vals):
        short = display_node(node)
        slot = by_dpu[short.split(".", 1)[0]]
        if v is None:
            slot["fail"] += 1
            if len(slot["samples"]) < SAMPLE_N:
                slot["samples"].append(short)
        else:
            slot["ok"] += 1
    total_fail = 0
    for dpu in sorted(by_dpu):
        slot = by_dpu[dpu]
        total_fail += slot["fail"]
        mark = "✓" if slot["fail"] == 0 else "✗"
        print(f"{mark} {dpu}: 成功 {slot['ok']}, 失败 {slot['fail']}"
              + (f"  例: {', '.join(slot['samples'])}" if slot["samples"] else ""))
    print(f"合计 {len(nodes)} 个节点, 失败 {total_fail} 个")
    return 0 if total_fail == 0 else 1


def _cmd_expand(args: argparse.Namespace) -> int:
    """打印设备模板展开后的脚本 (核对 DEFINE/USE/INCLUDE 结果)"""
    from src import project as proj
    from src.dsl import ParseError, expand_templates

    _setup_output()
    path = Path(args.script) if args.script else proj.paths().script
    try:
        text, origins = expand_templates(path.read_text(encoding="utf-8"))
    except ParseError as e:
        print(f"展开失败: {e}", file=sys.stderr)
        return 2
    for line, origin in zip(text.splitlines(), origins):
        print(f"{origin.line:5d}| {line}" if args.line_numbers else line)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="src.cli", description="LeDCSSIM CLI — 跑当前工程的 DSL 脚本")
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="运行脚本 (默认离线; --online 连 NTVDPU)")
    run.add_argument("--duration", type=float, default=30.0, help="运行时长, 秒 (默认 30)")
    run.add_argument("--dt", type=float, default=1.0, help="周期, 秒 (默认 1.0, 与 viewer 一致)")
    run.add_argument("--online", action="store_true", help="在线: 连 NTVDPU OPC UA 闭环")
    run.add_argument("--script", default=None, help="脚本文件 (默认当前工程 script.txt)")
    run.add_argument("--inputs", default=None,
                     help="离线输入 yaml {短码: 值}; 未给的 RHS 节点取 0")
    run.add_argument("--csv", default=None, help="把每周期 LHS 值写到 CSV")
    run.add_argument("--opc-url", dest="opc_url", default=None,
                     help="显式指定 OPC URL (默认读工程 opc_endpoints.yaml)")
    run.set_defaults(func=_cmd_run)

    ver = sub.add_parser("verify", help="联机验证: 批量读脚本引用的全部 OPC 节点")
    ver.add_argument("--script", default=None, help="脚本文件 (默认当前工程 script.txt)")
    ver.add_argument("--opc-url", dest="opc_url", default=None)
    ver.set_defaults(func=_cmd_verify)

    exp = sub.add_parser("expand", help="打印设备模板 (DEFINE/USE/INCLUDE) 展开后的脚本")
    exp.add_argument("--script", default=None, help="脚本文件 (默认当前工程 script.txt)")
    exp.add_argument("-n", "--line-numbers", action="store_true", help="每行前标主脚本行号")
    exp.set_defaults(func=_cmd_expand)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
