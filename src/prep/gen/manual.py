# -*- coding: utf-8 -*-
"""手工模型接口段: 自动生成脚本时保留由 marker 包住的手写段"""
from typing import List


MANUAL_MODEL_BEGIN = "# BEGIN MANUAL MODEL INTERFACE"
MANUAL_MODEL_END = "# END MANUAL MODEL INTERFACE"


def extract_manual_model_blocks(text: str) -> List[str]:
    """提取由 marker 包住的手工模型接口段。"""
    blocks = []
    pos = 0
    while True:
        start = text.find(MANUAL_MODEL_BEGIN, pos)
        if start < 0:
            break
        end = text.find(MANUAL_MODEL_END, start)
        if end < 0:
            break
        end += len(MANUAL_MODEL_END)
        while end < len(text) and text[end] in "\r\n":
            end += 1
        blocks.append(text[start:end].rstrip())
        pos = end
    return blocks


def merge_manual_model_blocks(generated: str, current: str) -> str:
    """自动生成脚本后, 保留当前脚本中的手工模型接口段。"""
    blocks = extract_manual_model_blocks(current or "")
    if not blocks:
        return generated
    body = generated.rstrip()
    for block in blocks:
        if block not in body:
            body += "\n\n" + block
    return body + "\n"
