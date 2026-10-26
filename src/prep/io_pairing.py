# -*- coding: utf-8 -*-
"""
IO 配对生成器核心（P1：模拟调节门）

从科远 NT6000 点表 CSV（GBK 编码）筛选现场硬件 IO，
按 KKS 设备码将 AQ 指令与 AI 反馈配对。

KKS 约定（已验证）：设备码 = 单元2位+系统3字母+序2位+设备类2字母，
其后信号位 1010=模拟指令，1019=位置反馈。
"""
import csv
import glob
import re
from pathlib import Path
from typing import Dict, List, Optional

from src.textio import read_table_text

# 点名: HW.<2字母><数字>.PV
PT = re.compile(r"^HW\.([A-Z]{2})(\d+)\.PV")
# 现场设备 KKS 默认规则 (YQ3 风格): 30HAG21AA + 信号位. 工程可在 drivers/kks.yaml 覆盖
DEFAULT_DEVICE_REGEX = r"^(\d{2}[A-Z]{3}\d{2}[A-Z]{2})(\d+)$"
DEV = re.compile(DEFAULT_DEVICE_REGEX)
# 软点/通讯/备用/设定 关键词（描述层面剔除）
SOFT_KW = ["备用", "模件第", "TEST", "TO CCS", "来自DPU", "至PECCS",
           "需确认", "描述文本", "心跳", "SOC", "设定"]


def load_points(fn: str) -> List[dict]:
    """加载点表 CSV (UTF-8/GBK 自动识别), 返回 HW.*.PV 点列表"""
    lines = read_table_text(fn).splitlines()
    rows = [l for l in lines if l and not l.startswith("#")]
    reader = csv.reader(rows)
    next(reader)  # 跳过 ~ 表头
    pts = []
    for r in reader:
        if len(r) < 5:
            continue
        m = PT.match(r[1].strip())
        if not m:
            continue
        pts.append({"name": r[1].strip(), "code": m.group(1),
                    "desc": r[2].strip(), "kks": r[3].strip()})
    return pts


def is_soft(p: dict) -> bool:
    """是否软点/通讯/备用（按描述关键词）"""
    return any(k in p["desc"] for k in SOFT_KW)


def _kks_rules(kks: Optional[dict]):
    """kks 配置 -> (设备根正则, {指令信号码: 反馈信号码}). 缺省 = 原 YQ3 规则, 无信号对."""
    kks = kks or {}
    rx = kks.get("device_regex")
    # yaml 里不加引号的数字码 (1010: 1019) 会读成 int, 统一转成字符串再比
    pairs = {str(k): str(v) for k, v in (kks.get("signal_pairs") or {}).items()}
    return (re.compile(rx) if rx else DEV), pairs


def _group_by_device_root(pts: List[dict], dev_re=DEV) -> Dict[str, list]:
    """按 KKS 设备根分组,剔除软点. 组内元素 (点, 信号码)"""
    by_root: Dict[str, list] = {}
    for p in pts:
        m = dev_re.match(p["kks"])
        if not m or is_soft(p):
            continue
        sig = m.group(2) if m.lastindex and m.lastindex >= 2 else ""
        by_root.setdefault(m.group(1), []).append((p, sig))
    return by_root


def _pick_fb(cmd_sig: str, fbs: list, signal_pairs: dict) -> dict:
    """选反馈点: 配了信号对 (如 XB11->XB12) 且找得到就用它, 否则取组内第一个 (原行为)"""
    want = signal_pairs.get(cmd_sig)
    if want:
        for p, sig in fbs:
            if sig == want:
                return p
    return fbs[0][0]


def pair_analog(pts: List[dict], dpu: str, kks: Optional[dict] = None) -> List[dict]:
    """同一 KKS 设备码下 AQ 指令 ↔ AI 反馈配对"""
    dev_re, signal_pairs = _kks_rules(kks)
    pairs = []
    for root, grp in _group_by_device_root(pts, dev_re).items():
        aq = [(p, s) for p, s in grp if p["code"] == "AQ"]
        ai = [(p, s) for p, s in grp if p["code"] == "AI"]
        if aq and ai:
            for c, c_sig in aq:
                pairs.append({
                    "dpu": dpu, "device": root,
                    "cmd": c["name"], "fb": _pick_fb(c_sig, ai, signal_pairs)["name"],
                    "template": "analog",
                    "transform": {"type": "inertia", "T": 2.0},
                    "online_writable": True,
                    "desc": c["desc"],
                })
    return pairs


def pair_digital(pts: List[dict], dpu: str, kks: Optional[dict] = None) -> List[dict]:
    """
    同一 KKS 设备码下 DQ 指令 ↔ DI 反馈配对 (供脚本生成器 prep.gen 使用)

    DI 通道可直接写 PV (CLAUDE.md 第 8.3 节, 2026-06-02 实测推翻早期"DI 不可写"结论);
    个别点的 Boolean/Float 写类型问题由 OPCClient 双向 fallback 兜底.
    """
    dev_re, signal_pairs = _kks_rules(kks)
    pairs = []
    for root, grp in _group_by_device_root(pts, dev_re).items():
        dq = [(p, s) for p, s in grp if p["code"] == "DQ"]
        di = [(p, s) for p, s in grp if p["code"] == "DI"]
        if dq and di:
            for c, c_sig in dq:
                pairs.append({
                    "dpu": dpu, "device": root,
                    "cmd": c["name"], "fb": _pick_fb(c_sig, di, signal_pairs)["name"],
                    "template": "digital",
                    "transform": {"type": "direct"},
                    "online_writable": True,  # DI 直接写 PV
                    "desc": c["desc"],
                })
    return pairs


def generate(src_dir: str) -> dict:
    """扫描目录下 DPU*.csv (主点表), 聚合 analog + digital 配对

    只扫 DPU* 前缀, 避开 _FULL.csv / *_HRLR.csv 等中间产物
    """
    analog = []
    digital = []
    for fn in sorted(glob.glob(str(Path(src_dir) / "DPU*.csv"))):
        dpu = Path(fn).stem
        pts = load_points(fn)
        analog.extend(pair_analog(pts, dpu))
        digital.extend(pair_digital(pts, dpu))
    return {"analog": analog, "digital": digital}
