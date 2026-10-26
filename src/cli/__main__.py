# -*- coding: utf-8 -*-
"""使 `py -3.12 -m src.cli ...` 可执行"""
from .main import main

if __name__ == "__main__":
    raise SystemExit(main())
