# -*- coding: utf-8 -*-
"""DSL 解析: 脚本文本 -> [(lhs_full_node, rhs_ast)]

rhs_ast 形态:
  float                       常数
  'ns=0;s=...'                OPC 节点
  '$xxx'                      中间变量
  (fname, [args])             函数调用 / 中缀运算 (args 可嵌套)
  ('INST_PIN', ['$X.PIN'])    模型实例管脚
"""
import re
from typing import List, Tuple, Union

from .errors import ParseError
from .functions import FUNC_ARITY, SUPPORTED_FUNCS
from .macro import describe, expand
from .syntax import short_to_full


def _strip_paren_label(s: str) -> str:
    """剥离 'tag(描述)' 中的 (描述) 部分,返回 tag"""
    for op in ("(", "(", "（"):
        idx = s.find(op)
        if idx >= 0:
            return s[:idx].strip()
    return s.strip()


def _split_top_commas(s: str) -> list:
    """按顶层逗号分隔,保持括号内的逗号 (支持半角/全角括号)"""
    args = []
    depth = 0
    start = 0
    for i, ch in enumerate(s):
        if ch in "([{（":
            depth += 1
        elif ch in ")]}）":
            depth -= 1
        elif ch == "," and depth == 0:
            args.append(s[start:i].strip())
            start = i + 1
    if start < len(s) or not s:
        args.append(s[start:].strip())
    return [a for a in args if a]


# ---------- 表达式 parser(递归下降, 支持中缀 + 嵌套) ----------

_TOKEN_RE = re.compile(r"""
    \s+
  | (?P<NUMBER>\d+\.\d+|\d+)
  | (?P<NODE>DPU\d{4}(?:\.\w+)+)
  | (?P<INST_PIN>\$[A-Za-z_]\w*\.[A-Za-z_]\w*)
  | (?P<VAR>\$[A-Za-z_]\w*)
  | (?P<FUNC>[A-Z][A-Z_0-9]*)(?=\s*[(（])
  | (?P<LPAREN>[(（])
  | (?P<RPAREN>[)）])
  | (?P<COMMA>[,，])
  | (?P<POW>\^|\*\*)
  | (?P<OP>[+\-*/])
""", re.VERBOSE)


def _tokenize(s: str):
    """切 token. 节点/变量后紧跟 `(...)` 视为描述, 整段跳过"""
    tokens = []
    pos = 0
    while pos < len(s):
        # 描述区: 上一个是 NODE/VAR, 当前是 ( 或 ( → 吞到匹配的 )
        if tokens and tokens[-1][0] in ("NODE", "VAR") \
                and pos < len(s) and s[pos] in "(（":
            depth = 1
            end = pos + 1
            while end < len(s) and depth > 0:
                if s[end] in "(（": depth += 1
                elif s[end] in ")）": depth -= 1
                end += 1
            if depth == 0:
                pos = end
                continue
            # 括号不闭合 → fall through, 后续会按错处理
        m = _TOKEN_RE.match(s, pos)
        if not m:
            raise ParseError(f"无法解析 {s[pos:pos+12]!r}")
        pos = m.end()
        d = m.groupdict()
        for k, v in d.items():
            if v is not None:
                tokens.append((k, v))
                break
        # 全是 None 表示空白, 跳过
    return tokens


def _parse_expr(tokens, pos):
    """expr := term (('+'|'-') term)*"""
    pos, left = _parse_term(tokens, pos)
    while pos < len(tokens) and tokens[pos][0] == "OP" and tokens[pos][1] in "+-":
        op = tokens[pos][1]
        pos += 1
        pos, right = _parse_term(tokens, pos)
        left = ("ADD" if op == "+" else "SUB", [left, right])
    return pos, left


def _parse_term(tokens, pos):
    """term := factor (('*'|'/') factor)*"""
    pos, left = _parse_factor(tokens, pos)
    while pos < len(tokens) and tokens[pos][0] == "OP" and tokens[pos][1] in "*/":
        op = tokens[pos][1]
        pos += 1
        pos, right = _parse_factor(tokens, pos)
        left = ("MUL" if op == "*" else "DIV", [left, right])
    return pos, left


