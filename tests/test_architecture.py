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


def test_line_exception_only_skips_that_line():
    """单行求值异常 (0 ** -1) 只跳过该行并记原因, 其它行照常算, 周期不作废"""
    from src.dsl import parse_script, short_to_full
    from src.runtime.offline import run_offline

    pairs = parse_script(
        "DPU3001.AI010101 = DPU3001.AQ010101 ^ -1\n"
        "DPU3001.AI010102 = DPU3001.AQ010101 + 1\n"
    )
    s = run_offline(pairs, cycles=3, dt=1.0)          # 输入缺省 0 -> 第一行 ZeroDivisionError
    bad, good = short_to_full("DPU3001.AI010101"), short_to_full("DPU3001.AI010102")
    assert s.cycle_count == 3 and not s.last_error
    assert s.last_values[good] == 1.0
    assert s.skip_count[bad] == 3
    assert "求值异常" in s.skip_cause[bad]


def test_shared_lag_steps_once_per_cycle():
    """一行多目标 / 多处引用同一 LAG: 每周期只推进一次, 与单目标 LAG 输出一致"""
    from src.dsl import parse_script, short_to_full
    from src.runtime.engine import evaluate_cycle
    from src.runtime.state import RuntimeState

    full = short_to_full
    pairs = parse_script(
        "DPU3001.AI010101, DPU3001.AI010102 = LAG(DPU3001.AQ010101, 60)\n"
        "DPU3001.AI010103 = LAG(DPU3001.AQ010101, 60)\n"
        "DPU3001.AI010104 = LAG(DPU3001.AQ010102, 60)\n"
    )
    s = RuntimeState()
    vb = {full("DPU3001.AQ010101"): 0.0, full("DPU3001.AQ010102"): 0.0}
    evaluate_cycle(pairs, vb, s, 1.0)                 # 0 稳态起步
    vb = {full("DPU3001.AQ010101"): 100.0, full("DPU3001.AQ010102"): 100.0}
    for _ in range(60):
        s.cycle_count += 1
        evaluate_cycle(pairs, vb, s, 1.0)
    ref = s.last_values[full("DPU3001.AI010104")]     # 独立单目标 LAG 作参照
    assert abs(ref - 100 * (1 - (59 / 60) ** 60)) < 1e-9
    for p in ("DPU3001.AI010101", "DPU3001.AI010102", "DPU3001.AI010103"):
        assert abs(s.last_values[full(p)] - ref) < 1e-9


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


def test_table_reader_accepts_utf8_and_gbk(tmp_path):
    """点表读取口径统一: 同一内容 UTF-8 / GBK 两种编码读出一致 (load_points 依赖它识别"备用"等关键词)"""
    from src.prep.io_pairing import load_points

    body = "#VERSION,1\n~索引,测点名称,描述,设计编号,数据类型\n1,HW.AI010101.PV,A磨一次风量,30HFE31CF101,FLOAT\n"
    (tmp_path / "u.csv").write_bytes(body.encode("utf-8"))
    (tmp_path / "g.csv").write_bytes(body.encode("gbk"))
    assert load_points(str(tmp_path / "u.csv")) == load_points(str(tmp_path / "g.csv"))
    assert load_points(str(tmp_path / "u.csv"))[0]["desc"] == "A磨一次风量"


def test_var_reference_issues_forward_and_undefined():
    from src.dsl import var_reference_issues

    text = ("DPU3001.AI010101 = $later + 1\n"
            "$later = DPU3001.AQ010101\n"
            "DPU3001.AI010102 = $nope\n"
            "$m = CCS_1000(1, 1, 1)\n"
            "DPU3001.AI010103 = $m.NE\n")
    got = {(i["line"], i["var"], i["kind"]) for i in var_reference_issues(text)}
    assert got == {(1, "$later", "forward"), (3, "$nope", "undefined")}
