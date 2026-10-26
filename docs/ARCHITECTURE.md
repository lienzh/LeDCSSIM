# LeDCSSIM 架构说明

> 2026-10-26 架构重构后的现状。本文是架构的唯一说明; CLAUDE.md / 交接文档只做摘要并指向这里。

## 1. 一句话

DSL 赋值脚本在 Python 侧充当"被控对象": 每周期从 NTVDPU 读回控制指令, 按脚本算出设备反馈与过程量, 再写回 DCS, 形成闭环。平台只面向科远 NT6000; 换项目 = 新建工程目录, 平台代码不动。

## 2. 分层与依赖

```
   viewer (Flask :5002)          cli (python -m src.cli)
          │                            │
          ├──────────────┬─────────────┘
          ▼              ▼
        prep          runtime ──────────► opc_client (唯一 OPC 入口)
   (工程准备)     (运行态/循环/工作流)
          │              │
          │              ▼
          │             dsl  (解析 / 函数表 / 求值 / 校验, 纯计算)
          │              │
          └──────┬───────┘
                 ▼
              models  (工艺模型 + 工厂注册表)

   project.py — 工程目录唯一真相源, 各层都可用
```

依赖只能向下, 由红线测试锁定 (`tests/test_architecture.py`、`tests/test_models_isolation.py`):

| 包 | 不得依赖 |
|---|---|
| `src/models` | viewer / runtime / dsl / prep / opc_client / flask / asyncua |
| `src/dsl` | viewer / runtime / prep / opc_client / cli / flask / asyncua |
| `src/runtime` | viewer / prep / cli / flask |
| `src/prep` | viewer / runtime / cli / flask / asyncua |

## 3. 目录

```text
src/
  dsl/          DSL 核心 (纯计算)
    syntax.py      短码 <-> OPC 节点 (DPU3013.AI010502 <-> ns=0;s=DPU3013.HW.AI010502.PV)
    macro.py       设备模板 DEFINE / USE / INCLUDE, 解析前的文本展开 (行号映射回主脚本)
    parser.py      脚本文本 -> [(lhs, rhs_ast)], 支持中缀/嵌套/多目标/跨行; check_script 供编辑器逐行标错
    functions.py   统一函数表: 内置函数 (BUILTINS) + 模型工厂, 解析/求值/前端共用
    evaluator.py   eval_rhs + 有状态函数 (RS/LAG/模型实例) + EvalState
    validate.py    结合工程点表的结构性诊断 + $var 前向引用/未定义检查 (不连 OPC)
  runtime/      运行时服务 (viewer 与 CLI 共用)
    state.py       运行态单例 RuntimeState (继承 EvalState)
    engine.py      OPC 主循环 读->算->写, 启停, 在线下装, 状态/诊断; evaluate_cycle
    workflow.py    上载 (锚定 DCS 现状) / 预演 (干算一周期) / 状态清理
    snapshot.py    状态镜像保存/恢复/历史
    endpoint.py    OPC 端点 (本地/VM) + HELLO/ACK 探活
    events.py      事件时间线 + 日志环形缓冲
    offline.py     离线运行 (不连 OPC)
    recorder.py    数据记录 -> CSV
  models/       ccs_usc_otbt.py (CCS 模型) / steam.py (IAPWS-IF97) / dsl_registry.py (工厂注册表)
  opc_client/   client.py — asyncua 封装, NTVDPU 读写怪行为兜底 (CLAUDE.md 第 8 节)
  prep/         工程准备
    io_pairing.py        KKS 配对 (AQ<->AI / DQ<->DI)
    io_table_manager.py  工程点表增删, 同步写回 NT6000 project/temp/target 三份 tag.csv
    gen/                 点表 + drivers 规则 -> 脚本草稿 (generator/rules/gateway/manual)
  viewer/       app.py (路由) + templates/script.html + static/script.{js,css}
  cli/          main.py — run (离线/在线) / verify
  project.py · project_wizard.py · textio.py (点表 CSV 解码: UTF-8 优先, 否则 GBK)
config/   ccs_models/ (模型参数 preset) · drivers/ (生成规则 + kks.yaml 默认) · dsl_lib/ (平台设备模板库)
          active_project.yaml (本地)
projects/<name>/  project.yaml · script.txt · opc_endpoints.yaml · model_overrides.yaml
                  drivers/ (含可选 kks.yaml) · io/{raw,filtered,simple} · state/ · script_backups/ · generated/
                  project.yaml 可选 nt6000_home / nt6000_project / nt6000_network (点表写回定位)
tools/    create_project.py · create_ccs_preset.py
```

