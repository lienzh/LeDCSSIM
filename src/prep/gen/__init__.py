# -*- coding: utf-8 -*-
"""脚本生成器 — 规则驱动 (drivers/*.yaml). 入口 generate(project_paths)."""
from .manual import (
    MANUAL_MODEL_BEGIN, MANUAL_MODEL_END,
    extract_manual_model_blocks, merge_manual_model_blocks,
)


def generate(project_paths=None):
    from .generator import generate as _generate
    return _generate(project_paths)


__all__ = [
    "generate",
    "MANUAL_MODEL_BEGIN", "MANUAL_MODEL_END",
    "extract_manual_model_blocks", "merge_manual_model_blocks",
]
