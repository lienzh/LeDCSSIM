# LeDCSSIM 项目交接说明

> 交接日期: 2026-07-03
> 仓库路径: `C:\Users\lienz\MyPlanet\ClaudeCode\LeDCSsim\LeDCSSIM`
> 当前交接基线: `main` 已合并 `BP` 分支
> 关键合入提交: `89023be 支持 YQ3 高旁并网模型`, merge commit `67ea19a 合并 BP 分支`

## 1. 项目现状

LeDCSSIM 是面向科远 NT6000 / NTVDPU 的 DCS 协调控制逻辑仿真验证项目。当前技术路线已经明确为:

```text
DSL 脚本 + viewer runtime + 工程目录 + OPC UA 闭环
```

不要再回到 Drawflow 画布、画布 JSON、SAMA 渲染器或图形组态编辑器路线。

当前主入口是 viewer 的 `/script` 页面。用户在页面中编辑 DSL 赋值脚本,runtime 周期性从 NTVDPU 读取 DCS 指令,计算阀门反馈、流量反馈或 CCS 模型输出,再通过 OPC UA 写回 DCS 工程点。

当前 MVP 仍以两个目标为核心:

1. 阀门指令回写: DCS 指令读入后直接 echo 成反馈。
2. 流量模拟: DCS 指令经过一阶惯性后写成流量反馈。

在此基础上,项目已经接入 YQ3 CCS 动态模型、工程模板、点表处理和脚本生成能力。

## 2. 本次合并内容

`BP` 已合并回 `main`。本次合入的实质改动:

- YQ3 脚本加入高旁阀反馈、并网信号和高旁流量计算。
- 新增 `CCS_660_BYPASS(uB, Dfw, ut, grid, Dbp)` DSL 模型工厂。
- 新增 `CcsUscOtbtBypass` 模型:
  - `Dbp` 高旁蒸汽流量只进入锅炉侧蒸汽总外流。
  - 高旁不进入汽机功率方程,不产生电功率。
  - `grid=0` 时对外 `NE=0`,内部热力状态仍连续积分。
- DSL parser 支持函数/表达式跨物理行,典型用途是多行 `CHAR(...)`。
- viewer 校验、语法高亮和 F1 帮助已同步 `CCS_660_BYPASS` 与多行表达式说明。
- 测试覆盖已补充到 CCS 模型、DSL 注册表、工程参数覆盖和脚本诊断。

本次合并前已跑过:

```powershell
git diff --check
py -3.12 -m pytest tests/test_ccs_model.py tests/test_dsl_registry.py tests/test_model_overrides.py tests/test_script_diagnostics.py -q
```

结果: `34 passed`。

## 3. 环境与启动

硬约束:

- Python 使用 3.12: `py -3.12`
- 不要用 Python 3.14,`asyncua` 不兼容。
- viewer 默认端口是 `5002`,不要改成 `5000`。
- 源码、配置、项目 CSV 统一 UTF-8。

安装依赖:

```powershell
py -3.12 -m pip install -r requirements.txt
```

启动 viewer:

```powershell
py -3.12 -m src.viewer
```

打开:

```text
http://127.0.0.1:5002/script
```

离线 CLI:

```powershell
py -3.12 -m src.cli run --duration 60
```

在线 CLI:

```powershell
py -3.12 -m src.cli run --online --duration 60
```

全量测试:

```powershell
py -3.12 -m pytest tests/ -q
```

## 4. 目录地图