## 4. 三条数据流

1. **运行闭环** (`runtime/engine.py`, 默认 1 s 一周期)
   读: 批量读脚本 RHS 引用的全部节点 → 算: `evaluate_cycle` 按脚本行顺序逐对求值, `$var` 同周期可被后续行引用 → 写: 只写与 DCS 现值不同的 LHS → 判定: 连续 5 周期不一致才报"写后未生效"; 连续 10 周期整批读失败自动重连。
2. **运行前工作流** (`runtime/workflow.py`、`snapshot.py`)
   上载: 读 DCS 现状, 把 LAG/RS/模型状态锚定上去, 第 1 周期写出 = 现状 (无扰)。预演: 用 `EvalState` 拷贝干算一周期, 报告算出值与 DCS 现值的差。镜像: RS/LAG/$var 存盘与恢复。在线下装: 保存脚本时原子替换 pairs, 循环不停。
3. **工程准备** (`prep/`)
   `create_project` 建工程 → 点表 `io/raw → filtered → simple` → 生成脚本草稿 → viewer 里增减 OPC 点 (同步 NT6000 三份 `tag.csv`)。

在线循环与离线运行 (`cli run`) 共用 `evaluate_cycle`, 两条路径语义一致。

## 5. 关键约定

- **设备模板**: 多台同类设备的模型写成模板 (`config/dsl_lib/*.dsl`, 工程特有的放工程目录), 工程脚本 `INCLUDE` + `USE 名(实参)`; 模板只引用 `$` 变量, 接口 (点号) 在工程脚本绑定。展开是纯文本处理, 求值/运行时不感知; 报错行号指回主脚本。查看展开: `py -3.12 -m src.cli expand -n`。
- **KKS 规则按工程配置**: `drivers/kks.yaml` (工程 > `config/drivers/` > 内置默认) 定义设备根正则、分组长度、指令→反馈信号码对; 默认即 YQ3 规则。
- **函数表单一来源**: `dsl/functions.py` 的 `BUILTINS` + `models/dsl_registry.py` 的 `MODEL_FACTORIES`。解析校验、求值、编辑器高亮/函数清单都从这里取 (页面经 `script.html` 注入 `DSL_FUNCS`)。
- **有状态函数的状态键** = 函数名 + 参数表达式: `("RS", args)`、`("LAG", args)`、`(工厂名, args)`; `RS_NOT` 与同参数 `RS` 共用一个锁存; 同一 LAG / 模型实例每周期只推进一次 (多目标行、多处引用都不会加速)。
- **运行态单例**: `runtime.state.get_state()`; 切工程 `reset_state()` 整体重建, A 工程状态不带进 B 工程。
- **单行异常隔离**: 某行求值抛异常 (如 `0 ^ -1`、模型 `step()` 报错) 只跳过该行, 原因记入 skip 统计 (诊断面板可见), 其它行照常写。
- **OPC 只经 `opc_client`**: 硬约束见 CLAUDE.md 第 8、10.1 节 (AI/DI 直接写 PV、DI 写类型双向 fallback、`raise_on_bad_status=False`)。

## 6. 常见改动去哪

| 需求 | 位置 |
|---|---|
| 加 DSL 内置函数 | `src/dsl/functions.py` 的 `BUILTINS` 加一条 (纯函数给 `impl`; 有状态的在 `evaluator.eval_rhs` 加分支)。编辑器高亮/清单自动更新; F1 帮助正文在 `templates/script.html` 手写 |
| 加模型 / 容量 preset | `src/models/` 写类 + `dsl_registry.MODEL_FACTORIES` 注册 + `config/ccs_models/*.yaml` |
| 改语法 / 解析 | `src/dsl/parser.py` (地址规则在 `syntax.py`) |
| 改运行循环 / 读写策略 | `src/runtime/engine.py` |
| 改上载 / 预演 | `src/runtime/workflow.py` |
| 改 OPC 读写 | `src/opc_client/client.py` |
| 加/改设备模板 | `config/dsl_lib/*.dsl` (平台) 或工程目录 (工程特有); 改后 `cli expand` 核对展开 |
| 改脚本生成规则 / KKS 规则 | `config/drivers/` 或 `projects/<工程>/drivers/` (vocab / devices / kks.yaml) + `src/prep/gen/` |
| 改点表增删 | `src/prep/io_table_manager.py` |
| 改页面 | `src/viewer/templates/script.html` + `static/script.{js,css}`; API 在 `src/viewer/app.py` |
| 工程路径 / 激活工程 | `src/project.py` |