def _parse_factor(tokens, pos):
    """factor := unary ('^' factor)?   右结合"""
    pos, left = _parse_unary(tokens, pos)
    if pos < len(tokens) and tokens[pos][0] == "POW":
        pos += 1
        pos, right = _parse_factor(tokens, pos)
        left = ("POW", [left, right])
    return pos, left


def _parse_unary(tokens, pos):
    """unary := '-' unary | primary"""
    if pos < len(tokens) and tokens[pos][0] == "OP" and tokens[pos][1] == "-":
        pos += 1
        pos, inner = _parse_unary(tokens, pos)
        if isinstance(inner, (int, float)):
            return pos, -float(inner)
        return pos, ("SUB", [0.0, inner])
    if pos < len(tokens) and tokens[pos][0] == "OP" and tokens[pos][1] == "+":
        pos += 1
        return _parse_unary(tokens, pos)
    return _parse_primary(tokens, pos)


def _parse_primary(tokens, pos):
    """primary := NUMBER | NODE | INST_PIN | VAR | FUNC '(' args ')' | '(' expr ')'"""
    if pos >= len(tokens):
        raise ParseError("表达式意外结束")
    tk, val = tokens[pos]
    if tk == "NUMBER":
        return pos + 1, float(val)
    if tk == "NODE":
        return pos + 1, short_to_full(val)
    if tk == "INST_PIN":
        # $YQ3.PST → ("INST_PIN", ["$YQ3.PST"]); args 是 list 兼容标准 (fname, args)
        # 形态, 让所有走 RHS 树的遍历器 (_collect / _node_refs / _walk 等) 看到
        # "$YQ3.PST" 这个 args 元素时按 "$" 开头跳过 — 否则三元 tuple + 字符串迭代
        # 会拆字符成 Y/Q/3 被误判 OPC 节点
        return pos + 1, ("INST_PIN", [val])
    if tk == "VAR":
        return pos + 1, val
    if tk == "FUNC":
        fname = val
        pos += 1
        if pos >= len(tokens) or tokens[pos][0] != "LPAREN":
            raise ParseError(f"{fname} 后缺少 '('")
        pos += 1
        args = []
        if pos < len(tokens) and tokens[pos][0] != "RPAREN":
            pos, a = _parse_expr(tokens, pos)
            args.append(a)
            while pos < len(tokens) and tokens[pos][0] == "COMMA":
                pos += 1
                pos, a = _parse_expr(tokens, pos)
                args.append(a)
        if pos >= len(tokens) or tokens[pos][0] != "RPAREN":
            raise ParseError(f"{fname} 缺少 ')'")
        pos += 1
        if fname not in FUNC_ARITY:
            raise ParseError(f"未知函数 {fname!r}(支持: {', '.join(SUPPORTED_FUNCS)})")
        expected = FUNC_ARITY[fname]
        if expected >= 0 and len(args) != expected:
            raise ParseError(f"{fname} 需要 {expected} 个参数, 实际 {len(args)}")
        # 变长: CHAR(x, x0,y0, ..., xN,yN) — 至少 5 参数 (x + 2 对 xy), 总数奇数
        if expected < 0:
            if fname == "CHAR" and (len(args) < 5 or len(args) % 2 == 0):
                raise ParseError(f"CHAR 至少 5 参数 (x, x0,y0, x1,y1), 总数奇数; 实际 {len(args)}")
        return pos, (fname, args)
    if tk == "LPAREN":
        pos += 1
        pos, expr = _parse_expr(tokens, pos)
        if pos >= len(tokens) or tokens[pos][0] != "RPAREN":
            raise ParseError("缺少右括号 ')'")
        return pos + 1, expr
    raise ParseError(f"意外 token: {tk} {val!r}")