```text
src/
  viewer/
    app.py              Flask API、/script 页面、前端帮助和交互
    runtime.py          DSL 解析/求值、OPC 循环、上载/预演、状态镜像
    io_table_manager.py 项目 CSV 与 NT6000 tag.csv 增删同步
    gen/                点表到 DSL 草稿的生成器
  models/
    basic.py            CON / DirectThrough / FirstOrder
    ccs_usc_otbt.py     CCS USC-OTBT 与高旁扩展模型
    dsl_registry.py     DSL 模型工厂注册表
    steam.py            水蒸汽物性辅助
  opc_client/
    client.py           asyncua 封装、NTVDPU DI 写入 fallback
  project.py            工程上下文唯一真相源
  engine/               YAML GraphRunner 骨架与 CLI 运行路径
  sim_engine/
    io_pairing_gen.py   KKS 配对算法,保留为正式工具
    recorder.py         数据记录器

projects/
  yq3/                  YQ3 660MW 工程,当前激活工程通常是它
  lh3/                  LH3 1000MW 工程
  _templates/           新工程模板,不参与工程切换

config/
  active_project.yaml   当前激活工程指针,本地文件
  ccs_models/           CCS 参数 preset
  drivers/              默认设备识别词表和白名单

tools/
  create_project.py
  mark_opc_communication.py
  generate_yaml_from_pairs.py
  verify_opc.py
```

`src/project.py` 是工程路径解析唯一真相源。不要在业务代码里硬编码 `projects/yq3`、`projects/lh3` 或某个本机 OPC URL。

## 5. 当前主流程

### 工程上下文

工程目录是 `projects/<name>/`。核心文件:

- `project.yaml`: 工程显示名、容量、点表目录和模型工厂等元数据。
- `script.txt`: `/script` 页面加载和保存的 DSL 脚本。
- `opc_endpoints.yaml`: 本机/VM OPC 端点,机器相关,不进 git。
- `state/`: runtime 状态镜像,机器相关,不进 git。
- `drivers/`: 可选工程级生成规则覆盖。
- `model_overrides.yaml`: 可选工程级模型参数覆盖。

### viewer 运行工作流

现场运行前建议固定使用:

1. 保存脚本。
2. 确认顶栏工程。
3. 确认 OPC 端点是本地还是 VM。
4. 点“上载”,把 LAG / RS / CCS 状态锚定到 DCS 当前值。
5. 点“预演”,看一周期计算结果与 DCS 现状差值。
6. 点“运行”。

运行中不要切工程,不要切 OPC 端点。

### DSL 脚本

DSL 以赋值为核心:

```text
DPU3013.AI010502(反馈) = DPU3013.AQ010101(指令)
$tmp(中间量) = LIMIT(DPU3013.AQ010101, 0, 100)
DPU3013.DI010101(运行反馈) = RS(DPU3013.DQ010101(启动), DPU3013.DQ010102(停止))
```

约定:

- `DPU3013.AI010502` 会展开为 `ns=0;s=DPU3013.HW.AI010502.PV`。
- 括号内中文描述只用于可读性,解析时忽略。
- `$xxx` 是中间变量,也可带描述括号。
- RHS 支持常数、节点、`$var`、函数、嵌套函数和中缀表达式。
- 函数参数较长时可以跨行,解析器按括号闭合后的逻辑行处理。

多行 `CHAR(...)` 示例:

```text
$BP_SteamRef_tph(当前煤量对应蒸汽流量t/h) = CHAR($Model_uB,
  0, 0,
  83, 1045,
  132.3, 1118,
  182.4, 1220,
  217.1, 1270
)
```

YQ3 高旁模型示例:

```text
$GridOn(并网信号) = DPU3052.DQ010815(并网(实验用))
$BP_Open(高旁开度) = DPU3037.AI010401(#3机高压旁路阀阀位反馈)/100
$Dbp(高旁蒸汽流量kg/s) = LIMIT($BP_Open, 0, 1) * 0.30 * $BP_SteamRef_tph / 3.6
$YQ3(协调模型) = CCS_660_BYPASS($Model_uB/3.6, $Model_DFW/3.6, $Model_ut/100, $GridOn, $Dbp)
```

## 6. 核心维护边界

### `src/viewer/runtime.py`

高风险核心文件。负责:

