# -*- coding: utf-8 -*-
"""运行时服务 — OPC 闭环运行、状态管理、上载/预演、状态镜像、端点探活

viewer 与 CLI 都只通过本包公开的函数操作运行时.

    state     运行态单例 (继承 dsl.EvalState: RS/LAG/模型实例/$var + 计数/统计)
    engine    OPC 主循环 (读 -> 算 -> 写)、启停、在线下装、状态/诊断
    workflow  上载 (锚定 DCS 现状)、预演 (干算一周期)、状态清理
    snapshot  状态镜像保存/恢复/历史
    endpoint  OPC 端点 (本地/VM) 配置 + HELLO/ACK 探活
    events    用户视角事件时间线 + 日志环形缓冲
    offline   离线运行 (不连 OPC, CLI 用)
"""
from .events import log_event, get_events
from .endpoint import (
    DEFAULT_OPC_URL, get_endpoint_config, set_endpoint_mode,
    probe_endpoint, get_probe_status, probe_now, start_probe_thread,
)
from .state import RuntimeState, get_state, reset_state
from .engine import (
    start, stop, swap_pairs, get_status, get_debug, switch_project,
    evaluate_cycle, write_effectively_equal,
)
from .workflow import (
    reinit_tracking_state, clear_ccs_model_state, reinit_lag_from_dcs,
    dryrun_preview, prune_state_to_pairs, reset_persistent_state,
)
from .snapshot import (
    snapshot_path, snapshot_backup_dir, list_snapshot_backups,
    save_state_snapshot, restore_state_snapshot, get_snapshot_info,
)

__all__ = [
    "log_event", "get_events",
    "DEFAULT_OPC_URL", "get_endpoint_config", "set_endpoint_mode",
    "probe_endpoint", "get_probe_status", "probe_now", "start_probe_thread",
    "RuntimeState", "get_state", "reset_state",
    "start", "stop", "swap_pairs", "get_status", "get_debug", "switch_project",
    "evaluate_cycle", "write_effectively_equal",
    "reinit_tracking_state", "clear_ccs_model_state", "reinit_lag_from_dcs",
    "dryrun_preview", "prune_state_to_pairs", "reset_persistent_state",
    "snapshot_path", "snapshot_backup_dir", "list_snapshot_backups",
    "save_state_snapshot", "restore_state_snapshot", "get_snapshot_info",
]