def parse_rhs(rhs_raw: str):
    """解析右边为完整表达式。支持中缀运算符 + 函数嵌套 + 中间变量 + 节点描述。
    返回:
      - float                — 常数
      - str ('ns=0;s=...')   — OPC 节点
      - str ('$xxx')         — 中间变量
      - tuple (fname, [args]) — 函数调用 / 运算符(args 可嵌套)
    """
    tokens = _tokenize(rhs_raw)
    if not tokens:
        raise ParseError("右边为空")
    pos, result = _parse_expr(tokens, 0)
    if pos < len(tokens):
        leftover = tokens[pos]
        raise ParseError(f"表达式末尾多余 token: {leftover[1]!r}")
    return result


_DESC_LABEL_PREFIX_RE = re.compile(r"(?:DPU\d{4}(?:\.\w+)+|\$[A-Za-z_]\w*)$")


def _is_desc_label_paren(raw: str, pos: int) -> bool:
    """判断当前位置的括号是否是节点/变量描述括号, 而不是表达式括号。"""
    return bool(_DESC_LABEL_PREFIX_RE.search(raw[:pos]))


def _skip_desc_label(raw: str, pos: int) -> int:
    """跳过 DPU...(...) / $var(...) 描述括号; 未闭合时跳到行尾。"""
    depth = 1
    i = pos + 1
    while i < len(raw) and depth > 0:
        ch = raw[i]
        if ch in "(（":
            depth += 1
        elif ch in ")）":
            depth -= 1
        i += 1
    return i if depth == 0 else len(raw)


def _paren_depth_after_physical_line(raw: str, depth: int) -> int:
    """统计真实表达式括号深度, 忽略节点/变量描述括号。"""
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "#" and depth == 0 and (i == 0 or raw[i - 1].isspace()):
            break
        if ch in "(（":
            if _is_desc_label_paren(raw, i):
                i = _skip_desc_label(raw, i)
                continue
            depth += 1
        elif ch in ")）":
            depth = max(0, depth - 1)
        i += 1
    return depth


def iter_logical_lines(text: str):
    """把可跨行的函数/表达式合并成逻辑行, 返回 (起始行号, 文本)。"""
    buf = []
    start_ln = None
    depth = 0
    for ln_no, raw in enumerate(text.splitlines(), 1):
        if start_ln is None and not raw.strip():
            continue
        if raw.lstrip().startswith("#"):
            continue
        if start_ln is None:
            start_ln = ln_no
        buf.append(raw)
        depth = _paren_depth_after_physical_line(raw, depth)
        if depth == 0:
            yield start_ln, "\n".join(buf)
            buf = []
            start_ln = None
    if buf:
        yield start_ln, "\n".join(buf)


def parse_script(text: str, include_dirs=None) -> List[Tuple[str, Union[str, float]]]:
    """解析脚本: 先展开设备模板 (DEFINE/USE/INCLUDE, 见 macro.py), 再逐逻辑行解析.
    报错行号指回主脚本 (模板展开行附带出处说明).
    include_dirs: INCLUDE 搜索目录, 缺省 = 当前工程目录 + config/dsl_lib/
    """
    expanded, origins = expand(text, include_dirs)
    try:
        return _parse_expanded(expanded)
    except ParseError as e:
        raise ParseError(_remap_line(str(e), origins)) from None


def _remap_line(msg: str, origins) -> str:
    """'第 N 行...' (展开后行号) -> 主脚本行号 + 出处"""
    m = re.match(r"第 (\d+) 行", msg)
    if not m:
        return msg
    n = int(m.group(1))
    if 1 <= n <= len(origins):
        return describe(origins[n - 1]) + msg[m.end():]
    return msg


# viewer 编辑器逐行标错时把 "第 1 行..." 前缀去掉 (单个逻辑行解析时行号恒为 1)
_SINGLE_LINE_PREFIXES = (("第 1 行格式错", "格式错"), ("第 1 行左/右不能为空", "左/右不能为空"),
                         ("第 1 行左边无效", "左边无效"), ("第 1 行右边无效", "右边无效"))


