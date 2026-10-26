# -*- coding: utf-8 -*-
"""工程脚本诊断 — 结合当前工程点表做结构性检查 (不连 OPC)

查: LHS/RHS 是否在点表里、写入目标类型是否安全 (AQ/DQ 是 DCS 输出侧)、
模型工厂是否与 project.yaml 的 model_factory 一致、点表使用率.
"""
import csv
import re
from pathlib import Path
from typing import Optional

from src import project as proj
from src.textio import read_table_text
from src.models.dsl_registry import MODEL_FACTORIES

from .evaluator import collect_funcs, collect_nodes
from .parser import parse_script


def _point_dpu_from_csv_name(stem: str) -> str:
    """点表文件名 → DPU 名: DPU3012_S / DPU3012 / 3012_S."""
    base = stem.replace("_S", "").replace("-S", "").replace("_FULL", "")
    if base.upper().startswith("DPU") and base[3:].isdigit():
        return base.upper()
    if base.isdigit():
        return f"DPU{base}"
    return base.upper()


def _load_project_hw_point_map(project_paths=None) -> dict:
    """读取当前工程点表, 返回 {(dpu, point): {code, desc}}。"""
    pp = project_paths or proj.paths()
    csv_files = sorted(pp.io_dir.glob(pp.io_glob))
    if not csv_files:
        import glob as _glob
        for pat in pp.io_fallback_globs:
            csv_files = sorted(Path(f) for f in _glob.glob(pat))
            if csv_files:
                break

    points = {}
    for fn in csv_files:
        dpu = _point_dpu_from_csv_name(fn.stem)
        try:
            lines = read_table_text(fn).splitlines()
        except Exception:
            continue
        for row in csv.reader(lines[2:]):
            if len(row) < 2:
                continue
            name = row[1].strip()
            if name:
                short = name.split(".")[1] if name.startswith("HW.") and "." in name else ""
                m = re.match(r"^([A-Z]+)\d+$", short)
                points[(dpu, name)] = {
                    "code": m.group(1) if m else "?",
                    "desc": row[2].strip() if len(row) > 2 else "",
                }
    return points


def _node_hw_key(node: str):
    """完整节点 → (dpu, HW.xxx.PV, code)。非 HW PV 返回 None。"""
    if not isinstance(node, str) or not node.startswith("ns=0;s="):
        return None
    body = node[len("ns=0;s="):]
    parts = body.split(".")
    if len(parts) != 4 or parts[1] != "HW" or parts[3] != "PV":
        return None
    m = re.match(r"^([A-Z]+)\d+$", parts[2])
    code = m.group(1) if m else "?"
    return (parts[0].upper(), f"HW.{parts[2]}.PV", code)


def validate_project_script(text: Optional[str] = None, project_paths=None) -> dict:
    """工程脚本诊断: 点表引用、LHS 类型、模型工厂与当前工程配置一致性。

    这是运行前的结构性检查, 不连接 OPC。通讯实测仍以预演/运行统计为准。
    """
    pp = project_paths or proj.paths()
    if text is None:
        text = pp.script.read_text(encoding="utf-8")

    try:
        pairs = parse_script(text)
    except Exception as e:
        return {
            "ok": False,
            "errors": [{"type": "parse", "message": str(e)}],
            "warnings": [],
            "summary": {"pairs": 0, "opc_lhs": 0, "vars": 0},
        }

    errors = []
    warnings = []
    point_map = _load_project_hw_point_map(pp)
    point_index = set(point_map.keys())
    lhs_codes = {}
    lhs_points = set()
    rhs_points = set()
    rhs_nodes = set()
    funcs = set()
    for lhs, rhs in pairs:
        if isinstance(lhs, str) and lhs.startswith("ns=0;s="):
            key = _node_hw_key(lhs)
            if key:
                dpu, point, code = key
                lhs_codes[code] = lhs_codes.get(code, 0) + 1
                lhs_points.add((dpu, point))
                if (dpu, point) not in point_index:
                    errors.append({
                        "type": "missing_lhs_point",
                        "node": lhs,
                        "message": f"LHS 不在当前工程点表中: {dpu}.{point}",
                    })
                if code in ("AQ", "DQ"):
                    errors.append({
                        "type": "unsafe_lhs_type",
                        "node": lhs,
                        "message": f"{code} 是 DCS 输出指令侧, 不建议作为脚本写入目标",
                    })
            else:
                warnings.append({
                    "type": "non_hw_lhs",
                    "node": lhs,
                    "message": "LHS 不是 HW.*.PV 点, 需要确认 DCS 端允许外部写入",
                })
        collect_nodes(rhs, rhs_nodes)
        collect_funcs(rhs, funcs)

    for node in sorted(rhs_nodes):
        key = _node_hw_key(node)
        if not key:
            continue
        dpu, point, _code = key
        rhs_points.add((dpu, point))
        if (dpu, point) not in point_index:
            errors.append({
                "type": "missing_rhs_point",
                "node": node,
                "message": f"RHS 不在当前工程点表中: {dpu}.{point}",
            })

    try:
        import yaml as _yaml
        meta = _yaml.safe_load(pp.project_yaml.read_text(encoding="utf-8")) or {}
    except Exception:
        meta = {}
    expected_factory = meta.get("model_factory")
    used_factories = sorted(f for f in funcs if f in MODEL_FACTORIES)
    if expected_factory and used_factories and expected_factory not in used_factories:
        errors.append({
            "type": "model_factory_mismatch",
            "message": f"工程要求 {expected_factory}, 脚本使用 {used_factories}",
        })

    var_count = sum(1 for lhs, _rhs in pairs if isinstance(lhs, str) and lhs.startswith("$"))
    opc_lhs = len(pairs) - var_count

    point_usage = {}
    for key, info in point_map.items():
        code = info["code"]
        slot = point_usage.setdefault(code, {
            "total": 0,
            "lhs": 0,
            "rhs": 0,
            "used": 0,
            "unused": 0,
            "unused_examples": [],
        })
        slot["total"] += 1
        used_lhs = key in lhs_points
        used_rhs = key in rhs_points
        if used_lhs:
            slot["lhs"] += 1
        if used_rhs:
            slot["rhs"] += 1
        if used_lhs or used_rhs:
            slot["used"] += 1
        else:
            slot["unused"] += 1
            if len(slot["unused_examples"]) < 20:
                dpu, point = key
                slot["unused_examples"].append({
                    "point": f"{dpu}.{point}",
                    "desc": info["desc"],
                })

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "summary": {
            "pairs": len(pairs),
            "opc_lhs": opc_lhs,
            "vars": var_count,
            "lhs_codes": lhs_codes,
            "rhs_nodes": len(rhs_nodes),
            "model_factory": expected_factory,
            "used_factories": used_factories,
            "point_count": len(point_index),
            "point_usage": point_usage,
        },
    }
