# 第 30 轮 DeepSeek Pass⁴

沿用同一批 20 道题，官方智能体和所提框架分别从独立起点运行 4 次，共 160 条轨迹。框架组统一使用第 29 轮验收的授权修复，每条轨迹的起点、数据库变化及评分均经独立核验。

- [实验报告](results/deepseek01/RESULTS.md)与[逐题四次结果](results/deepseek01/RESULTS.json)
- [冻结配置](results/deepseek01/FREEZE.json)与[原始轨迹归档及校验](ARTIFACTS.json)
- [在线运行器](run_pass4.py)复用第 29 轮在线适配器和修复。冻结配置中的本地路径记录原始运行环境。
- 全本地复跑入口见[第 31 轮](../round31-local-pass4/README.md)。