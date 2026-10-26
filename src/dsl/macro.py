# -*- coding: utf-8 -*-
"""设备模板 — 解析前的文本展开 (DEFINE / USE / INCLUDE)

    INCLUDE coal_mill.dsl          引入模板库文件 (工程目录优先, 其次 config/dsl_lib/)
    DEFINE MILL(X)                 定义模板, 形参在体内写成 {X}
    $Mill_{X}_Run = RS($Mill_{X}_StartCmd, $Mill_{X}_StopCmd)
    END
    USE MILL(A)                    在此处展开一份, {X} 替换为 A

- 纯文本替换, 展开结果再交给 parser — 求值/运行时完全不感知模板.
- 模板可先用后定义; 模板体内可 USE 别的模板 (最多嵌套 8 层); 同一文件只 INCLUDE 一次.
- 每个展开行带"出处" (主脚本行号 + 说明), 报错和编辑器标记都指回主脚本里的行.
- 脚本里没有这些关键字时原样返回, 行为与不支持模板时完全相同.
"""
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Dict, List, Optional, Sequence, Tuple

from src.textio import decode_table_bytes

from .errors import ParseError

_DEFINE_RE = re.compile(r"^\s*DEFINE\s+([A-Z][A-Z0-9_]*)\s*\(([^()]*)\)\s*(#.*)?$")
_USE_RE = re.compile(r"^\s*USE\s+([A-Z][A-Z0-9_]*)\s*\(([^()]*)\)\s*(#.*)?$")
_END_RE = re.compile(r"^\s*END\s*(#.*)?$")
_INCLUDE_RE = re.compile(r"^\s*INCLUDE\s+([^\s#]+)\s*(#.*)?$")
_KEYWORD_RE = re.compile(r"^\s*(DEFINE|USE|END|INCLUDE)\b", re.M)
_PARAM_RE = re.compile(r"^[A-Za-z_]\w*$")
_ARG_RE = re.compile(r"^[\w.\-]+$")
MAX_DEPTH = 8
MAX_LINES = 200_000     # 展开后总行数上限 (防嵌套扇出爆炸)


@dataclass(frozen=True)
class Origin:
    """展开后某一行的出处"""
    line: int          # 主脚本行号 (模板展开行 = 对应 USE / INCLUDE 所在行)
    note: str = ""     # 说明, 如 "USE MILL(A) → 模板 MILL 第 3 行"


@dataclass
class _Template:
    name: str
    params: List[str]
    body: List[Tuple[str, str, int]]     # (文本, 来源文件标签, 来源行号)
    where: str


def has_macros(text: str) -> bool:
    return bool(_KEYWORD_RE.search(text))


def default_include_dirs() -> List[Path]:
    """INCLUDE 搜索顺序: 当前工程目录 → 平台模板库 config/dsl_lib/"""
    dirs = []
    try:
        from src import project as proj
        dirs.append(proj.paths().root)
    except Exception:
        pass
    dirs.append(Path("config/dsl_lib"))
    return dirs


def _split_args(s: str) -> List[str]:
    s = s.strip()
    return [a.strip() for a in s.split(",")] if s else []


