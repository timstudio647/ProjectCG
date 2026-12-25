# ProjectCG · Strata Fast

基于 timstudio647/ProjectCG af8936a。仅增加文件，依赖原来的 logs/strata_client.py、logs/strata_chat.py 和 memory/。Python 3.10+，只用标准库及原项目。无需下载模型或 Python 分词库。项目根目录运行以下 PowerShell 命令。先启动 Strata 0.2.42 本地服务并加载 qwen4-35b-a3b-ud-iq4_xs（127.0.0.1:8080）。开启鉴权时使用 STRATA_API_KEY。

```powershell
# 正常对话，共用原有 Strata 记忆
& .\.venv\Scripts\python.exe -m logs.strata_fast
# 退回原先每轮提取称呼，仍使用新的预算与时间格式
& .\.venv\Scripts\python.exe -m logs.strata_fast --always-name
# 原来的入口仍可用
& .\.venv\Scripts\python.exe -m logs.strata_chat
```

不要同时开两个对话入口写入 logs/database_strata/。sys 查看静态人设与称呼，context 查看渲染后的历史，dream 1 整理一轮待处理的归档，quit 退出。时间前缀只用于模型输入，原文和数据库格式不变。修改常驻称呼、移走最旧历史或切换时区仍可能改变可复用前缀。

## 复测

以下测试均使用合成消息，不加载私人对话。性能测试会改变 Strata 的临时缓存状态。

```powershell
& .\.venv\Scripts\python.exe -m unittest -v test_strata_fast
& .\.venv\Scripts\python.exe -m logs.strata_fast --smoke
& .\.venv\Scripts\python.exe -m logs.strata_turns
& .\.venv\Scripts\python.exe -m logs.strata_ab
```

- unittest 无需推理服务，验证归档、重载、计数参数和触发规则。
- smoke 在临时目录验证聊天、称呼、归档和 Dream；模型必须至少提取一个记忆点。
- strata_turns 对比旧时间格式和新时间格式，使用相同初始对话内容，在真实回答后持续追加。两组均进行原生计数，均不插入称呼请求。主要比较预热后第 2–4 轮的输入到正文中位数。固定历史部分相同，时间标注造成少量 token 数差异。只做短测，不代表 128K 表现。
- strata_ab 保留相同历史，改写最后的问题，对比时间在开头和末尾两种格式；与连续追问实验分开看。计时从生成请求发起开始，无额外计数。不同引擎用同一脚本可以比较引擎差异。

## 诊断

每轮以实际 messages、reasoning_effort=none、需要时携带 response_format 调用本机 /v1/tokenize，读取 count。缺少此接口则停止本轮，避免按错误预算移动历史。聊天预留 1024 个输出 token，另留 1024 个安全余量。Dream 预留 2048，称呼提取预留 128。超预算时按完整轮二分查找。计数调用同样会消耗 CPU 和本机传输时间，尤其长对话，请看 prep_ms。

actual-minus-native 是聊天 usage.prompt_tokens 减去原生计数。正常为 0。若有误差且需要归档，拒绝保存该轮。cached 指复用 token 数，不能从上下文占用中扣减。TTFT 为生成请求至首个非空片段，input_to_text_ms 包含预算处理并计至首段正文。Name 是正文之后的单独耗时。默认通过中英文线索决定是否提取称呼，可能漏掉隐含改名，可用 --always-name。若有旧服务返回 404，请重新加载模型并核实服务版本。
