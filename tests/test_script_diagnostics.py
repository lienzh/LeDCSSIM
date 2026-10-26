# -*- coding: utf-8 -*-
"""工程脚本诊断测试。"""
from pathlib import Path

import src.project as prj
from src import dsl
from src.prep.gen import manual
from src.runtime import engine


def _setup_project(tmp_path, monkeypatch):
    monkeypatch.setattr(prj, "PROJECTS_ROOT", tmp_path / "projects")
    monkeypatch.setattr(prj, "ACTIVE_PTR", tmp_path / "active.yaml")
    root = tmp_path / "projects" / "demo"
    io_dir = root / "io" / "simple"
    io_dir.mkdir(parents=True)
    (root / "project.yaml").write_text(
        "display: Demo\n"
        "model_factory: CCS_1000\n",
        encoding="utf-8",
    )
    (io_dir / "DPU3001_S.csv").write_bytes(
        (
            "#VERSION,1\n"
            "~索引,测点名称,描述\n"
            "1,HW.AI010101.PV,反馈\n"
            "2,HW.AQ010101.PV,指令\n"
            "3,HW.DI010101.PV,开反馈\n"
            "4,HW.DQ010101.PV,开指令\n"
        ).encode("gbk")
    )
    prj.set_active("demo")
    return prj.paths("demo")


def test_validate_project_script_detects_unsafe_lhs(tmp_path, monkeypatch):
    pp = _setup_project(tmp_path, monkeypatch)

    result = dsl.validate_project_script(
        "DPU3001.AQ010101 = 1\n"
        "DPU3001.AI010101 = DPU3001.AQ010101\n",
        project_paths=pp,
    )

    assert result["ok"] is False
    assert any(e["type"] == "unsafe_lhs_type" for e in result["errors"])
    assert result["summary"]["lhs_codes"]["AQ"] == 1


def test_validate_project_script_accepts_feedback_lhs_and_model_factory(tmp_path, monkeypatch):
    pp = _setup_project(tmp_path, monkeypatch)

    result = dsl.validate_project_script(
        "$m = CCS_1000(1, 1, 1)\n"
        "DPU3001.AI010101 = $m.NE\n"
        "DPU3001.DI010101 = DPU3001.DQ010101\n",
        project_paths=pp,
    )

    assert result["ok"] is True
    assert result["errors"] == []
    assert result["summary"]["used_factories"] == ["CCS_1000"]
    usage = result["summary"]["point_usage"]
    assert usage["AI"]["lhs"] == 1
    assert usage["DQ"]["rhs"] == 1
    assert usage["AQ"]["unused"] == 1


def test_validate_project_script_reports_missing_points(tmp_path, monkeypatch):
    pp = _setup_project(tmp_path, monkeypatch)

    result = dsl.validate_project_script(
        "DPU3001.AI999999 = DPU3001.AQ010101\n",
        project_paths=pp,
    )

    assert result["ok"] is False
    assert any(e["type"] == "missing_lhs_point" for e in result["errors"])


def test_parse_script_accepts_multiline_char():
    pairs = dsl.parse_script(
        "$Coal_tph = 217.1\n"
        "$BP_SteamRef_tph = CHAR($Coal_tph,\n"
        "  0, 0,\n"
        "  83, 1045,\n"
        "  132.3, 1118,\n"
        "  182.4, 1220,\n"
        "  217.1, 1270\n"
        ")\n"
        "$Dbp = LIMIT($BP_Open, 0, 1) * 0.30 * $BP_SteamRef_tph / 3.6\n"
    )

    assert len(pairs) == 3
    lhs, rhs = pairs[1]
    assert lhs == "$BP_SteamRef_tph"
    assert rhs[0] == "CHAR"
    assert len(rhs[1]) == 11


def test_script_validate_api_accepts_multiline_char():
    from src.viewer.app import app

    client = app.test_client()
    resp = client.post("/api/script/validate", json={
        "content": (
            "$Coal_tph = 217.1\n"
            "$BP_Open = 1\n"
            "$BP_SteamRef_tph = CHAR($Coal_tph,\n"
            "  0, 0,\n"
            "  83, 1045,\n"
            "  132.3, 1118,\n"
            "  182.4, 1220,\n"
            "  217.1, 1270\n"
            ")\n"
            "$Dbp = LIMIT($BP_Open, 0, 1) * 0.30 * $BP_SteamRef_tph / 3.6\n"
        ),
    })

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["errors"] == []
    assert data["count"] == 0


def test_merge_manual_model_blocks_preserves_marked_section():
    generated = "# 自动生成设备段\nDPU3001.AI010101 = DPU3001.AQ010101\n"
    current = (
        "# 旧设备段\n"
        f"{manual.MANUAL_MODEL_BEGIN}\n"
        "$m = CCS_1000(1, 1, 1)\n"
        "DPU3001.AI010101 = $m.NE\n"
        f"{manual.MANUAL_MODEL_END}\n"
    )

    merged = manual.merge_manual_model_blocks(generated, current)
    merged2 = manual.merge_manual_model_blocks(merged, current)

    assert "# 自动生成设备段" in merged
    assert "$m = CCS_1000" in merged
    assert merged.count(manual.MANUAL_MODEL_BEGIN) == 1
    assert merged2.count(manual.MANUAL_MODEL_BEGIN) == 1


def test_write_ineffective_tolerance_allows_small_analog_deviation():
    assert engine.write_effectively_equal(25.79, 25.76) is True
    assert engine.write_effectively_equal(25.79, 24.9) is False
    assert engine.write_effectively_equal(True, 0) is False