## 7. 验证

```powershell
py -3.12 -m pytest tests/ -q                  # 全量测试 (含架构红线、生成器金标准)
py -3.12 -m src.cli run --duration 60          # 离线跑当前工程脚本, 看自洽 / 跳过项
py -3.12 -m src.cli verify                     # 联机: 读通脚本引用的全部 OPC 节点
```

## 8. 待决事项与处理记录

1. ~~**同一 LAG 在一个周期内被推进多次**~~ — **2026-10-26 已修复** (每个 LAG 每周期只推进一次)。原问题: 状态键按参数表达式, 而一行多目标 `A, B = LAG(x, 60)` 对每个目标各求值一次, 共用的 LAG 状态被推进 2~3 次。YQ3 命中 7 处: 6 台磨出口温度 `LAG($Tss_X, 60)` (实际时间常数约 30 s, D 磨 3 个目标约 20 s); 分离器温度 `LAG($T_sep, 120)` 写 4 个 TC 点 (实际约 30 s, 该量参与水煤比校正)。实测 0→100 阶跃: 两目标 LAG(60) 在 60 s 时到 86.5, 单目标约 63。同一 LAG 的几个目标点在暂态时数值也不同。可选修法: 多目标行只求值一次再分发; 或状态键改为"调用位置"。
2. **求值顺序 = 行顺序, 前向引用静默滞后** — 2026-10-26 已加诊断 (编辑器标黄 + 工程诊断列出), 求值顺序未改。`$var` 在定义行之前被引用时, 首周期该行跳过, 之后读到的是上一周期值。YQ3 有 20 处 (如 DPU3052 若干 AI 引用后面才定义的 `$SIM_PT`)。可选: 诊断里提示前向引用, 或按依赖拓扑排序求值。
3. **点表编码口径不一** — 2026-10-26 读取口径已统一 (`src/textio.py`, UTF-8 优先否则 GBK), 文件本身未转码, 现在可放心转 UTF-8。原问题: LH3 `io/raw` 为 UTF-8, `io/filtered`/`io/simple` 为 GBK; `prep/io_pairing.load_points`、生成器、诊断按 GBK 读, `io_table_manager` 自动识别。按文档统一转 UTF-8 前, 需先把读取口径统一。
4. ~~**LH3 脚本第 355 行**~~ — **2026-10-26 已修复** (B~F 补 `*1000`, 现已并入模板 COAL_MILL; 工程单位待现场确认)。原问题: `$Mill_A_PAFlow = ... ^ 2*1000`, B~F 磨无 `*1000`, 疑似调试遗留。
5. ~~**一行异常作废整个周期**~~ — **2026-10-26 已修复** (单行异常只跳过该行)。原问题: 如某行出现 `0 ^ -1`、模型 `step()` 抛错, 本周期所有点都不写 (旧实现即如此), 与 CLAUDE.md 10.1 "单点异常不中断整个循环" 原则不符。可选修法: `evaluate_cycle` 逐行捕获, 记入 skip 及原因, 其余行照常写。

## 9. 重构中唯一有意的求值差异 (2026-10-26)

`SEL(cond, a, b)` 不再强制前两个参数可转数值。旧实现对其后所有函数统一预先 `float(vals[0]), float(vals[1])`, `SEL` 的条件或第一分支若为模型实例/字符串会抛错并中止整个周期; 现在只影响该行 (例如把字符串写给 AI 点时由 OPC 写入失败统计报出)。其余求值经 14000 组随机表达式差分比对, 与旧实现一致。
6. **OPC 读写不是真批量**。`OPCClient.read_values / write_values` 每批 100/50 点并发逐点请求, 不是一次 Read/Write 服务调用。周期 1 s、点数几百时够用; 点数上千或 dt=0.2 时会先卡在这里。建议改为每批一次 `read_attributes` / Write 请求, 按每点 StatusCode 判断, `BadTypeMismatch` 的点再走双向 fallback。涉及 NTVDPU 硬约束, 需在真实 NTVDPU 上验证后再合入, 未改。
