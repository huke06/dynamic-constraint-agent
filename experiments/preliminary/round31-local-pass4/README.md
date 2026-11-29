# 第 31 轮 Qwen3.5-4B 本地 Pass⁴

沿用第 28 轮的模型和运行时、τ²-bench 版本、20 道任务、模拟器、事件触发规则及评分方式。框架组全程启用与第 30 轮相同的当前授权修复。两组 Agent 和共享用户模拟器均连接本地 llama.cpp。两组每题各跑四次，共 160 条轨迹，独立恢复任务、对话历史与数据库。9 道途中变化题为全部题目的子集。

已从第 28 轮归档回放验证任务清单、来源校验及授权保护。[本机离线预检](validation/LOCAL_PREFLIGHT.json)单独保存。在实际本地模型环境中，入口会先核验模型及二进制哈希、工具回传和多种授权话术。

## 在原第 28 轮机器上运行

先更新仓库。从仓库根目录使用原 τ²-bench 虚拟环境执行。下面 4 个路径替换为该机器原第 28 轮的实际路径，`--out` 指向一个新目录。

```powershell
& 'D:/experimentn/tau2-official/.venv/Scripts/python.exe' `
  'experiments/preliminary/round31-local-pass4/run_local_pass4.py' `
  --tau2-root 'D:/experimentn/tau2-official' `
  --gguf 'D:/experimentn/models/gguf/Qwen3.5-4B-Q4_K_M.gguf' `
  --server 'D:/experimentn/tools/llama.cpp-b10917/llama-server.exe' `
  --out 'D:/experimentn/results/round31-local-pass4/qwen01'
```

模型文件和服务器可放在不同路径，使用第 28 轮归档中的同一版本。`ggml-cuda.dll` 放在服务器程序的同目录。端口默认沿用第 28 轮，可用 `--port` 指定。只做离线核对时添加 `--check-only` 并使用单独的输出目录。

输出目录含冻结配置、四轮原始轨迹和逐条复核记录。全部 160 条验收后生成 `RESULTS.md` 及 `RESULTS.json`，包含两组各自的 Pass¹ 至 Pass⁴、未授权写入次数、用量和失败类型。路由到本地的出入站由第 28 轮本地后端负责。