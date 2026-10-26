# ================================================================================
# 中速磨煤机组模板库 (平台级, 工程脚本 INCLUDE coal_mill.dsl 引用)
# 只引用 $ 变量, 不出现 DPU 点 — 接口绑定在工程脚本里做.
# ================================================================================

# --- 磨煤机组: 给煤机 + 磨煤机 ---
# X      磨号 (A~F)
# RUN    判给煤用哪个运行信号的前缀: Mill (工频磨) / MillInv (变频磨, 需先 USE MILL_INVERTER)
# 需要的接口变量 (工程脚本绑定):
#   $Feeder_{X}_StartCmd / StopCmd   给煤机启/停指令
#   $Mill_{X}_StartCmd / StopCmd     磨煤机启/停指令
#   $Mill_{X}_HotCmd / ColdCmd       热/冷一次风调节挡板指令 (%)
#   $Mill_{X}_CoalCmd                给煤指令 (%)
# 输出: $Feeder_{X}_Run  $Mill_{X}_Run  $Mill_{X}_CoalFlow  $Mill_{X}_PAFlow  $Mill_{X}_OutletTemp
DEFINE COAL_MILL(X, RUN)
$Feeder_{X}_Run = RS($Feeder_{X}_StartCmd, $Feeder_{X}_StopCmd)
$Mill_{X}_Run = RS($Mill_{X}_StartCmd, $Mill_{X}_StopCmd)
# 给煤量: 磨(或变频器)运行且给煤机运行时跟随给煤指令
$Mill_{X}_CoalFlow = SEL(AND(${RUN}_{X}_Run, $Feeder_{X}_Run), $Mill_{X}_CoalCmd * 0.7, 0)
# 一次风量: 热风门为主, 冷风门折算 0.3; *1000 换算到测点量程 0~600
$Mill_{X}_PAFlow = (0.6 * ($Mill_{X}_HotCmd + 0.3 * $Mill_{X}_ColdCmd) * 0.01) ^ 2*1000
# 出口温度: 热风/冷风/煤三流焓平衡 + 60 s 一阶滞后
$Mill_{X}_Vsum = MAX($Mill_{X}_HotCmd + $Mill_{X}_ColdCmd * 0.8 + $Mill_{X}_CoalCmd * 0.5, 1.0)
$Mill_{X}_Tin = ($Mill_{X}_HotCmd * 200 + 0.8 * $Mill_{X}_ColdCmd * 25 + 0.5 * $Mill_{X}_CoalCmd * 25) / $Mill_{X}_Vsum
$Mill_{X}_Tss = LIMIT($Mill_{X}_Tin, 30, 150)
$Mill_{X}_OutletTemp = LAG($Mill_{X}_Tss, 60)
END

# --- 磨煤机变频器 ---
# 接口: $MillInv_{X}_StartCmd / StopCmd / FreqCmd
# 输出: $MillInv_{X}_Run  $MillInv_{X}_Freq  $MillInv_{X}_Current (A, = 频率指令 * 15.2)
DEFINE MILL_INVERTER(X)
$MillInv_{X}_Run = RS($MillInv_{X}_StartCmd, $MillInv_{X}_StopCmd)
$MillInv_{X}_Freq = $MillInv_{X}_FreqCmd
$MillInv_{X}_Current = SEL($MillInv_{X}_Run, $MillInv_{X}_FreqCmd * 15.2, 0)
END
