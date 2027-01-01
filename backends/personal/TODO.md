# PolyStrata 个人分支待办

- [ ] 等待 PolyStrata 或 KVMem 上游修复 Linux 加载专家锁页镜像时的系统 OOM 风险。
  在修复随版本引入并通过 Fedora 主机上的隔离验证前，日常启动和 GPU 验证均保持 `STRATA_POLY_MIRROR=0`。
  验证通过后再评估是否恢复镜像。
- [ ] 暂缓候选 3。最后一个副槽释放 KV 后，若下一次请求距上次显存查询不足 120 ms，
  轮询限频可能跳过专家缓存扩容。poly.16 上 16 次自然回访均正常，受控窗口内 3 次均跳过。
  若日常回访出现有可用显存却整轮零常驻专家的情况，先核对查询间隔和扩容判定，再决定是否修复。

## done

- [x] Q3_K_XL 调优。含 #608 的 poly.16 个人构建已完成 4K、100K 单会话对照及三并发回访。两个日常入口均已同步实测后端，程序哈希、模型分片及干跑参数已核对。参数与报告见[Fedora 主机配置](README.md#fedora-主机配置)。

- [x] 已向 KVMem 提交 [PR #614](https://github.com/kvmem/kvmem/pull/614)（`0cf6c7e5`），
  优化 PolyStrata 思考预算与正文预留。支持固定预留量和关闭预留，三个 HTTP 接口
  通过 `strata_thinking_budget` 报告实际预算及原因。已验证短输出、上下文边界和流式响应。
  已移植到个人层 `thinking-answer-room`。上游合入后按[同步说明](README.md#同步上游与导出-pr)去重。
- [x] [Fedora 对照构建](README.md#fedora-对照构建) 共享 C++ / CUDA 编译缓存，分开构建和校验。已验证跨目录复用、源码变更及切换优化级别、GCC 版本和 CUDA 架构后的缓存行为。Ninja、NVCC 和预编译头的对照结果见[Fedora 主机配置](README.md#fedora-主机配置)。

## merged

- [x] KVMem 已合入 [PR #608](https://github.com/kvmem/kvmem/pull/608)，修复 Qwen4 末尾思考提示导致的缓存回退。
  基于 `096b47cb` 单独移植 `qwen4-effort-checkpoint` 为 `bae68d1c`。25 对请求实测通过，
  普通追问和连续工具返回的复用量随历史增长，长工具刷新仍回放 96 行。已移除重复的个人补丁。
- [x] KVMem 已合入 [PR #604](https://github.com/kvmem/kvmem/pull/604)，保留分片 GGUF 的符号链接路径。
  `59ab8a4a` 覆盖启动计划、服务和验证工具，含跨目录链接回归测试。自用脚本的修复见 `91283cf9`。
- [x] KVMem 已合入 [PR #603](https://github.com/kvmem/kvmem/pull/603)，修复 Linux 主机 KV 小块锁页。
  从 `21abd8ee` 移植 `1ed854bb` 为 `f0e2a119`，附 418 KiB 块的锁页、限额和释放实测。
