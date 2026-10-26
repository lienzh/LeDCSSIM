# -*- coding: utf-8 -*-
"""设备模板 DEFINE / USE / INCLUDE"""
import pytest

from src.dsl import ParseError, check_script, expand_templates, parse_script, var_reference_issues

MILL = (
    "DEFINE MILL(X, DPU)\n"
    "$Mill_{X}_Run = RS({DPU}.DQ060613, {DPU}.DQ060614)  # 启/停\n"
    "{DPU}.DI060301 = $Mill_{X}_Run\n"
    "END\n"
)


def test_use_expands_to_same_pairs_as_handwritten():
    tpl = parse_script(MILL + "USE MILL(A, DPU3002)\nUSE MILL(B, DPU3003)\n")
    hand = parse_script(
        "$Mill_A_Run = RS(DPU3002.DQ060613, DPU3002.DQ060614)\n"
        "DPU3002.DI060301 = $Mill_A_Run\n"
        "$Mill_B_Run = RS(DPU3003.DQ060613, DPU3003.DQ060614)\n"
        "DPU3003.DI060301 = $Mill_B_Run\n")
    assert tpl == hand


def test_template_may_be_used_before_defined_and_nested():
    text = ("USE PAIR(A, DPU3002)\n"
            "DEFINE PAIR(X, DPU)\nUSE MILL({X}, {DPU})\nEND\n" + MILL)
    assert [l for l, _ in parse_script(text)] == ["$Mill_A_Run", "ns=0;s=DPU3002.HW.DI060301.PV"]


def test_no_macros_is_identity():
    text = "DPU3001.AI010101 = DPU3001.AQ010101\n# x\n$v = 1\n"
    out, origins = expand_templates(text)
    assert out == text and [o.line for o in origins] == [1, 2, 3]


def test_error_inside_template_points_to_use_line():
    text = "DEFINE BAD(X)\n$v_{X} = LIMIT(1, 2)\nEND\n\nUSE BAD(A)\n"
    with pytest.raises(ParseError) as e:
        parse_script(text)
    assert str(e.value).startswith("第 5 行") and "USE BAD(A)" in str(e.value)
    errs = check_script(text)
    assert [x["line"] for x in errs] == [5] and "LIMIT" in errs[0]["msg"]


@pytest.mark.parametrize("text,needle", [
    ("USE NOPE(A)\n", "未定义的模板"),
    (MILL + "USE MILL(A)\n", "需要 2 个参数"),
    ("DEFINE M(X)\n$a_{X} = 1\n", "缺少 END"),
    ("END\n", "多余的 END"),
    ("DEFINE M(X)\n$a_{Y} = 1\nEND\nUSE M(A)\n", "占位符没有被替换"),
    (MILL + "USE MILL(A, DPU3002+1)\n", "实参非法"),
])
def test_template_errors(text, needle):
    with pytest.raises(ParseError) as e:
        parse_script(text)
    assert needle in str(e.value)


def test_include_searches_dirs_and_includes_once(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "mill.dsl").write_text(MILL, encoding="utf-8")
    text = "INCLUDE mill.dsl\nINCLUDE mill.dsl\nUSE MILL(A, DPU3002)\n"
    pairs = parse_script(text, include_dirs=[tmp_path / "nope", lib])
    assert len(pairs) == 2
    with pytest.raises(ParseError) as e:
        parse_script("INCLUDE ../x.dsl\n", include_dirs=[lib])
    assert "相对路径" in str(e.value)


def test_forward_ref_inside_template_reported_at_use_line():
    text = ("DEFINE T(X)\n"
            "DPU3001.AI01010{X} = $late_{X}\n"
            "$late_{X} = DPU3001.AQ010101\n"
            "END\n"
            "USE T(1)\n")
    issues = var_reference_issues(text)
    assert [(i["line"], i["var"], i["kind"]) for i in issues] == [(5, "$late_1", "forward")]


def test_validate_api_accepts_template_script():
    from src.viewer.app import app

    r = app.test_client().post("/api/script/validate", json={"content": MILL + "USE MILL(A, DPU3002)\n"})
    assert r.status_code == 200 and r.get_json()["errors"] == []
