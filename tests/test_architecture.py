# -*- coding: utf-8 -*-
"""架构红线 + 新入口冒烟

分层依赖 (只能向下):
    viewer / cli  ->  runtime  ->  dsl  ->  models
            \\-> prep -> models
dsl 是纯计算层: 不碰 OPC / Flask / runtime / viewer; runtime 不依赖 viewer / Flask.
架构再变也保留本测试 (与 test_models_isolation 同理).
"""
import re
from pathlib import Path

RULES = {
    "src/dsl": r"(src\.viewer|src\.runtime|src\.prep|src\.opc_client|src\.cli|flask|asyncua)",
    "src/runtime": r"(src\.viewer|src\.prep|src\.cli|flask)",
    "src/prep": r"(src\.viewer|src\.runtime|src\.cli|flask|asyncua)",
}


def test_layer_dependencies():
    for pkg, forbidden in RULES.items():
        pat = re.compile(r"^\s*(from|import)\s+" + forbidden, re.M)
        files = list(Path(pkg).rglob("*.py"))
        assert files, f"{pkg} 下应有模块"
        for py in files:
            m = pat.search(py.read_text(encoding="utf-8"))
            assert m is None, f"{py} 引用了禁止依赖: {m.group(0).strip()}"


def test_function_catalog_matches_parser_table():
    """函数表单一来源: 前端清单 == 解析器认可的函数, 顺序一致"""
    from src.dsl import FUNC_ARITY, function_catalog

    assert [f["name"] for f in function_catalog()] == list(FUNC_ARITY.keys())


def test_offline_run_echo_lag_rs():
    """离线运行与在线循环共用 evaluate_cycle: 直通 / LAG 跟踪初始化 / RS 锁存"""
    from src.dsl import parse_script, short_to_full
    from src.runtime.offline import run_offline

    pairs = parse_script(
        "DPU3001.AI010101 = DPU3001.AQ010101\n"
        "DPU3001.AI010102 = LAG(DPU3001.AQ010101, 10)\n"
        "DPU3001.DI010101 = RS(DPU3001.DQ010101, DPU3001.DQ010102)\n"
    )
    full = short_to_full
    s = run_offline(pairs, cycles=3, dt=1.0,
                    inputs={full("DPU3001.AQ010101"): 50.0, full("DPU3001.DQ010101"): True})
    assert s.cycle_count == 3
    assert s.last_values[full("DPU3001.AI010101")] == 50.0
    assert s.last_values[full("DPU3001.AI010102")] == 50.0   # 输入恒定 -> LAG 首周期即稳态
    assert s.last_values[full("DPU3001.DI010101")] is True
    assert not s.skip_count


def test_cli_parser():
    from src.cli.main import build_parser

    a = build_parser().parse_args(["run", "--duration", "5", "--dt", "0.5"])
    assert a.duration == 5 and a.dt == 0.5 and not a.online
    assert build_parser().parse_args(["verify"]).cmd == "verify"


def test_viewer_root_redirects_to_script():
    from src.viewer.app import app

    r = app.test_client().get("/")
    assert r.status_code == 302
    assert r.headers["Location"].endswith("/script")


def test_offline_cycle_exception_does_not_abort_run():
    """与在线循环一致: 某周期求值异常 (0 ** -1) 只作废该周期, 记 last_error, 不抛出"""
    from src.dsl import parse_script
    from src.runtime.offline import run_offline

    pairs = parse_script("DPU3001.AI010101 = DPU3001.AQ010101 ^ -1\n")
    s = run_offline(pairs, cycles=3, dt=1.0)          # 输入缺省 0 -> ZeroDivisionError
    assert s.cycle_count == 0
    assert "异常" in (s.last_error or "")


def test_online_on_cycle_callback_runs_in_loop_thread(monkeypatch):
    """CLI 在线记录: on_cycle 在循环线程里、每个完整周期后调用; viewer 不传则无影响"""
    import time

    from src.dsl import parse_script
    from src.runtime import engine, state

    class _FakeClient:
        def __init__(self, url):
            pass

        async def connect(self, retry_count=0, retry_interval=0.0):
            return None

        async def disconnect(self):
            return None

        async def read_values(self, nodes):
            return [5.0 for _ in nodes]

        async def write_values(self, values, variant_types=None):
            return {k: True for k in values}

    monkeypatch.setattr(engine, "OPCClient", _FakeClient)
    state.reset_state()
    rows = []
    pairs = parse_script("DPU3001.AI010101 = LAG(DPU3001.AQ010101, 10)\n$v = DPU3001.AQ010101 * 2\n")
    ok, _msg = engine.start(pairs, dt=0.02, opc_url="opc.tcp://fake:0",
                            on_cycle=lambda s: rows.append((s.cycle_count, dict(s.last_values))))
    assert ok
    try:
        deadline = time.time() + 3
        while len(rows) < 3 and time.time() < deadline:
            time.sleep(0.02)
    finally:
        engine.stop()
        state.reset_state()
    assert len(rows) >= 3
    assert [c for c, _ in rows[:3]] == [1, 2, 3]          # 每周期一次, 周期号连续
    assert all(len(v) == 2 for _, v in rows)              # 每行都是完整周期 (两个 LHS 都在)
