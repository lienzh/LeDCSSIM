# -*- coding: utf-8 -*-
"""状态镜像 — RS/LAG/$var 显式保存/恢复 (NTVDPU 或本程序重启后手动还原), 历史副本管理"""
import logging
import time
from pathlib import Path
from typing import Optional

from src import project as proj
from src.dsl.evaluator import ModelHandle, make_hashable

from .events import log_event
from .state import get_state

logger = logging.getLogger(__name__)


def snapshot_path() -> Path:
    return proj.paths().snapshot


def snapshot_backup_dir() -> Path:
    return proj.paths().snapshot_backups

_SNAPSHOT_KEEP = 30                                  # 最多保留几份历史副本


def migrate_legacy_bak() -> None:
    """老机制留下的 state_snapshot.json.bak → 搬进新历史目录(模块加载时跑一次).
    防丢失用户已有的"上一份"备份.
    """
    if not proj.list_projects():
        return    # 还没建任何工程 (新 clone) — 跳过迁移, 别让 import 崩
    from datetime import datetime
    import shutil
    legacy = snapshot_path().with_suffix(snapshot_path().suffix + ".bak")
    if not legacy.exists():
        return
    try:
        snapshot_backup_dir().mkdir(parents=True, exist_ok=True)
        ts = datetime.fromtimestamp(legacy.stat().st_mtime).strftime("%Y%m%d_%H%M%S")
        migrated = snapshot_backup_dir() / f"snapshot_{ts}_legacy.json"
        if not migrated.exists():
            shutil.copy2(legacy, migrated)
        legacy.unlink()
        logger.info(f"老 .bak 迁入历史目录: {migrated.name}")
    except Exception as e:
        logger.warning(f"老 .bak 迁移失败 (跳过): {e}")


def list_snapshot_backups() -> list:
    """返回所有历史镜像副本, 新→旧 排序. 每项 {name, path, ts, size}"""
    if not snapshot_backup_dir().exists():
        return []
    out = []
    for p in snapshot_backup_dir().glob("snapshot_*.json"):
        try:
            st = p.stat()
            out.append({
                "name": p.name,
                "path": str(p),
                "ts": st.st_mtime,
                "size": st.st_size,
            })
        except OSError:
            continue
    out.sort(key=lambda x: -x["ts"])
    return out


