# -*- coding: utf-8 -*-
"""viewer — 本地 Web 界面 (Flask, 端口 5002; 不用 5000, 见 CLAUDE.md)

/script 页面: DSL 脚本编辑 + OPC 实时桥接 (运行 / 上载 / 预演 / 镜像 / 工程切换 / 点表增减).
本包只做 HTTP 与页面; 业务逻辑在 src.dsl / src.runtime / src.prep.
"""
