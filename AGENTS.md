# AGENTS.md

本仓库的工作规则以 **`CLAUDE.md`** 为唯一事实源(与 Claude Code 共用一份),开始任何任务前先完整阅读 `CLAUDE.md`;架构说明见 `docs/ARCHITECTURE.md`。不要在本文件里复制规则正文 — 两份副本会漂移。

最关键的红线摘录(细节与例外以 CLAUDE.md 为准):

- Python 3.12(`py -3.12`),禁止 3.14;viewer 端口 5002,不要用 5000。
- 不恢复画布/组态编辑器路线;不主动设计故障注入、运行控制、工况库等未要求功能;涉及 ≥ 2 个文件先列改动清单给用户过目。
- OPC:AI/DI 直接写 PV;DI 写类型 Boolean/Float 双向 fallback + 可逆缓存不可退化;PV 读取 `raise_on_bad_status=False`;批量读写。
- NT6000 `tag.csv` 第 1 行二进制签名头必须保留;写回时 project/temp/target 三份同步并先备份;项目内 `io/*` CSV 不带签名头。
- 分层依赖只能向下(`tests/test_architecture.py`):`src/dsl` 纯计算,不碰 OPC / Flask / runtime。