def save_state_snapshot(force: bool = False) -> dict:
    """显式保存当前 RS/LAG/中间变量到镜像文件 (用户主动调用)
    JSON 结构清晰: 每个 RS/LAG 条目带 fname/args/value 字段, 便于查看核对
    force=False 时若内存全空会拒绝, 避免误覆盖已有镜像

    备份链:
      - 主文件 data/state_snapshot.json (📤 下载默认从这里读, 永远指最新)
      - 历史 data/snapshot_backups/snapshot_YYYYMMDD_HHMMSS.json (每次保存留一份)
      - 历史只保留最近 _SNAPSHOT_KEEP 个 (满了清最老)
    """
    import json as _json
    from datetime import datetime
    s = get_state()
    if not force and not s.rs_state and not s.lag_state and not s.intermediates:
        return {"ok": False, "error": "内存里 RS/LAG/中间变量 全为空, 拒绝保存(防覆盖). "
                                       "请先运行脚本让状态算出来, 或加 force 强制保存"}
    try:
        snapshot_path().parent.mkdir(parents=True, exist_ok=True)
        snapshot_backup_dir().mkdir(parents=True, exist_ok=True)
        # 老 .bak 防御性再迁一次 (module 加载时已跑过, 这里防中途外部进程造 .bak)
        migrate_legacy_bak()
        # 写新文件前, 若旧主文件存在 → 拷一份到时间戳历史 (留底链不再单 .bak)
        if snapshot_path().exists():
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            bak = snapshot_backup_dir() / f"snapshot_{ts}.json"
            try:
                import shutil
                shutil.copy2(snapshot_path(), bak)
            except Exception as e:
                logger.warning(f"备份旧镜像到历史失败 (继续覆盖写): {e}")
            # 清理: 只留最近 N 个
            try:
                backups = sorted(snapshot_backup_dir().glob("snapshot_*.json"))
                for old in backups[:-_SNAPSHOT_KEEP]:
                    try: old.unlink()
                    except OSError: pass
            except Exception: pass
        data = {
            "saved_at": time.time(),
            "rs_state": [
                {"fname": k[0], "args": list(k[1]), "value": v}
                for k, v in s.rs_state.items()
            ],
            "lag_state": [
                {"fname": k[0], "args": list(k[1]), "value": v}
                for k, v in s.lag_state.items()
            ],
            # 模型实例 ModelHandle 不进镜像 — 重启时按 yaml seed 重建即可,
            # 序列化 model + delay queue 复杂且收益小
            "intermediates": {k: v for k, v in s.intermediates.items()
                              if not isinstance(v, ModelHandle)},
        }
        snapshot_path().write_text(
            _json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        n = {"rs": len(s.rs_state), "lag": len(s.lag_state), "var": len(s.intermediates)}
        logger.info(f"状态镜像已保存: {n}")
        log_event("snapshot", f"📸 镜像保存 (RS {n['rs']} / LAG {n['lag']} / $var {n['var']})", n)
        return {"ok": True, "saved": n}
    except Exception as e:
        logger.warning(f"保存镜像失败: {e}")
        log_event("error", f"✗ 镜像保存失败: {e}")
        return {"ok": False, "error": str(e)}


def restore_state_snapshot(path: Optional[str] = None) -> dict:
    """从镜像文件恢复 RS/LAG/中间变量.
    path=None → 主文件 data/state_snapshot.json
    path="snapshot_20260610_153045.json" → data/snapshot_backups/ 下指定历史副本
    """
    import json as _json
    from datetime import datetime
    s = get_state()
    if path:
        # 安全: 只允许文件名 (不接受绝对路径或 ..) — 防御 path traversal
        if ("/" in path) or ("\\" in path) or (".." in path) or not path.endswith(".json"):
            return {"ok": False, "error": f"非法历史镜像名: {path!r}"}
        src = snapshot_backup_dir() / path
        if not src.exists():
            return {"ok": False, "error": f"历史镜像不存在: {path}"}
    else:
        src = snapshot_path()
        if not src.exists():
            return {"ok": False, "error": "没有镜像文件,先保存"}
    try:
        data = _json.loads(src.read_text(encoding="utf-8"))
        # 镜像现在只有一种格式: list of {fname, args, value}
        # make_hashable 递归把 list → tuple, 否则嵌套表达式参数 (如
        # LAG((MUL,[...]),120) 这种 args) 直接 tuple() 还是带 list, dict key 报
        # unhashable
        def _build(raw):
            out = {}
            for it in raw or []:
                out[(it["fname"], make_hashable(it["args"]))] = it["value"]
            return out
        s.rs_state = _build(data.get("rs_state", []))
        s.lag_state = _build(data.get("lag_state", []))
        s.intermediates = data.get("intermediates", {})
        # 清 last_written: 让下周期所有 LHS 强制重写, 把 RS 等状态对应的 OPC 写值真正发出去
        s.last_written = {}
        ts = data.get("saved_at", 0)
        when = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        n = {"rs": len(s.rs_state), "lag": len(s.lag_state), "var": len(s.intermediates)}
        logger.info(f"已从镜像恢复: {n} (镜像保存于 {when})")
        log_event("snapshot", f"📤 下载镜像 (RS {n['rs']} / LAG {n['lag']} / $var {n['var']}, 保存于 {when})", n)
        return {"ok": True, "restored": n, "saved_at": when}
    except Exception as e:
        logger.warning(f"恢复失败: {e}")
        log_event("error", f"✗ 镜像恢复失败: {e}")
        return {"ok": False, "error": str(e)}


def _index_state_users(pairs):
    """反向索引: state_key (RS/LAG) → [使用这个 state 的 LHS 短码列表]
    用于镜像里显示 "这个触发器用在哪几个赋值"
    """
    out = {}
    def _walk(expr, lhs_short, depth=0):
        if depth > 5: return
        if not isinstance(expr, tuple): return
        fname, args = expr
        if fname in ("RS", "RS_NOT", "LAG"):
            real_fn = "RS" if fname in ("RS", "RS_NOT") else fname
            key = (real_fn, make_hashable(args))
            out.setdefault(key, []).append(f"{lhs_short} = {fname}(...)")
        for a in args:
            _walk(a, lhs_short, depth + 1)
    for lhs, rhs in pairs:
        short = lhs if isinstance(lhs, str) and lhs.startswith("$") \
                else (lhs.replace("ns=0;s=", "").replace(".HW.", ".").replace(".PV", "")
                      if isinstance(lhs, str) else str(lhs))
        _walk(rhs, short)
    return out


def get_snapshot_info(with_detail: bool = False) -> dict:
    """看当前镜像信息. with_detail=True 返回完整模块值用于检查"""
    import json as _json
    from datetime import datetime
    if not snapshot_path().exists():
        return {"exists": False}
    try:
        data = _json.loads(snapshot_path().read_text(encoding="utf-8"))
        ts = data.get("saved_at", 0)
        rs_raw = data.get("rs_state") or []
        lag_raw = data.get("lag_state") or []
        intermediates = data.get("intermediates") or {}

        out = {
            "exists": True,
            "saved_at": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"),
            "age_s": int(time.time() - ts),
            "rs_count": len(rs_raw),
            "lag_count": len(lag_raw),
            "var_count": len(intermediates),
            "size_bytes": snapshot_path().stat().st_size,
            "path": str(snapshot_path()),
        }

        if with_detail:
            # 把 OPC 节点路径缩短显示, 便于人眼对照
            def _short(nid):
                if isinstance(nid, str):
                    return nid.replace("ns=0;s=", "").replace(".HW.", ".").replace(".PV", "")
                return str(nid)
            # 反向索引 state → [使用它的 LHS 列表]
            users_index = _index_state_users(get_state().pairs)
            def _users_for(fname, args_full):
                # users_index key 用 make_hashable, 这里也得用, 嵌套表达式 args 才匹配得上
                k = (fname, make_hashable(args_full))
                return users_index.get(k, [])
            def _norm_items(raw):
                return [{
                    "fname": it.get("fname", "?"),
                    "args": [_short(a) for a in it.get("args", [])],
                    "value": it.get("value"),
                    "users": _users_for(it.get("fname", "?"), it.get("args", [])),
                } for it in raw]
            out["rs_detail"] = _norm_items(rs_raw)
            out["lag_detail"] = _norm_items(lag_raw)
            out["var_detail"] = intermediates
        return out
    except Exception as e:
        return {"exists": True, "error": str(e)}


# 不自动恢复 — 用户在界面点【🔄 恢复镜像】才恢复 (避免误用陈旧状态)
# 模块加载时把老机制的 .bak 单备份迁进新历史目录 (一次性)
migrate_legacy_bak()