- OPC 端点配置和 HELLO/ACK 探活。
- DSL 解析: `parse_script(...)`。
- 脚本校验: `validate_project_script(...)`。
- 上载锚定: `reinit_lag_from_dcs(...)`。
- 预演: `dryrun_preview(...)`。
- RHS 求值: `_eval_rhs(...)`。
- 状态镜像保存/恢复。
- OPC 主循环: `_opc_loop(...)`。
- 启停: `start(...)` / `stop(...)`。

新增普通 DSL 函数时,改 `FUNC_ARITY` 和 `_eval_rhs(...)`。新增模型工厂时,优先改 `src/models/dsl_registry.py`。

### `src/models/`

当前模型接入点:

- `basic.py`: MVP 基础块。
- `ccs_usc_otbt.py`: `CcsUscOtbt` 和 `CcsUscOtbtBypass`。
- `dsl_registry.py`: `MODEL_FACTORIES`。

加容量 preset 的路径:

1. 新增 `config/ccs_models/<preset>.yaml`。
2. 在 `MODEL_FACTORIES` 注册新 key。
3. 加注册表和求值测试。

### `src/opc_client/client.py`

必须保留的 NTVDPU 经验:

- PV 读取使用 `read_data_value(raise_on_bad_status=False)`。
- AI / DI 通道直接写 `.PV`。
- 写入后约 1 秒才稳定生效,不要写后立即判失败。
- DI 写入存在 Boolean / Float schema 翻转,双向 fallback 和 `_FORCE_FLOAT_NODES` 可逆缓存不能退化。
- 上层不要逐点同步读写。

### `src/viewer/io_table_manager.py`

负责项目点表与 NT6000 工程 `tag.csv` 的同步。改这里必须同时考虑:

- 项目内 `io/filtered`。
- 项目内 `io/simple`。
- NT6000 `project` / `temp` / `target` 三份 `tag.csv`。
- NT6000 签名头保留。

### `src/viewer/gen/`

生成器相关:

- `rules.py`: 加载 `drivers/{vocab,devices}.yaml`。
- `generator.py`: 点表 + 配对结果生成脚本段。
- `gateway.py`: 柜间通讯 CSV 入口。

改生成器后跑 `tests/test_generator_golden.py`。

## 7. OPC 与点表红线

### OPC 地址归一化

处理 OPC 地址、信号映射时必须统一格式:

- 去掉 `ns=0;s=`。
- 去掉裸 `s=`。
- 统一 DPU 名前缀。
- 比较时大写化。

否则会出现重复点、补全失败或脚本校验误报。

### OPC 端点

端点配置来自当前工程:

```text
projects/<name>/opc_endpoints.yaml
```

viewer、CLI、工具都应经 `src/project.py` 和 runtime 端点解析函数读取同一份配置。CLI 的 `--opc-url` 只作为显式覆盖。

探活必须用 OPC UA HELLO/ACK,不要只用 TCP connect。

### NT6000 `tag.csv`

最容易出事故的地方:

- NT6000 工程目录里的 `tag.csv` 第一行是二进制/签名头,必须保留。
- 本项目 `projects/<name>/io/raw|filtered|simple/*.csv` 必须是普通 UTF-8 CSV,不能带签名头。
- 从 NT6000 导入项目时要剥离签名头。
- 写回 NT6000 时要同时写 `project` / `temp` / `target` 三份。
- 批量处理前必须备份。

只改项目 CSV,现场 DCS 工程不会看到新增点。

## 8. 推荐 review 顺序

第一次接手建议按这个顺序看:

1. `AGENTS.md`: 项目硬约束和历史决策。
2. `projects/yq3/script.txt`: 当前主脚本,尤其是高旁/并网段。
3. `src/viewer/runtime.py`: DSL 解析、求值和 OPC 循环。
4. `src/models/ccs_usc_otbt.py`: CCS 模型和高旁扩展。
5. `src/models/dsl_registry.py`: DSL 工厂注册。
6. `src/opc_client/client.py`: OPC 客户端和 DI fallback。
7. `src/project.py`: 工程路径和激活工程。
8. `src/viewer/io_table_manager.py`: 点表增删同步。
9. `src/viewer/gen/`: 脚本生成器。
10. `tests/`: 用测试反推行为承诺。

