# 第 31 轮 Qwen3.5-4B 本地 Pass⁴

沿用第 28 轮的模型和运行时、τ²-bench 版本、20 道任务、模拟器、事件触发规则及评分方式。框架组全程启用与第 30 轮相同的当前授权修复。两组 Agent 和共享用户模拟器均连接本地 llama.cpp。两组每题各跑四次，共 160 条轨迹，独立恢复任务、对话历史与数据库。9 道途中变化题为全部题目的子集。

已从第 28 轮归档回放验证任务清单、来源校验及授权保护。[本机离线预检](validation/LOCAL_PREFLIGHT.json)单独保存。在实际本地模型环境中，入口会先核验模型及二进制哈希、工具回传和多种授权话术。

## 正式结果

`qwen01` 的 160 条轨迹已完成并通过核验。全部 20 道题中，官方 Pass¹ 为 68/80，Pass⁴ 为 17/20。框架分别为 80/80 和 20/20。9 道变化题上，两组 Pass¹ 均为 36/36，Pass⁴ 均为 9/9。

[报告](results/qwen01/RESULTS.md) · [逐题结果](results/qwen01/RESULTS.json) · [失败诊断](results/qwen01/FAILURES.json) · [冻结配置](results/qwen01/FREEZE.json) · [SHA-256 校验清单](ARTIFACTS.json)

[预检](artifacts/qwen01-gate.zip) · [第 1 批](artifacts/qwen01-r1.zip) · [第 2 批](artifacts/qwen01-r2.zip) · [第 3 批](artifacts/qwen01-r3.zip) · [第 4 批](artifacts/qwen01-r4.zip)

## 在原第 28 轮机器上运行

先更新仓库。从仓库根目录使用第 28 轮虚拟环境执行。下例使用本轮的实际模型和运行器路径，`--out` 使用新的运行目录。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
& 'D:/dynamic agent/.venv-round27/Scripts/python.exe' `
  'experiments/preliminary/round31-local-pass4/run_local_pass4.py' `
  --tau2-root 'D:/dynamic agent/tools/tau2-official' `
  --gguf 'D:/dynamic agent/models/gguf/Qwen3.5-4B-Q4_K_M.gguf' `
  --server 'D:/dynamic agent/tools/llama.cpp-b10917/llama-server.exe' `
  --out 'D:/dynamic agent/results/round31-local-pass4/qwen02'
```

模型文件和服务器可放在不同路径，使用第 28 轮归档中的同一版本。`ggml-cuda.dll` 放在服务器程序的同目录。端口默认沿用第 28 轮，可用 `--port` 指定。只做离线核对时添加 `--check-only` 并使用单独的输出目录。

输出目录含冻结配置、四轮原始轨迹和逐条复核记录。全部 160 条验收后生成 `RESULTS.md` 及 `RESULTS.json`，包含两组各自的 Pass¹ 至 Pass⁴、未授权写入次数、用量和失败类型。路由到本地的出入站由第 28 轮本地后端负责。

[归档入口](archive_pass4.py)对已完成的本机批次复核起点、轨迹哈希和用量，再打包报告、预检和四批原始证据。
