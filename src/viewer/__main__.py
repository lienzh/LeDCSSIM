# -*- coding: utf-8 -*-
"""`py -3.12 -m src.viewer` — 启动 viewer (默认 http://127.0.0.1:5002/script)"""
import argparse
import sys

from . import app as viewer_app
from .app import run


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="src.viewer",
                                description="LeDCSSIM viewer — DSL 脚本编辑 + OPC 实时桥接")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=5002)
    # 旧 YAML 看板参数已废弃; 仍接受, 兼容老启动命令和 UI 热重启透传的旧参数
    for old in ("--models", "--connections", "--tagmap", "--csv"):
        p.add_argument(old, default=None, help=argparse.SUPPRESS)
    args = p.parse_args(argv)
    # 把用户原始参数存进 app 模块, /api/viewer/restart 重启时原样传给新进程
    viewer_app._ORIGINAL_ARGV = list(sys.argv[1:])
    run(host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
