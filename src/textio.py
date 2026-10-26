# -*- coding: utf-8 -*-
"""工程点表 CSV 的文本读取 — 唯一解码口径

项目内 io/raw|filtered|simple/*.csv 按规范应为 UTF-8 (CLAUDE.md 8.3b), 但历史文件有 GBK.
所有读点表的地方都走这里: 先按 UTF-8 (可带 BOM) 严格解码, 失败再按 GBK.
这样文件转成 UTF-8 前后读取结果一致, 不会因编码切换让描述变乱码、"备用"等关键词失效.
(NT6000 工程目录里带二进制签名头的 tag.csv 由 prep.io_table_manager 单独处理.)
"""
from pathlib import Path
from typing import Union


def decode_table_bytes(data: bytes) -> str:
    """点表字节 -> 文本: UTF-8(含 BOM) 优先, 否则 GBK"""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gbk", errors="replace")


def read_table_text(path: Union[str, Path]) -> str:
    return decode_table_bytes(Path(path).read_bytes())
