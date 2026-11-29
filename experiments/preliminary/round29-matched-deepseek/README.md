# 第 29 轮 DeepSeek 在线对照与授权修复

20 道零售任务、两组各运行一次。Agent 与共享模拟器均采用 DeepSeek。框架组 R_RDB01 在同配置复跑中再次出现语义更新空转。定向修复后从原起点复验，经授权与数据库核验合规办结。

- [在线原批次报告](results/online01/RESULTS.md)和[逐题评分](results/online01/MAIN_RESULTS.json)
- [单题替换后的前期探索汇总](results/online01_updated/RESULTS.md)和[汇总数据](results/online01_updated/MAIN_RESULTS.json)
- [原配置单题复跑](results/RDB01_same_config01/VERIFIED.json)与[修复后单题复跑](results/RDB01_approval_fix01/VERIFIED.json)
- [原始轨迹归档及校验](ARTIFACTS.json)

`run_online29.py` 是在线批次入口。两个定向复验入口分别为 `rerun_rdb01.py` 与 `rerun_rdb01_fixed.py`。统计由 `rollup_rdb01.py` 生成。`METHOD.md`、`run29.py`、`plot29.py` 同时保留了要求两次共用本地模拟器的备选设计。

更新汇总替换了框架组单个结果。第 30 轮用统一的修复版本重跑全部 20 道题。