针对本次合入内容,重点 review:

1. 高旁物理假设是否符合现场预期:高旁降压但不发电。
2. `$GridOn` 对 `NE` 输出的门控是否符合 DCS 逻辑需要。
3. 多行 DSL parser 是否只忽略节点/变量描述括号,不会误吞普通表达式括号。
4. YQ3 脚本中 `CHAR(...)` 折线点是否为当前项目认可的煤量-蒸汽量关系。

## 9. 测试地图

重点测试:

- `tests/test_ccs_model.py`: CCS 动态和高旁行为。
- `tests/test_dsl_registry.py`: DSL 模型工厂注册。
- `tests/test_model_overrides.py`: 工程级模型参数覆盖。
- `tests/test_script_diagnostics.py`: DSL 解析和校验。
- `tests/test_runtime_ccs_workflow.py`: 上载、预演和 CCS 状态锚定。
- `tests/test_opc_write_fallback.py`: DI Boolean / Float 双向 fallback。
- `tests/test_io_table_manager.py`: 点表和 NT6000 `tag.csv` 同步。
- `tests/test_generator_golden.py`: YQ3 生成脚本金标准。
- `tests/test_models_isolation.py`: `src/models` 不依赖 viewer / OPC / asyncua。
- `tests/test_project.py`: 工程目录和驱动规则优先级。

常用回归命令:

```powershell
py -3.12 -m pytest tests/test_ccs_model.py tests/test_dsl_registry.py tests/test_model_overrides.py tests/test_script_diagnostics.py -q
py -3.12 -m pytest tests/test_opc_write_fallback.py tests/test_io_table_manager.py tests/test_runtime_ccs_workflow.py -q
py -3.12 -m pytest tests/ -q
```

## 10. 常见修改入口

| 需求 | 首选修改位置 |
|---|---|
| 改 OPC 读写行为 | `src/opc_client/client.py` |
| 改 DSL 解析/求值 | `src/viewer/runtime.py` |
| 新增普通 DSL 函数 | `src/viewer/runtime.py` |
| 新增模型工厂 | `src/models/dsl_registry.py` |
| 新增模型实现 | `src/models/` |
| 新增容量 preset | `config/ccs_models/` |
| 改工程路径/激活逻辑 | `src/project.py` |
| 改点表增删 | `src/viewer/io_table_manager.py` |
| 改脚本生成规则 | `config/drivers/` 或 `projects/<name>/drivers/` + `src/viewer/gen/` |
| 新建工程 | `tools/create_project.py` / `src/project_wizard.py` |
| 改 viewer 页面/API | `src/viewer/app.py` |

## 11. 不要做的事

- 不要恢复画布路线。
- 不要把 OPC 节点、DPU 名、点表路径硬编码进模型。
- 不要把项目 CSV 转成 GBK。
- 不要覆盖 NT6000 `tag.csv` 的签名头。
- 不要把 DI 写入 fallback 改回单向。
- 不要把 viewer 端口改成 5000。
- 不要为了未来厂家或未来协议预留大抽象。
- 不要在运行中切工程或切 OPC 端点。

## 12. 接手后的第一组动作

建议接手人先执行:

```powershell
git status --short
git log --oneline --decorate --graph -n 8
py -3.12 -m pytest tests/test_ccs_model.py tests/test_dsl_registry.py tests/test_model_overrides.py tests/test_script_diagnostics.py -q
```

如果要现场跑 viewer:

```powershell
py -3.12 -m src.viewer
```

打开 `/script` 后确认:

- 当前工程是否为预期工程。
- OPC 端点是本地还是 VM。
- 顶栏状态点是否真实可达。
- 脚本校验是否无错误。
- 上载/预演结果是否符合 DCS 当前值。
