# -*- coding: utf-8 -*-
"""短码 <-> OPC 节点地址 (科远 NT6000 / NTVDPU 地址约定)

    DPU3013.AI010502             -> ns=0;s=DPU3013.HW.AI010502.PV      (HW 通道, 单段)
    DPU3013.SH0500.PRO21120.IN   -> ns=0;s=DPU3013.SH0500.PRO21120.IN  (SH 组态段, 多段)
    $tmp                         -> $tmp (中间变量, 不读写 OPC)
"""
import re

# 短码正则:  DPU + 4位数字 + . + 字母数字组合
SHORTCODE_RE = re.compile(r"^DPU\d{4}\.[A-Z][\w.]*$")   # 支持多段: DPU3013.SH0500.PRO21120.IN
VAR_RE = re.compile(r"^\$[A-Za-z_][\w]*$")              # 中间变量: $tmp / $A_total_flow
# 完整节点 ID
FULL_NODE_RE = re.compile(r"^ns=\d+;s=.+$")


def short_to_full(s: str) -> str:
    """短码 → 完整 OPC 节点 / 中间变量
       DPU3013.AI010502             → ns=0;s=DPU3013.HW.AI010502.PV       (HW 单段)
       DPU3013.SH0500.PRO21120.IN   → ns=0;s=DPU3013.SH0500.PRO21120.IN   (SH 多段)
       $tmp / $A_flow               → $tmp / $A_flow                      (中间变量, 不写 OPC)
    """
    if FULL_NODE_RE.match(s):
        return s
    # 中间变量
    if s.startswith("$"):
        if not VAR_RE.match(s):
            raise ValueError(f"无效的中间变量名 {s!r} "
                             f"(应为 $ + 字母/下划线开头, 如 $tmp1)")
        return s
    if not SHORTCODE_RE.match(s):
        raise ValueError(f"无效的 OPC 引用: {s!r} "
                         f"(期望 DPU3013.AI010502 / DPU3013.SH0500.PRO21120.IN / $中间变量)")
    dpu, rest = s.split(".", 1)
    if "." in rest:
        return f"ns=0;s={s}"
    return f"ns=0;s={dpu}.HW.{rest}.PV"


def display_node(node: str) -> str:
    """完整节点 -> 面板/日志显示用短串 (去 ns=0;s= / .HW. / .PV; SH 段保留多段)"""
    return node.replace("ns=0;s=", "").replace(".HW.", ".").replace(".PV", "")
