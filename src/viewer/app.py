# -*- coding: utf-8 -*-
"""viewer — Flask 路由层: /script 页面 + API

只做 HTTP 适配; 业务逻辑在 src.dsl (解析/校验) / src.runtime (运行/状态) / src.prep (生成/点表).
"""
import logging
import mimetypes
import re
import shutil
from pathlib import Path
from typing import Optional

import yaml
from flask import Flask, jsonify, redirect, render_template, request

from src import dsl
from src import project as proj
from src import project_wizard
from src import runtime as rt
from src.prep import gen
from src.prep import io_table_manager as io_mgr
from src.prep.io_pairing import load_points
from src.textio import read_table_text
from src.models.dsl_registry import (
    MODEL_FACTORIES,
    clear_param_cache,
    get_base_params,
    load_project_overrides,
)

logger = logging.getLogger(__name__)

# 静态资源 MIME 显式指定: Windows 注册表常把 .js 映射成 text/plain, 浏览器可能拒绝执行/应用
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")

app = Flask(__name__)


MODEL_PARAM_FIELDS = [
    {"path": "dyn.c0", "label": "制粉/燃烧惯性 c0", "unit": "s",
     "desc": "主要影响煤量扰动进入锅炉吸热、汽压和负荷的速度。"},
    {"path": "dyn.tau", "label": "煤粉纯延迟 tau", "unit": "s",
     "desc": "煤量指令到炉膛煤粉量的纯延迟。"},
    {"path": "dyn.c3", "label": "汽轮机惯性 c3", "unit": "s",
     "desc": "主要影响调门/蒸汽流量到负荷的响应速度。"},
    {"path": "dyn.Vm", "label": "锅炉有效容积 Vm", "unit": "m3",
     "desc": "影响压力、焓动态库存。"},
    {"path": "dyn.mj", "label": "金属质量 mj", "unit": "kg",
     "desc": "影响锅炉金属蓄热惯性。"},
    {"path": "energy.mu", "label": "水煤错配增益 mu", "unit": "",
     "desc": "影响给水/煤量偏差对吸热和焓值的影响。"},
    {"path": "energy.gamma", "label": "水煤错配负荷偏置 gamma", "unit": "MW",
     "desc": "影响水煤错配项随负荷变化的强弱。"},
    {"path": "energy.eta", "label": "节流损失增益 eta", "unit": "",
     "desc": "影响调门开度变化对负荷动态的冲击。"},
    {"path": "steam.Dst.a", "label": "主汽流量系数 Dst.a", "unit": "",
     "desc": "论文 Dst=ut*f(pst,hst) 的基础流量系数。"},
    {"path": "steam.Dst.b", "label": "主汽流量偏置 Dst.b", "unit": "kJ/kg",
     "desc": "论文主汽流量公式分母偏置。"},
    {"path": "steam.dp.a", "label": "主汽压降斜率 dp.a", "unit": "",
     "desc": "pm 到 pst 的压降关系斜率。"},
    {"path": "steam.dp.b", "label": "主汽压降偏置 dp.b", "unit": "MPa",
     "desc": "pm 到 pst 的压降关系偏置。"},
    {"path": "seed.hm0", "label": "分离器焓初值 hm0", "unit": "kJ/kg",
     "desc": "重置初值时的 HM 种子。"},
    {"path": "yq3_static_curves.ut_nominal", "label": "YQ3 名义调门开度", "unit": "",
     "desc": "用于按静态曲线反算 YQ3 参考流量系数。"},
]


def _dpu_from_filename(stem: str) -> str:
    """从文件名 stem 解析 DPU 名: '3001_S' / '3038-S' → 'DPU3001' / 'DPU3038'"""
    base = stem.replace("_S", "").replace("-S", "").replace("_FULL", "")
    if base.isdigit():
        return f"DPU{base}"
    if re.fullmatch(r"DPU\d{4}", base, flags=re.IGNORECASE):
        return base.upper()
    return stem  # 退路: 老 'DPU3013.csv' 命名直接用


def _get_path(doc: dict, dotted: str):
    cur = doc
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set_path(doc: dict, dotted: str, value) -> None:
    cur = doc
    parts = dotted.split(".")
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _del_path(doc: dict, dotted: str) -> None:
    stack = []
    cur = doc
    for part in dotted.split(".")[:-1]:
        if not isinstance(cur, dict) or part not in cur:
            return
        stack.append((cur, part))
        cur = cur[part]
    if isinstance(cur, dict):
        cur.pop(dotted.split(".")[-1], None)
    for parent, key in reversed(stack):
        val = parent.get(key)
        if isinstance(val, dict) and not val:
            parent.pop(key, None)


def _almost_same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-12
    return a == b


def _model_override_path() -> Path:
    return proj.paths().model_overrides


def _write_model_overrides(doc: dict) -> None:
    p = _model_override_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        bak = p.with_suffix(p.suffix + ".bak")
        shutil.copy2(p, bak)
    cleaned = {k: v for k, v in (doc or {}).items()
               if isinstance(v, dict) and v}
    if not cleaned:
        if p.exists():
            p.unlink()
        return
    text = (
        "# 工程级模型参数覆盖。只写与 config/ccs_models/*.yaml 不同的调试值。\n"
        "# 保存后 viewer 会清 CCS 模型实例, 下次预演/运行按这里的值重建。\n"
        + yaml.safe_dump(cleaned, allow_unicode=True, sort_keys=False)
    )
    p.write_text(text, encoding="utf-8")


# ---------- API ----------


@app.route("/api/model/params")
def api_model_params_get():
    """当前工程的模型调试参数: 基准值 + 工程覆盖 + 有效值。"""
    overrides = load_project_overrides()
    models = {}
    for fname in MODEL_FACTORIES:
        base = get_base_params(fname) or {}
        model_ov = overrides.get(fname) if isinstance(overrides.get(fname), dict) else {}
        rows = []
        for meta in MODEL_PARAM_FIELDS:
            path = meta["path"]
            base_val = _get_path(base, path)
            override_val = _get_path(model_ov, path)
            if base_val is None and override_val is None:
                continue
            effective = override_val if override_val is not None else base_val
            rows.append({
                **meta,
                "base": base_val,
                "override": override_val,
                "effective": effective,
                "overridden": override_val is not None,
            })
        models[fname] = {
            "name": _get_path(base, "meta.name") or fname,
            "params_path": MODEL_FACTORIES[fname].params_path,
            "rows": rows,
        }
    return jsonify({
        "ok": True,
        "project": proj.get_active(),
        "path": str(_model_override_path()),
        "exists": _model_override_path().exists(),
        "models": models,
    })