def expand(text: str, include_dirs: Optional[Sequence[Path]] = None) -> Tuple[str, List[Origin]]:
    """展开模板. 返回 (展开后文本, 每行出处). 出错抛 ParseError (带主脚本行号)."""
    lines = text.splitlines()
    if not has_macros(text):
        return text, [Origin(i) for i in range(1, len(lines) + 1)]

    templates: Dict[str, _Template] = {}
    included: set = set()

    def _err(main_line: int, msg: str):
        raise ParseError(f"第 {main_line} 行{msg}")

    def _resolve_include(name: str, main_line: int) -> Path:
        win, posix = PureWindowsPath(name), PurePosixPath(name)
        if win.drive or win.root or posix.root or ".." in win.parts or ".." in posix.parts:
            _err(main_line, f" INCLUDE 只接受工程目录/模板库内的相对路径: {name!r}")
        dirs = list(include_dirs) if include_dirs is not None else default_include_dirs()
        for d in dirs:
            p = Path(d) / name
            if p.is_file():
                return p
        _err(main_line, f" INCLUDE 找不到 {name!r} (搜索: {', '.join(str(d) for d in dirs)})")

    def _collect(src_lines, label: str, main_line_of, depth: int) -> List[Tuple[str, Origin, str, int]]:
        """第一遍: 处理 INCLUDE, 收集 DEFINE, 返回其余行 [(文本, 出处, 来源标签, 来源行号)]"""
        out = []
        i = 0
        while i < len(src_lines):
            raw = src_lines[i]
            ln = i + 1
            main_ln = main_line_of(ln)
            m_inc = _INCLUDE_RE.match(raw)
            m_def = _DEFINE_RE.match(raw)
            if m_inc:
                path = _resolve_include(m_inc.group(1), main_ln)
                key = str(path.resolve())
                if key not in included:
                    if depth >= MAX_DEPTH:
                        _err(main_ln, " INCLUDE 嵌套过深")
                    included.add(key)
                    try:
                        sub = decode_table_bytes(path.read_bytes()).splitlines()   # UTF-8 优先, 否则 GBK
                    except OSError as e:
                        _err(main_ln, f" INCLUDE 读取失败 {path}: {e}")
                    out.extend(_collect(sub, path.name, lambda _l, m=main_ln: m, depth + 1))
                i += 1
                continue
            if m_def:
                name = m_def.group(1)
                params = _split_args(m_def.group(2))
                if any(not _PARAM_RE.match(p) for p in params):
                    _err(main_ln, f" DEFINE {name} 形参非法: {m_def.group(2)!r}")
                if name in templates:
                    _err(main_ln, f" 模板 {name} 重复定义 (已在 {templates[name].where})")
                body = []
                j = i + 1
                while j < len(src_lines) and not _END_RE.match(src_lines[j]):
                    if _DEFINE_RE.match(src_lines[j]):
                        _err(main_line_of(j + 1), f" 模板 {name} 未用 END 结束就开始了新的 DEFINE")
                    body.append((src_lines[j], label, j + 1))
                    j += 1
                if j >= len(src_lines):
                    _err(main_ln, f" DEFINE {name} 缺少 END")
                where = f"{label} 第 {ln} 行" if label else f"第 {ln} 行"
                templates[name] = _Template(name, params, body, where)
                i = j + 1
                continue
            if _END_RE.match(raw):
                _err(main_ln, " 多余的 END (没有对应的 DEFINE)")
            out.append((raw, Origin(main_ln, "" if not label else f"{label} 第 {ln} 行"), label, ln))
            i += 1
        return out

    body_lines = _collect(lines, "", lambda l: l, 0)

    def _use(name: str, args: List[str], main_ln: int, depth: int, chain: str) -> List[Tuple[str, Origin, bool]]:
        if depth > MAX_DEPTH:
            _err(main_ln, f" 模板嵌套过深 ({chain})")
        tpl = templates.get(name)
        if tpl is None:
            _err(main_ln, f" USE 了未定义的模板 {name} (已定义: {', '.join(sorted(templates)) or '无'})")
        if len(args) != len(tpl.params):
            _err(main_ln, f" USE {name} 需要 {len(tpl.params)} 个参数 ({', '.join(tpl.params)}), 实际 {len(args)}")
        for a in args:
            if not _ARG_RE.match(a):
                _err(main_ln, f" USE {name} 实参非法: {a!r} (只允许字母/数字/下划线/点/负号)")
        here = f"{chain} → {name}({', '.join(args)})" if chain else f"USE {name}({', '.join(args)})"
        out = []
        for text, label, src_ln in tpl.body:
            for p, a in zip(tpl.params, args):
                text = text.replace("{" + p + "}", a)
            m_use = _USE_RE.match(text)
            if m_use:
                out.extend(_use(m_use.group(1), _split_args(m_use.group(2)), main_ln, depth + 1, here))
            else:
                where = f"{label} " if label else ""
                out.append((text, Origin(main_ln, f"{here}, 模板 {where}第 {src_ln} 行"), True))
            if len(out) > MAX_LINES:
                _err(main_ln, f" 模板展开超过 {MAX_LINES} 行 ({here}), 检查嵌套 USE")
        return out

    result: List[Tuple[str, Origin, bool]] = []      # (文本, 出处, 是否来自模板体)
    for raw, origin, _label, _ln in body_lines:
        m_use = _USE_RE.match(raw)
        if m_use:
            result.extend(_use(m_use.group(1), _split_args(m_use.group(2)), origin.line, 1, ""))
            if len(result) > MAX_LINES:
                _err(origin.line, f" 模板展开超过 {MAX_LINES} 行, 检查嵌套 USE")
        else:
            result.append((raw, origin, False))

    # 只检查模板体展开出的行: 普通行描述里的 {..} (如 "流量{A侧}") 不受影响
    for t, o, from_tpl in result:
        if from_tpl and "{" in t and re.search(r"\{[A-Za-z_]\w*\}", t.split("#", 1)[0]):
            _err(o.line, f" 模板占位符没有被替换: {t.strip()!r} ({o.note})")
    return "\n".join(t for t, _o, _f in result), [o for _t, o, _f in result]


def describe(origin: Origin) -> str:
    return f"第 {origin.line} 行" + (f" ({origin.note})" if origin.note else "")
