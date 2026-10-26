# -*- coding: utf-8 -*-
"""事件时间线 (用户视角: 启停/重连/镜像/清状态…) + 会话日志环形缓冲 (诊断面板用)"""
import logging
import time
from collections import deque
from typing import Optional


# ---------- 显式事件日志 (用户视角时间线: 启停/重连/镜像/清状态等) ----------
_EVENT_BUF = deque(maxlen=200)


def log_event(category: str, msg: str, detail: Optional[dict] = None) -> None:
    """记一条显式事件 (用户视角时间线, 不同于 _LOG_BUFFER 抓 logging 噪声).

    category: run / stop / opc / opc-err / snapshot / state / save / endpoint / error
    msg:      一句话, 带 emoji 前缀给 UI 用色
    detail:   可选字典, 给 expand 时看
    """
    _EVENT_BUF.append({
        "ts": time.time(),
        "category": category,
        "msg": msg,
        "detail": detail or {},
    })


def get_events() -> list:
    """返回最近事件 (新→旧, 跟 deque 顺序相反, UI 显示从近到远)"""
    return list(reversed(_EVENT_BUF))


# ---------- 会话日志环形缓冲 (debug 用, 不影响 stderr 输出) ----------
_LOG_BUFFER = deque(maxlen=300)


class _BufferHandler(logging.Handler):
    def emit(self, record):
        try:
            _LOG_BUFFER.append({
                "ts": record.created,
                "level": record.levelname,
                "logger": record.name,
                "msg": self.format(record),
            })
        except Exception:
            self.handleError(record)

_buf_handler = _BufferHandler(level=logging.INFO)
_buf_handler.setFormatter(logging.Formatter("%(message)s"))
# 挂到根 logger, 抓所有模块 (asyncua / src.* / 我们自己)
_root = logging.getLogger()
if _buf_handler not in _root.handlers:
    _root.addHandler(_buf_handler)
# 同时降低 asyncua noise 到 WARNING (避免一周期 100 条 INFO)
logging.getLogger("asyncua").setLevel(logging.WARNING)


def recent_logs(n: int = 100) -> list:
    """最近 n 条日志 (诊断包用)"""
    return list(_LOG_BUFFER)[-n:]