@app.route("/api/model/params", methods=["POST"])
def api_model_params_save():
    """保存模型参数覆盖。运行中禁止切换, 避免半周期改模型。"""
    body = request.get_json(force=True, silent=True) or {}
    if rt.get_debug().get("running"):
        return jsonify({"ok": False, "error": "OPC 循环运行中, 请先停止再修改模型参数"}), 400
    fname = str(body.get("model") or "")
    values = body.get("values") or {}
    if fname not in MODEL_FACTORIES:
        return jsonify({"ok": False, "error": f"未知模型: {fname}"}), 400
    if not isinstance(values, dict):
        return jsonify({"ok": False, "error": "values 必须是 {path: value}"}), 400

    allowed = {f["path"] for f in MODEL_PARAM_FIELDS}
    base = get_base_params(fname) or {}
    overrides = load_project_overrides()
    model_ov = overrides.get(fname)
    if not isinstance(model_ov, dict):
        model_ov = {}

    changed = 0
    for path, raw in values.items():
        if path not in allowed:
            return jsonify({"ok": False, "error": f"不允许修改的参数路径: {path}"}), 400
        base_val = _get_path(base, path)
        if base_val is None:
            return jsonify({"ok": False, "error": f"{fname} 没有参数: {path}"}), 400
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": f"{path} 必须是数字"}), 400
        if _almost_same(val, base_val):
            _del_path(model_ov, path)
        else:
            _set_path(model_ov, path, val)
        changed += 1

    if model_ov:
        overrides[fname] = model_ov
    else:
        overrides.pop(fname, None)
    _write_model_overrides(overrides)
    clear_param_cache()
    cleared = rt.clear_ccs_model_state("模型参数调整")
    rt.log_event("save", f"🧪 保存模型参数覆盖 {fname} ({changed} 项), CCS 实例清 {cleared} 个",
                 {"model": fname, "changed": changed, "ccs_cleared": cleared})
    return jsonify({
        "ok": True,
        "msg": f"已保存 {fname} 参数覆盖 ({changed} 项), CCS 实例清 {cleared} 个",
        "path": str(_model_override_path()),
        "ccs_cleared": cleared,
    })


@app.route("/api/model/params/reset", methods=["POST"])
def api_model_params_reset():
    """清除某个模型的工程覆盖。"""
    body = request.get_json(force=True, silent=True) or {}
    if rt.get_debug().get("running"):
        return jsonify({"ok": False, "error": "OPC 循环运行中, 请先停止再恢复默认"}), 400
    fname = str(body.get("model") or "")
    if fname not in MODEL_FACTORIES:
        return jsonify({"ok": False, "error": f"未知模型: {fname}"}), 400
    overrides = load_project_overrides()
    had = fname in overrides
    overrides.pop(fname, None)
    _write_model_overrides(overrides)
    clear_param_cache()
    cleared = rt.clear_ccs_model_state("模型参数恢复默认")
    rt.log_event("save", f"↩ 恢复 {fname} 模型默认参数, CCS 实例清 {cleared} 个",
                 {"model": fname, "had_override": had, "ccs_cleared": cleared})
    return jsonify({
        "ok": True,
        "msg": f"已恢复 {fname} 默认参数",
        "ccs_cleared": cleared,
    })


# ---------- 赋值脚本(主功能)----------

@app.route("/")
def index():
    """首页即脚本页 (旧 YAML 看板/编辑器已随第二套引擎删除)"""
    return redirect("/script")


def _script_path() -> Path:
    return proj.paths().script


def _backup_dir() -> Path:
    return proj.paths().script_backups


BACKUP_KEEP = 30                              # 保留最近 N 个

def _make_script_backup(reason: str = "save"):
    """把当前 script.txt 备份到 script_backups/script_YYYYMMDD_HHMMSS_<reason>.txt
    旧备份只留最近 BACKUP_KEEP 个。返回备份文件名(或 None)。
    """
    import shutil
    from datetime import datetime
    if not _script_path().exists(): return None
    _backup_dir().mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_reason = "".join(c for c in reason if c.isalnum() or c in "-_")[:20] or "save"
    bk = _backup_dir() / f"script_{ts}_{safe_reason}.txt"
    shutil.copy2(_script_path(), bk)
    # 清理: 只留最近 N 个
    backups = sorted(_backup_dir().glob("script_*.txt"))
    for old in backups[:-BACKUP_KEEP]:
        try: old.unlink()
        except OSError: pass
    return bk.name


@app.route("/api/script")
def api_script_get():
    if not _script_path().exists():
        return jsonify({"content": "", "exists": False})
    return jsonify({
        "content": _script_path().read_text(encoding="utf-8"),
        "exists": True,
        "size": _script_path().stat().st_size,
    })


@app.route("/api/script", methods=["POST"])
def api_script_save():
    content = (request.get_json(force=True) or {}).get("content", "")
    # 解析校验
    try:
        pairs = dsl.parse_script(content)
    except dsl.ParseError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    # 备份后写: 单 .bak (上一份) + 时间戳备份(历史链)
    if _script_path().exists():
        bak = _script_path().with_suffix(".txt.bak")
        bak.write_text(_script_path().read_text(encoding="utf-8"), encoding="utf-8")
        _make_script_backup("save")
    _script_path().parent.mkdir(exist_ok=True)
    _script_path().write_text(content, encoding="utf-8")
    rt.log_event("save", f"💾 保存脚本 ({len(content)} 字节, {len(pairs)} 对)",
                 {"bytes": len(content), "pairs": len(pairs)})
    # 保存(=编译): 自动清理过期 state — 新脚本不再引用的 LAG/RS/CCS key 直接剪掉,
    # 让镜像下次保存不带历史残留
    pruned = rt.prune_state_to_pairs(pairs)
    prune_msg = ""
    total_pruned = pruned["lag"] + pruned["rs"] + pruned["ccs"]
    if total_pruned > 0:
        prune_msg = f" · 🧹 清理过期 {total_pruned} 项"
    # OPC 循环在跑 → 自动在线下装 (0 断流, 不用点 ▶ 运行)
    hot_swap_msg = ""
    hot_swapped = False
    if rt.get_status().get("running"):
        swap_result = rt.swap_pairs(pairs)
        hot_swapped = bool(swap_result.get("hot_swapped"))
        if hot_swapped:
            hot_swap_msg = f" · ♻ 在线下装 (0 断流)"
    return jsonify({
        "ok": True,
        "msg": f"已保存 ({len(content)} 字节, {len(pairs)} 对赋值){hot_swap_msg}{prune_msg}",
        "pairs_count": len(pairs),
        "hot_swapped": hot_swapped,
        "pruned": pruned,
    })