def check_script(text: str, include_dirs=None) -> list:
    """编辑器用: 逐逻辑行检查, 返回全部错误 [{line, msg}] (line = 主脚本行号), 不在第一个错误处停."""
    try:
        expanded, origins = expand(text, include_dirs)
    except ParseError as e:
        m = re.match(r"第 (\d+) 行\s*(.*)", str(e), re.S)
        if m:
            return [{"line": int(m.group(1)), "msg": m.group(2)}]
        return [{"line": 1, "msg": str(e)}]
    errors = []
    for ln, logical in iter_logical_lines(expanded):
        stripped = logical.strip()
        if not stripped or stripped.startswith("#"):
            continue
        origin = origins[ln - 1] if 1 <= ln <= len(origins) else None
        note = f" [{origin.note}]" if origin is not None and origin.note else ""
        line = origin.line if origin is not None else ln
        try:
            _parse_expanded(logical)
        except ParseError as e:
            msg = str(e)
            for old, new in _SINGLE_LINE_PREFIXES:
                msg = msg.replace(old, new)
            errors.append({"line": line, "msg": msg + note})
        except Exception as e:
            errors.append({"line": line, "msg": str(e) + note})
    return errors


def _parse_expanded(text: str) -> List[Tuple[str, Union[str, float]]]:
    """
    返回 [(lhs_full_node, rhs)]
        rhs: 字符串(另一个 OPC 节点) 或 float(常数)

    支持的语法:
        DPU3013.AI010502 = DPU3013.AQ010101
        DPU3013.AI010502(启动系统暖管反馈) = DPU3013.AQ010101(启动系统暖管指令)
        DPU3013.AI010502 = 50
        # 注释

    抛 ParseError(行号, 内容, 原因)
    """
    result = []
    for ln_no, raw in iter_logical_lines(text):
        # 行首注释 — 整行跳过
        if raw.lstrip().startswith("#"):
            continue
        # 行尾注释 — # 必须 (1) 在括号外 (2) 前面是空白或行首
        # 防误切描述括号里的 # (如 'tag(#3机)' 或 'tag(A空预器#2)')
        cut = -1
        depth = 0
        for i, ch in enumerate(raw):
            if ch in "([（":
                depth += 1
            elif ch in ")]）":
                depth = max(0, depth - 1)
            elif ch == "#" and depth == 0:
                if i == 0 or raw[i-1].isspace():
                    cut = i; break
        # Fallback: 描述里括号未闭合(NT6000 截断) → 从右找 ' #'
        if cut < 0 and depth > 0:
            for i in range(len(raw) - 1, 0, -1):
                if raw[i] == "#" and raw[i-1].isspace():
                    cut = i; break
        stripped = (raw[:cut] if cut >= 0 else raw).strip()
        if not stripped:
            continue
        if "=" not in stripped:
            raise ParseError(
                f"第 {ln_no} 行格式错(应为 '左 = 右'): {raw!r}"
            )
        lhs_raw, rhs_raw = stripped.split("=", 1)
        if not lhs_raw.strip() or not rhs_raw.strip():
            raise ParseError(f"第 {ln_no} 行左/右不能为空: {raw!r}")
        # 右边: 数字 / OPC 节点 / 函数 / 表达式
        try:
            rhs_val = parse_rhs(rhs_raw)
        except (ValueError, ParseError) as e:
            raise ParseError(f"第 {ln_no} 行右边无效: {e}")
        # 左边: 支持逗号分隔多目标 (A, B, C = expr 一次写 3 对)
        # 描述括号里的逗号不切 — _split_top_commas 已尊重括号深度
        lhs_parts = _split_top_commas(lhs_raw)
        for lhs_part in lhs_parts:
            try:
                lhs_full = short_to_full(_strip_paren_label(lhs_part))
            except ValueError as e:
                raise ParseError(f"第 {ln_no} 行左边无效: {e}")
            result.append((lhs_full, rhs_val))
    return result