@app.route("/api/script/generate", methods=["POST"])
def api_script_generate():
    """按工艺规则自动生成脚本 (analog + digital 全部)"""
    text = gen.generate(proj.paths())
    if _script_path().exists():
        current = _script_path().read_text(encoding="utf-8")
        text = gen.merge_manual_model_blocks(text, current)
    return jsonify({"ok": True, "content": text})


@app.route("/api/script/swap_pairs", methods=["POST"])
def api_script_swap_pairs():
    """在线下装: 不停 OPC 循环, 原子替换 pairs.
    body 可选 {content}; 不传则从当前工程的 script.txt 读.
    """
    body = request.get_json(force=True, silent=True) or {}
    content = body.get("content")
    if content is None:
        if not _script_path().exists():
            return jsonify({"ok": False, "error": f"{_script_path()} 不存在"}), 400
        content = _script_path().read_text(encoding="utf-8")
    try:
        pairs = dsl.parse_script(content)
    except dsl.ParseError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    if not pairs:
        return jsonify({"ok": False, "error": "脚本为空"}), 400
    return jsonify(rt.swap_pairs(pairs))


def _rewrite_var_desc(content: str, var_name: str, new_desc: str):
    """对 content 里每个 $var 出现:
    - 已跟 (...) → 替换括号内描述
    - 未跟 () → 在后面插入 (新描述)
    跳过注释 + 跳过"描述括号"内部 (描述定义: `(` 紧跟 NODE/VAR 后, 无空格).
    数学表达式 (...) 和函数调用 LIMIT(...) 不算描述, 里面的 $var 照常处理.
    返回 (新内容, 替换次数).
    """
    import re as _re
    out_lines = []
    total = 0
    for line in content.split("\n"):
        if line.lstrip().startswith("#"):
            out_lines.append(line)
            continue
        # 切掉行尾 # 注释
        cut = -1
        d = 0
        for i, ch in enumerate(line):
            if ch in "([（": d += 1
            elif ch in ")]）": d = max(0, d - 1)
            elif ch == "#" and d == 0:
                if i == 0 or line[i-1].isspace():
                    cut = i; break
        code = line[:cut] if cut >= 0 else line
        tail = line[cut:] if cut >= 0 else ""

        new_code = []
        i = 0
        desc_depth = 0   # 仅追踪"描述括号"的深度, 数学/函数 () 不算
        n = len(code)
        while i < n:
            ch = code[i]
            # 已在描述内部 — 只跟踪括号嵌套, 不找 $var
            if desc_depth > 0:
                if ch in "(（": desc_depth += 1
                elif ch in ")）": desc_depth -= 1
                new_code.append(ch); i += 1
                continue
            # 描述外: 判断当前 ( 是不是描述开始 (紧跟 NODE/VAR 后)
            if ch in "(（":
                is_desc = False
                if i > 0 and (code[i-1].isalnum() or code[i-1] in "$._"):
                    # 走回去找 token
                    j = i
                    while j > 0 and (code[j-1].isalnum() or code[j-1] in "$._"):
                        j -= 1
                    token = code[j:i]
                    # $var 或 DPU... 才算描述; FUNC (全大写) 是函数调用, 不算
                    if token.startswith("$"):
                        is_desc = True
                    elif token.startswith("DPU") and len(token) >= 7:
                        is_desc = True
                if is_desc:
                    desc_depth = 1
                new_code.append(ch); i += 1
                continue
            if ch in ")）":
                # 描述外的 ) 是表达式收尾, 直接抄
                new_code.append(ch); i += 1
                continue
            # 找 $var
            if ch == "$":
                m = _re.match(r"\$[A-Za-z_]\w*", code[i:])
                if m and m.group(0) == var_name:
                    end = i + len(var_name)
                    j = end
                    while j < n and code[j].isspace():
                        j += 1
                    if j < n and code[j] in "(（":
                        # 已有 (...) 描述, 找配对右括号 (允许嵌套)
                        op = code[j]; cp = ")" if op == "(" else "）"
                        k = j + 1; d2 = 1
                        while k < n and d2 > 0:
                            if code[k] in "(（": d2 += 1
                            elif code[k] in ")）": d2 -= 1
                            k += 1
                        if d2 == 0:
                            new_code.append(var_name + "(" + new_desc + ")")
                            i = k
                            total += 1
                            continue
                    new_code.append(var_name + "(" + new_desc + ")")
                    i = end
                    total += 1
                    continue
            new_code.append(ch); i += 1
        out_lines.append("".join(new_code) + tail)
    return "\n".join(out_lines), total


@app.route("/api/script/var/rename_desc", methods=["POST"])
def api_var_rename_desc():
    """修改 $var 描述, 在脚本里所有出现位置统一更新.
    body: {var: "$Vh_A", new_desc: "新描述"}
    OPC 点的描述不动 (来自点表, 只读).
    """
    import re as _re
    body = request.get_json(force=True) or {}
    var_name = (body.get("var") or "").strip()
    new_desc = (body.get("new_desc") or "").strip()
    if not var_name.startswith("$") or not _re.match(r"^\$[A-Za-z_]\w*$", var_name):
        return jsonify({"ok": False, "error": f"非法的 $var 名: {var_name!r}"}), 400
    # 描述里禁用 () 和 # 和换行 (会破坏 parse), 自动替换成全角/空格
    new_desc = (new_desc
                .replace("\n", " ").replace("\r", " ")
                .replace("(", "[").replace(")", "]")
                .replace("（", "[").replace("）", "]")
                .replace("#", "＃"))[:60]   # 限 60 字
    if not _script_path().exists():
        return jsonify({"ok": False, "error": f"{_script_path()} 不存在"}), 400
    content = _script_path().read_text(encoding="utf-8")
    new_content, count = _rewrite_var_desc(content, var_name, new_desc)
    if count == 0:
        return jsonify({"ok": False,
                        "error": f"脚本里没找到 {var_name} (检查名字大小写, 或 $var 是否已被定义)"}), 404
    # parse 校验
    try:
        dsl.parse_script(new_content)
    except dsl.ParseError as e:
        return jsonify({"ok": False,
                        "error": f"重命名后脚本 parse 失败: {e}, 已放弃 (脚本未变)"}), 400
    # 备份 + 写
    if _script_path().exists():
        bak = _script_path().with_suffix(".txt.bak")
        bak.write_text(content, encoding="utf-8")
        _make_script_backup("rename_desc")
    _script_path().write_text(new_content, encoding="utf-8")
    rt.log_event("save",
                 f"✏ 重命名 {var_name} 描述 → '{new_desc[:20]}{'...' if len(new_desc) > 20 else ''}' ({count} 处)",
                 {"var": var_name, "count": count, "new_desc": new_desc})
    return jsonify({"ok": True, "count": count, "new_desc": new_desc,
                    "msg": f"✏ {var_name} 描述已更新到 {count} 处"})


@app.route("/api/script/run", methods=["POST"])
def api_script_run():
    body = request.get_json(force=True) or {}
    dt = float(body.get("dt", 1.0))
    # 用脚本文件 or 请求里的 content
    content = body.get("content")
    if content is None:
        if not _script_path().exists():
            return jsonify({"ok": False, "error": f"无 {_script_path()},先保存"}), 400
        content = _script_path().read_text(encoding="utf-8")
    try:
        pairs = dsl.parse_script(content)
    except dsl.ParseError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    if not pairs:
        return jsonify({"ok": False, "error": "脚本为空(全是注释?)"}), 400
    # 已在运行: 先 stop 再 start (热重启, 新加的赋值立刻生效)
    was_running = rt.get_status().get("running", False)
    if was_running:
        rt.stop()
    ok, msg = rt.start(pairs, dt=dt)
    if was_running and ok:
        msg = f"♻ 热重启: {msg}"
    return jsonify({"ok": ok, "msg": msg, "pairs_count": len(pairs)})


@app.route("/api/script/stop", methods=["POST"])
def api_script_stop():
    ok, msg = rt.stop()
    return jsonify({"ok": ok, "msg": msg})


@app.route("/api/script/status")
def api_script_status():
    return jsonify(rt.get_status())


@app.route("/api/script/validate", methods=["POST"])
def api_script_validate():
    """逐行解析脚本, 返回每行错误 + 警告(不执行). 编辑器用来给错误/警告行染色.

    - errors:   parse 失败 (红波浪 + 浅红底)
    - warnings: parse 过但可疑 — 当前只查全角字符 (黄波浪 + 浅黄底)
                 全角 (），：；。 等中文输入法残留, parser 部分接受, 但建议改半角
    函数/表达式可以跨物理行, 校验时按括号闭合后的逻辑语句解析.
    """
    import re as _re
    body = request.get_json(force=True, silent=True) or {}
    content = body.get("content")
    if content is None:
        return jsonify({"ok": False, "error": "缺少 content"}), 400
    errors = []
    warnings = []
    # 描述括号里的全角不算 — 描述允许任意中文, 否则全是误报
    DESC_PAREN_RE = _re.compile(r"\([^()（）]*\)|（[^()（）]*）")
    FULLWIDTH_CHARS = "（），；：。？！"
    for i, logical_line in dsl.iter_logical_lines(content):
        stripped = logical_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            dsl.parse_script(logical_line)
        except dsl.ParseError as e:
            msg = str(e)
            msg = msg.replace("第 1 行格式错", "格式错")\
                     .replace("第 1 行左/右不能为空", "左/右不能为空")\
                     .replace("第 1 行左边无效", "左边无效")\
                     .replace("第 1 行右边无效", "右边无效")
            errors.append({"line": i, "msg": msg})
            continue
        except Exception as e:
            errors.append({"line": i, "msg": str(e)})
            continue
    for i, line in enumerate(content.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # 警告: 全角字符. 但描述括号里的全角不算, 先把描述抠掉再扫
        # 行尾 # 注释里的也不算
        cmt_idx = -1
        depth = 0
        for j, ch in enumerate(line):
            if ch in "([（": depth += 1
            elif ch in ")]）": depth = max(0, depth - 1)
            elif ch == "#" and depth == 0 and (j == 0 or line[j-1].isspace()):
                cmt_idx = j; break
        code_part = line[:cmt_idx] if cmt_idx >= 0 else line
        # 反复抠掉描述括号 (含嵌套, 用 while 直到没得抠)
        scan = code_part
        while True:
            new = DESC_PAREN_RE.sub("", scan)
            if new == scan: break
            scan = new
        bads = [c for c in scan if c in FULLWIDTH_CHARS]
        if bads:
            uniq = "".join(sorted(set(bads)))
            warnings.append({"line": i,
                "msg": f"全角字符 {uniq} (建议改半角, 否则容易混乱)"})
    # $var 引用顺序: 前向引用 (滞后一周期) / 未定义 (永不执行); 同一行多条合并
    var_msgs: dict = {}
    for it in dsl.var_reference_issues(content):
        if it["kind"] == "forward":
            m = f"{it['var']} 在第 {it['def_line']} 行才定义: 本行读到的是上一周期值"
        else:
            m = f"{it['var']} 未定义: 本行永远不会执行"
        var_msgs.setdefault(it["line"], [])
        if m not in var_msgs[it["line"]]:
            var_msgs[it["line"]].append(m)
    for ln, ms in sorted(var_msgs.items()):
        warnings.append({"line": ln, "msg": "; ".join(ms)})
    return jsonify({"ok": True,
                    "errors": errors, "count": len(errors),
                    "warnings": warnings, "warn_count": len(warnings)})


@app.route("/api/script/diagnostics", methods=["GET", "POST"])
def api_script_diagnostics():
    """工程级脚本诊断: 点表引用、写入目标类型、模型工厂匹配。"""
    body = request.get_json(force=True, silent=True) if request.method == "POST" else None
    content = (body or {}).get("content")
    try:
        return jsonify(dsl.validate_project_script(content))
    except Exception as e:
        return jsonify({
            "ok": False,
            "errors": [{"type": "diagnostics", "message": str(e)}],
            "warnings": [],
            "summary": {},
        }), 500


@app.route("/api/opc/endpoint")
def api_opc_endpoint_get():
    """读 OPC 端点配置 (mode + 两个 URL + 当前 url + 是否在跑)"""
    cfg = rt.get_endpoint_config()
    cfg["running"] = rt.get_status().get("running", False)
    return jsonify(cfg)


@app.route("/api/opc/endpoint", methods=["POST"])
def api_opc_endpoint_set():
    """切换 mode + 可选更新 vm_url. 在跑时拒绝, 让用户先停"""
    body = request.get_json(force=True, silent=True) or {}
    mode = body.get("mode")
    vm_url = body.get("vm")
    if rt.get_status().get("running"):
        return jsonify({"ok": False,
                        "error": "OPC 循环在运行, 请先点【■ 停止】再切换端点"}), 409
    try:
        cfg = rt.set_endpoint_mode(mode, vm_url=vm_url)
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    cfg["running"] = False
    return jsonify({"ok": True, **cfg})


@app.route("/api/opc/probe")
def api_opc_probe():
    """OPC 端点探活 (TCP 级, 后台 5s 自动探, 此接口读最近结果, 不阻塞).

    返回 {url, mode, ok, latency_ms, error, ts, running}
    - ok=True: TCP 通 (NTVDPU + 防火墙都没拦)
    - ok=False: 不通 + error 说明
    - ok=None: 探活还没跑过 (启动瞬间)
    """
    res = rt.get_probe_status()
    res["running"] = rt.get_status().get("running", False)
    return jsonify(res)


@app.route("/api/opc/probe", methods=["POST"])
def api_opc_probe_force():
    """立即重新探活一次 (不等 5s 周期). 切换端点 / 改 VM URL 后用."""
    res = rt.probe_now()
    res["running"] = rt.get_status().get("running", False)
    return jsonify(res)


# 由 __main__.py 在启动时填充 — 重启时原样传给新进程
_ORIGINAL_ARGV: list = []


@app.route("/api/viewer/restart", methods=["POST"])
def api_viewer_restart():
    """从 UI 重启 viewer 进程 (改了 Python 代码后, 不用回终端 Ctrl+C).

    流程:
      1. 校验 OPC 未运行 (运行中拒绝 — 防误操作中断通讯)
      2. 用相同参数 spawn 一个 detached trampoline 子进程
      3. trampoline 等 1.5s (给当前进程释放 5002 端口的时间) 后启新 viewer
      4. 当前进程返回响应, 300ms 后 os._exit(0)
    """
    import os
    import subprocess
    import threading

    if rt.get_status().get("running"):
        return jsonify({
            "ok": False,
            "error": "OPC 循环在运行, 请先点【■ 停止】再重启"
        }), 409

    import sys as _sys
    cwd = os.getcwd()
    user_args = list(_ORIGINAL_ARGV)
    inner = [_sys.executable, "-m", "src.viewer"] + user_args

    # 跨平台 detached 启动小桥接进程, 等 1.5s 让父进程释放端口后再起新 viewer
    py_code = (
        "import time, subprocess\n"
        "time.sleep(1.5)\n"
        f"subprocess.Popen({inner!r}, cwd={cwd!r})\n"
    )
    try:
        if _sys.platform == "win32":
            DETACHED_PROCESS = 0x00000008
            CREATE_NEW_PROCESS_GROUP = 0x00000200
            subprocess.Popen(
                [_sys.executable, "-c", py_code],
                creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                close_fds=True, cwd=cwd,
            )
        else:
            subprocess.Popen(
                [_sys.executable, "-c", py_code],
                start_new_session=True, close_fds=True, cwd=cwd,
            )
    except Exception as e:
        return jsonify({"ok": False,
                        "error": f"派生新进程失败: {e}"}), 500

    rt.log_event("system",
                 f"↻ 用户从 UI 触发 viewer 重启 (args={user_args})",
                 {"args": user_args})

    # 返回响应后短暂等待, 然后退出 — 让响应能完整送达浏览器
    def _bye():
        import time as _t
        _t.sleep(0.3)
        os._exit(0)
    threading.Thread(target=_bye, daemon=True).start()

    return jsonify({
        "ok": True,
        "msg": "viewer 重启中, 约 3 秒后会自动重连"
    })


@app.route("/api/script/debug")
def api_script_debug():
    """完整 debug 包 (状态/摘要/失败 top/日志), 用于沟通调试"""
    return jsonify(rt.get_debug())


@app.route("/api/script/events")
def api_script_events():
    """事件时间线 (启停/重连/镜像/清状态等), 新→旧"""
    return jsonify({"events": rt.get_events()})


@app.route("/api/script/reset_state", methods=["POST"])
def api_script_reset_state():
    """清空持久状态 (RS/LAG/中间变量) — '从头开始'仿真"""
    n = rt.reset_persistent_state()
    return jsonify({"ok": True, "cleared": n,
                    "msg": f"已清: RS {n['rs']} / LAG {n['lag']} / $var {n['var']}"})


@app.route("/api/script/reinit", methods=["POST"])
def api_script_reinit():
    """初始化跟踪态 — 清 LAG/$var/last_written, 保留 RS 锁存和镜像文件"""
    n = rt.reinit_tracking_state()
    return jsonify({"ok": True, "cleared": n,
                    "msg": f"已重置初值: LAG {n['lag']} / $var {n['var']} 清 (RS 锁存保留, 镜像保留)"})


@app.route("/api/script/reinit_from_dcs", methods=["POST"])
def api_script_reinit_from_dcs():
    """从 DCS 读当前值, 把直接写 OPC 的 LAG 的 lag_state 设为 DCS 值 (VM 镜像还原后用)"""
    try:
        return jsonify(rt.reinit_lag_from_dcs())
    except Exception as e:
        app.logger.exception("reinit_from_dcs failed")
        return jsonify({"ok": False, "error": f"上载异常: {e}",
                        "msg": f"✗ 上载异常: {e}"})


@app.route("/api/script/dryrun_preview", methods=["POST"])
def api_script_dryrun_preview():
    """干运行预演: 读 DCS 现状 → 算一遍 → 报告 (computed vs actual vs diff vs risk)"""
    try:
        return jsonify(rt.dryrun_preview())
    except Exception as e:
        app.logger.exception("dryrun_preview failed")
        return jsonify({"ok": False, "error": f"预演异常: {e}"})


@app.route("/api/script/state/save", methods=["POST"])
def api_script_state_save():
    """显式保存当前状态镜像 (RS/LAG/中间变量)"""
    body = request.get_json(force=True, silent=True) or {}
    return jsonify(rt.save_state_snapshot(force=bool(body.get("force"))))


@app.route("/api/script/state/restore", methods=["POST"])
def api_script_state_restore():
    """从镜像恢复状态. body 里可选 {"path": "snapshot_YYYYMMDD_HHMMSS.json"} 从历史副本恢复"""
    body = request.get_json(force=True, silent=True) or {}
    return jsonify(rt.restore_state_snapshot(path=body.get("path")))


@app.route("/api/script/state/backups")
def api_script_state_backups():
    """列出所有历史镜像副本"""
    return jsonify({"items": rt.list_snapshot_backups()})


@app.route("/api/script/state/backup/delete", methods=["POST"])
def api_script_state_backup_delete():
    """删除指定的历史镜像副本"""
    body = request.get_json(force=True, silent=True) or {}
    name = (body.get("path") or "").strip()
    if not name or "/" in name or "\\" in name or ".." in name or not name.endswith(".json"):
        return jsonify({"ok": False, "error": f"非法历史镜像名: {name!r}"}), 400
    p = rt.snapshot_backup_dir() / name
    if not p.exists():
        return jsonify({"ok": False, "error": "文件不存在"}), 404
    try:
        p.unlink()
        rt.log_event("snapshot", f"🗑 删除历史镜像 {name}")
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/script/state/info")
def api_script_state_info():
    """当前镜像信息 (?detail=1 时返回每个模块的具体值)"""
    detail = request.args.get("detail") in ("1", "true", "yes")
    return jsonify(rt.get_snapshot_info(with_detail=detail))


@app.route("/api/script/state/delete", methods=["POST"])
def api_script_state_delete():
    """删除镜像文件"""
    try:
        sp = rt.snapshot_path()
        if sp.exists():
            sp.unlink()
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ---------- 工程切换 ----------

@app.route("/api/project")
def api_project_get():
    """工程清单 + 当前激活"""
    items = [{"name": n, "display": proj.paths(n).display} for n in proj.list_projects()]
    return jsonify({"active": proj.get_active(), "projects": items})


@app.route("/api/project/templates")
def api_project_templates():
    """工程创建向导:列出可用模板。"""
    return jsonify({"templates": project_wizard.list_templates()})


@app.route("/api/project/create", methods=["POST"])
def api_project_create():
    """工程创建向导:按模板创建工程。"""
    global _SYMBOLS_CACHE
    if rt.get_status().get("running"):
        return jsonify({"ok": False, "error": "OPC 循环运行中, 先点【■ 停止】再创建工程"}), 409
    body = request.get_json(force=True, silent=True) or {}
    try:
        result = project_wizard.create_project_from_template(
            name=(body.get("name") or "").strip(),
            template=(body.get("template") or "usc_ccs_1000mw").strip(),
            display=(body.get("display") or None),
            capacity_mw=body.get("capacity_mw"),
            model_factory=(body.get("model_factory") or None),
            local_url=(body.get("local_url") or None),
            vm_url=(body.get("vm_url") or None),
            mode=body.get("mode") or "local",
            overwrite=bool(body.get("overwrite", False)),
            overwrite_script=bool(body.get("overwrite_script", False)),
            overwrite_endpoints=bool(body.get("overwrite_endpoints", False)),
            activate=bool(body.get("activate", True)),
        )
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    if result.get("activated"):
        rt.switch_project(result["name"])
        _SYMBOLS_CACHE = None
    return jsonify(result)


@app.route("/api/project", methods=["POST"])
def api_project_switch():
    """切换工程 — 运行中拒绝; 成功后前端整页 reload"""
    global _SYMBOLS_CACHE
    name = (request.get_json(force=True, silent=True) or {}).get("name", "")
    r = rt.switch_project(name)
    if not r.get("ok"):
        return jsonify(r), 409
    _SYMBOLS_CACHE = None     # 点表跟工程走, 切换后重扫
    return jsonify(r)


@app.route("/api/script/backups")
def api_script_backups_list():
    """列出所有时间戳备份(新→旧)"""
    from datetime import datetime
    if not _backup_dir().exists():
        return jsonify({"items": []})
    items = []
    for fn in sorted(_backup_dir().glob("script_*.txt"), reverse=True):
        st = fn.stat()
        items.append({
            "name": fn.name,
            "size": st.st_size,
            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return jsonify({"items": items, "keep": BACKUP_KEEP})


@app.route("/api/script/backups/<name>")
def api_script_backup_get(name):
    """获取指定备份内容(供前端预览/恢复用)"""
    # 文件名级校验
    if not name.startswith("script_") or not name.endswith(".txt") \
       or any(c in name for c in ("/", "\\", ":", "..", "\x00")):
        return jsonify({"error": "非法备份名"}), 400
    fn = _backup_dir() / name
    # 路径级校验: 解析后必须在 _backup_dir() 内 (防符号链/特殊解析)
    try:
        real = fn.resolve(strict=False)
        bdir = _backup_dir().resolve(strict=False)
        if not str(real).startswith(str(bdir)):
            return jsonify({"error": "非法路径"}), 400
    except (OSError, ValueError):
        return jsonify({"error": "路径解析失败"}), 400
    if not fn.exists():
        return jsonify({"error": "备份不存在"}), 404
    return jsonify({"content": fn.read_text(encoding="utf-8"), "name": name})


@app.route("/api/script/backup", methods=["POST"])
def api_script_backup_make():
    """打备份。两种用法:
       - 不传 content:备份当前盘上 script.txt
       - 传 content:把 content 直接写到备份目录(用于备份 editor 未保存内容)
    """
    from datetime import datetime
    body = request.get_json(force=True, silent=True) or {}
    reason = body.get("reason", "manual")
    content = body.get("content")
    safe_reason = "".join(c for c in reason if c.isalnum() or c in "-_")[:20] or "manual"

    if content is not None:
        # 备份 editor 内容
        if not content.strip():
            return jsonify({"ok": False, "error": "editor 为空,不备份"}), 400
        _backup_dir().mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        bk = _backup_dir() / f"script_{ts}_{safe_reason}.txt"
        bk.write_text(content, encoding="utf-8")
        # 清理: 只留最近 N 个
        backups = sorted(_backup_dir().glob("script_*.txt"))
        for old in backups[:-BACKUP_KEEP]:
            try: old.unlink()
            except OSError: pass
        return jsonify({"ok": True, "msg": f"已备份 editor → {bk.name}", "name": bk.name})

    name = _make_script_backup(safe_reason)
    if name is None:
        return jsonify({"ok": False, "error": "脚本文件不存在"}), 400
    return jsonify({"ok": True, "msg": f"已备份 → {name}", "name": name})


# 缓存 symbols(扫一次 CSV 即可,IO 点表是静态的)
_SYMBOLS_CACHE = None

@app.route("/api/script/symbols")
def api_script_symbols():
    """所有 IO 点(短码/描述/KKS/方向)— 给编辑器自动补全用"""
    global _SYMBOLS_CACHE
    if _SYMBOLS_CACHE is None:
        import glob as _g
        import csv as _csv
        import re as _re
        items = []
        # 优先用工程 io_dir, 找不到按 io_fallback_globs 回退
        pp = proj.paths()
        candidates = sorted(_g.glob(f"{pp.io_dir}/{pp.io_glob}"))
        if not candidates:
            for pat in pp.io_fallback_globs:
                candidates = sorted(_g.glob(pat))
                if candidates:
                    break
            candidates = [c for c in candidates if "_" not in Path(c).stem
                          or Path(c).stem.startswith("DPU")]
        # SH 段正则: SH<图号>.<块名>.<端子>
        # 块名允许字母/数字/下划线任意组合 (PROYR 纯字母, AALMZML 纯字母, PRO21120, X_VALVE 都得过)
        SH_RE = _re.compile(r"^(SH\d+)\.([A-Z][A-Z0-9_]*)\.([A-Z][A-Z0-9_]*)$")
        for fn in candidates:
            dpu = _dpu_from_filename(Path(fn).stem)
            # (1) HW.XX0000.PV — 走 load_points (严格筛)
            for p in load_points(fn):
                short = p["name"].replace("HW.", "").replace(".PV", "")
                items.append({
                    "label": f"{dpu}.{short}",
                    "desc": (p.get("desc") or "").strip(),
                    "kks": (p.get("kks") or "").strip(),
                    "code": p.get("code") or "",
                })
            # (2) SH<图号>.<块名>.<端子> — 自己扫(组态块端子,可读可写)
            try:
                lines = read_table_text(fn).splitlines()
                for ln in lines[2:]:
                    try: row = next(_csv.reader([ln]))
                    except: continue
                    if len(row) < 5: continue
                    name = row[1].strip()
                    m = SH_RE.match(name)
                    if not m: continue
                    items.append({
                        "label": f"{dpu}.{name}",   # DPU3013.SH0500.PRO21120.IN
                        "desc": row[2].strip(),
                        "kks": (row[3].strip() if len(row) > 3 else ""),
                        "code": m.group(3),         # IN / OUT / PV (端子类型)
                    })
            except Exception as e:
                logger.warning(f"扫 SH 段失败 [{fn}]: {e}")
        _SYMBOLS_CACHE = items
    return jsonify({"items": _SYMBOLS_CACHE, "count": len(_SYMBOLS_CACHE)})


@app.route("/api/script/symbols/reload", methods=["POST"])
def api_script_symbols_reload():
    """点表 CSV 改了之后重新加载 symbols (清缓存)"""
    global _SYMBOLS_CACHE
    _SYMBOLS_CACHE = None
    # 立即重新加载一次
    return api_script_symbols()


@app.route("/api/script/symbols/from_opc", methods=["POST"])
def api_script_symbols_from_opc():
    """从 OPC Server 浏览实际点表, merge 进 symbols 缓存。
    优势:不依赖 CSV 同步, 新增/删除的硬件点立即可见。
    缺点:OPC BrowseName 只有点名,描述/KKS 仍需依靠 CSV 补充。
    """
    import asyncio
    from src.opc_client.client import OPCClient

    body = request.get_json(force=True, silent=True) or {}
    dpus = body.get("dpus") or []
    opc_url = body.get("opc_url", "opc.tcp://localhost:9440")

    # 默认: 浏览工程 io_dir 里所有点表对应的 DPU
    if not dpus:
        seen = set()
        import glob as _g
        pp = proj.paths()
        for fn in _g.glob(f"{pp.io_dir}/{pp.io_glob}"):
            seen.add(_dpu_from_filename(Path(fn).stem))
        # 回退: 按 io_fallback_globs 扫
        if not seen:
            for pat in pp.io_fallback_globs:
                for fn in _g.glob(pat):
                    stem = Path(fn).stem
                    if "_" in stem: continue
                    seen.add(stem)
                if seen:
                    break
        dpus = sorted(seen)

    async def _run():
        client = OPCClient(opc_url)
        try:
            await client.connect(retry_count=2, retry_interval=2.0)
        except Exception as e:
            return None, f"OPC 连接失败: {e}"
        try:
            all_pts = []
            for dpu in dpus:
                pts = await client.browse_hw_points(dpu)
                for p in pts:
                    p["dpu"] = dpu
                all_pts.extend(pts)
            return all_pts, None
        finally:
            try: await client.disconnect()
            except Exception: pass

    try:
        pts, err = asyncio.run(_run())
    except Exception as e:
        return jsonify({"ok": False, "error": f"浏览异常: {e}"}), 500
    if err:
        return jsonify({"ok": False, "error": err}), 502

    added = _merge_opc_points_into_symbols(pts)
    return jsonify({
        "ok": True,
        "msg": f"OPC 浏览 {len(dpus)} 个 DPU, 共 {len(pts)} 个 HW 点, 新增 {added} 个",
        "count": len(_SYMBOLS_CACHE),
        "added": added,
        "dpus": dpus,
    })


def _merge_opc_points_into_symbols(pts: list) -> int:
    """把 OPC Browse 结果合并到原 symbols 缓存; CSV 已有描述/KKS 优先保留。"""
    global _SYMBOLS_CACHE
    if _SYMBOLS_CACHE is None:
        api_script_symbols()  # 触发首次加载
    by_label = {s["label"]: s for s in (_SYMBOLS_CACHE or [])}
    added = 0
    for p in pts:
        label = f"{p['dpu']}.{p['name']}"
        if label not in by_label:
            by_label[label] = {
                "label": label, "desc": "",
                "kks": "", "code": p["code"],
                "_from_opc": True,
            }
            added += 1
    _SYMBOLS_CACHE = list(by_label.values())
    return added


async def _browse_dpus_from_opc(dpus: list[str], opc_url: str) -> tuple[list[dict], Optional[str]]:
    from src.opc_client.client import OPCClient

    client = OPCClient(opc_url)
    try:
        await client.connect(retry_count=2, retry_interval=2.0)
    except Exception as e:
        return [], f"OPC 连接失败: {e}"
    try:
        all_pts = []
        for dpu in dpus:
            pts = await client.browse_hw_points(dpu)
            for p in pts:
                p["dpu"] = dpu
            all_pts.extend(pts)
        return all_pts, None
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


def _opc_parent_node(node_id: str) -> tuple[Optional[str], str]:
    """把 ns=0;s=DPU.SH0098.X.PV 拆成父节点和叶子名。"""
    node = str(node_id or "").strip()
    if not node:
        return None, ""
    prefix = "ns=0;s="
    if node.lower().startswith(prefix):
        body = node[len(prefix):]
    else:
        body = node
        prefix = ""
    if "." not in body:
        return None, body
    parent, leaf = body.rsplit(".", 1)
    return f"{prefix}{parent}", leaf


async def _opc_node_exists(client, node_id: str) -> bool:
    """通过父节点 Browse 校验节点存在; Browse 不可用时退化为读值探测。"""
    parent, leaf = _opc_parent_node(node_id)
    if parent and leaf:
        try:
            children = await client.browse_children(parent)
            leaf_up = leaf.upper()
            node_up = str(node_id).upper()
            if any(name.upper() == leaf_up or child_id.upper() == node_up for name, child_id in children):
                return True
        except Exception:
            pass
    try:
        await client.read_data_value(node_id)
        return True
    except Exception:
        return False


async def _probe_points_from_opc(points: list[dict], opc_url: str) -> tuple[list[dict], Optional[str]]:
    """校验指定点是否已被 OPC 浏览到。

    HW 点沿用 DPU.HW 批量浏览; SH/软点按完整节点路径确认存在。
    """
    from src.opc_client.client import OPCClient

    client = OPCClient(opc_url)
    try:
        await client.connect(retry_count=2, retry_interval=2.0)
    except Exception as e:
        return [], f"OPC 连接失败: {e}"
    try:
        all_pts: list[dict] = []
        hw_dpus = set()
        node_items: list[tuple[dict, str, str, str]] = []
        for item in points:
            node = io_mgr.opc_node_from_item(item)
            if not node:
                continue
            dpu, point = io_mgr.split_dpu_point(item.get("dpu", ""), item.get("name", ""))
            up = point.upper()
            if io_mgr.HW_POINT_RE.match(up):
                hw_dpus.add(dpu)
            else:
                node_items.append((item, dpu, point, node))

        for dpu in sorted(hw_dpus):
            pts = await client.browse_hw_points(dpu)
            for p in pts:
                p["dpu"] = dpu
            all_pts.extend(pts)

        seen_nodes = {str(p.get("node", "")).upper() for p in all_pts if p.get("node")}
        for _item, dpu, point, node in node_items:
            node_up = node.upper()
            if node_up in seen_nodes:
                continue
            if await _opc_node_exists(client, node):
                all_pts.append({
                    "dpu": dpu,
                    "name": point.upper(),
                    "code": io_mgr.point_code(point),
                    "node": node,
                })
                seen_nodes.add(node_up)
        return all_pts, None
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


@app.route("/api/io/points/search")
def api_io_points_search():
    """从当前工程原始备份点表搜索可加入 OPC 通讯的点。"""
    try:
        d = io_mgr.search_raw_points(
            proj.paths(),
            query=request.args.get("q", ""),
            dpu=request.args.get("dpu", ""),
            limit=int(request.args.get("limit", 300)),
        )
        return jsonify({"ok": True, **d})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/io/points/selected")
def api_io_points_selected():
    """列出当前 simple 点表中已经选入的硬件 IO 点。"""
    try:
        d = io_mgr.selected_points(
            proj.paths(),
            query=request.args.get("q", ""),
            dpu=request.args.get("dpu", ""),
            limit=int(request.args.get("limit", 500)),
        )
        return jsonify({"ok": True, **d})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/io/points/add", methods=["POST"])
def api_io_points_add():
    """把 raw 中选中的点加入 filtered/simple。"""
    global _SYMBOLS_CACHE
    if rt.get_status().get("running"):
        return jsonify({"ok": False, "error": "OPC 循环运行中, 先点【■ 停止】再改点表"}), 409
    body = request.get_json(force=True, silent=True) or {}
    try:
        result = io_mgr.add_points(proj.paths(), body.get("points") or [], sync_nt6000=True)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    _SYMBOLS_CACHE = None
    rt.log_event("save",
                 f"🧩 添加 OPC 通讯点 {len(result['added'])} 个, DPU: {', '.join(result['touched_dpus']) or '-'}",
                 {"added": result["added"], "skipped": result["skipped"], "nt6000": result.get("nt6000")})
    return jsonify(result)


@app.route("/api/io/points/remove", methods=["POST"])
def api_io_points_remove():
    """从 filtered/simple 删除点; raw 原始归档不动。"""
    global _SYMBOLS_CACHE
    if rt.get_status().get("running"):
        return jsonify({"ok": False, "error": "OPC 循环运行中, 先点【■ 停止】再改点表"}), 409
    body = request.get_json(force=True, silent=True) or {}
    try:
        result = io_mgr.remove_points(proj.paths(), body.get("points") or [], sync_nt6000=True)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    _SYMBOLS_CACHE = None
    rt.log_event("save",
                 f"🧩 删除 OPC 通讯点 {len(result['removed'])} 个, DPU: {', '.join(result['touched_dpus']) or '-'}",
                 {"removed": result["removed"], "skipped": result["skipped"], "nt6000": result.get("nt6000")})
    return jsonify(result)


@app.route("/api/io/points/probe", methods=["POST"])
def api_io_points_probe():
    """OPC Browse 校验: 能浏览到即说明 DPU 侧已重载/下装生效。"""
    import asyncio

    body = request.get_json(force=True, silent=True) or {}
    points = body.get("points") or []
    dpus = body.get("dpus") or []
    if points:
        dpus = sorted({io_mgr.normalize_dpu(p.get("dpu", "")) for p in points if p.get("dpu")})
    else:
        dpus = sorted({io_mgr.normalize_dpu(d) for d in dpus if d})
    if not dpus:
        return jsonify({"ok": False, "error": "缺少 DPU 或点列表"}), 400

    url = rt.get_endpoint_config().get("url") or "opc.tcp://127.0.0.1:9440"
    try:
        if points:
            pts, err = asyncio.run(_probe_points_from_opc(points, url))
        else:
            pts, err = asyncio.run(_browse_dpus_from_opc(dpus, url))
    except Exception as e:
        return jsonify({"ok": False, "error": f"浏览异常: {e}"}), 500
    if err:
        return jsonify({"ok": False, "error": err, "dpus": dpus, "url": url}), 502

    added = _merge_opc_points_into_symbols(pts)
    checked = points
    if not checked:
        checked = io_mgr.selected_points(proj.paths(), dpu=dpus[0] if len(dpus) == 1 else "", limit=2000)["items"]
    marked = io_mgr.mark_opc_visible(checked, pts)
    rt.log_event("opc",
                 f"🔎 OPC 浏览校验 {len(dpus)} 个 DPU: 已生效 {marked['visible']} / 未见 {marked['missing']}",
                 {"dpus": dpus, "url": url, "visible": marked["visible"], "missing": marked["missing"]})
    return jsonify({
        "ok": True,
        "url": url,
        "dpus": dpus,
        "opc_points": len(pts),
        "symbols_added": added,
        **marked,
    })


@app.route("/script")
def script_page():
    """主页面: templates/script.html + static/script.{css,js}; 函数清单从统一函数表注入"""
    return render_template("script.html", dsl_funcs=dsl.function_catalog(),
                           asset_ver=_asset_version())


_STATIC_DIR = Path(__file__).parent / "static"


def _asset_version() -> int:
    """静态文件最新修改时间 — 拼到 URL 上, 改了 js/css 后浏览器不会用旧缓存"""
    try:
        return int(max(p.stat().st_mtime for p in _STATIC_DIR.iterdir()))
    except (OSError, ValueError):
        return 0


def run(host: str = "127.0.0.1", port: int = 5002, debug: bool = False) -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s")
    print(f"LeDCSSIM viewer — http://{host}:{port}/script")
    print(f"  工程: {proj.get_active()}  (Ctrl-C 退出)")
    # 启动后台 OPC 探活线程 — UI 顶栏的 🟢/🔴 状态点用它
    rt.start_probe_thread()
    app.run(host=host, port=port, debug=debug, use_reloader=False)
