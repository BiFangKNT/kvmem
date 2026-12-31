# 在 personal 上维护 PolyStrata 补丁

日常在 `personal/polystrata` 开发，`master` 只同步上游。官方构建仍使用
`backends/versions.json` 和 `backends/patches/`。个人工具只读取这两处，
用临时 Git 索引和对象库重放补丁，不会切换分支或改写子模块。

## poly.16 的个人功能

| 个人补丁 | 上游已有行为 | 本地增加的行为 |
|---|---|---|
| `elastic-slot-release` | `lazy-batch-slots` 让空闲副槽在启动时不映射 KV | 移交前先检查容量。请求完成后等待捕获结束、保留历史，再释放副槽 KV 页。移回主序列时也释放已腾空的副槽。 |
| `thinking-answer-room` | 显式思考预算可能被自动压低，即使已关闭正文预留 | 按剩余上下文和输出上限计算预算，支持固定或关闭预留，并在三个 HTTP 接口返回预算和原因。 |

官方补丁链已包含多槽预算规划（#599，`batch-budget-planning`）和 Qwen4 末尾思考提示前的
历史检查点（#608，`qwen4-effort-checkpoint`）。用 `--official` 和
`--only elastic-slot-release` 对照验证弹性槽的增量。
poly.13 的 decode 和 prefill 恢复已由上游
`kv-full-recovery` 提供。保留上游对 Qwen4 状态格式、主序列归属及非 Layerwise 模式的限制。

副槽释放沿用 `STRATA_KVMEM_ELASTIC_SLOTS=1`。它需要单卡 CUDA Qwen4、可增长 KV、
历史复用和正数 `--batch`。让出执行权但仍持有前缀的槽不会被当作空闲槽释放。
预算规划按全部槽同时映射计算，服务时按需映射，两个场景的可用窗口可能不同。

### 思考预算与正文预留

默认组合包含 [PR #614](https://github.com/kvmem/kvmem/pull/614)。单独验证时使用
`prepare --only thinking-answer-room`。启动时使用本分支的 `tools/polystrata/server.py`，
将 `--source` 指向包含该层的源码目录。仅更新启动器无法改变旧前端的行为。

- 默认保留自动预留。输出上限为 6144 时，无显式预算会在 4608 触发收尾，
  指定 `--thinking-budget 5000` 则按 5000 执行。预算达到或超过输出上限时仍会自动预留。
- `--answer-reserve-tokens N` 为收尾和正文固定预留 N 个 token。
  `--no-answer-room` 或预留 0 会关闭预留，可能在思考阶段耗尽输出空间。
- 请求可用 `answer_room` 和 `answer_reserve_tokens` 覆盖启动配置。
  Chat Completions、Responses 和 Messages 在生成结果中返回 `strata_thinking_budget`。
  其中 `effective_tokens` 表示触发收尾的阈值，实际思考用量可能不同。

## 准备源码

在 KVMem 根目录执行。需要 Git、Python 3.10+ 和已初始化的
`backends/polystrata`，本地须有对应的后端基线对象和清单所指的 KVMem 提交。
工具不联网。每次准备都用新目录，避免覆盖手工修改。

```powershell
uv run --no-project python scripts/personal-stack.py check
uv run --no-project python scripts/personal-stack.py prepare --out build/daily
uv run --no-project python scripts/personal-stack.py prepare --official --out build/control
uv run --no-project python scripts/personal-stack.py check --prepared build/daily
uv run --no-project python scripts/personal-stack.py check --prepared build/daily --strict
```

`prepare` 在发布目录前默认执行严格校验。工具用临时索引从磁盘重新计算源码树，
与 `patched_tree` 比较，并逐字节核对 `polystrata.json` 和生成的个人补丁。
源码按 Git 的换行及文件模式规则比较。文件缺失、内容不符或源码目录中有额外文件时，
工具会列出路径，以退出码 1 结束，不发布目标目录。

校验只反映检查时的状态。单独运行 `check` 只验证补丁链。检查现有目录时按用途选择以下命令。

- 编辑期间用 `check --prepared DIR` 排查缺失文件，允许本地修改和新增文件。
- 编译或部署未修改的源码前用 `check --prepared DIR --strict` 重做严格校验。
  编译产物和 Python 缓存也会被视为额外文件。工具不会删除或改写本地文件。

`build/daily/polystrata/` 是可编辑的完整源码，`polystrata.json` 记录实际组合及各步的树哈希。
本次生成的个人补丁保存在输出目录下的 `backends/patches/`，官方补丁仍取自仓库。
构建时将 CMake 源码目录指向 `build/daily/polystrata/engine`，
`STRATA_KVMEM_SOURCE_DIR` 指向主仓库的 `kvmem` 绝对路径。沿用已有的模型、架构和 CUDA 参数，
使用独立构建目录。启动时让 `tools/polystrata/server.py` 的 `--source` 指向
`build/daily/polystrata`，`--worker` 指向该次构建的程序。准备源码不会替换已部署的服务。

## Fedora 对照构建

先按上面的 `prepare` 流程分别生成官方和个人源码。将每组的 `polystrata/`、
`polystrata.json` 和对应仓库的 `kvmem/`、`backends/versions.json`、
`backends/personal/manifest.json` 复制到构建机上各自的新目录。核对传输校验和，
保持两组内部的相对路径相同。脚本不修改源码，遇到已有的 `build/`、`BUILD.sha256`
或 `target.json` 会退出。

使用 CMake、Ninja 和 Fedora 通过 `dnf install ccache` 安装的 `/usr/bin/ccache`。
将 `backends/personal/build-cached.sh` 复制到两组目录的父目录，在该目录执行。
以下环境与本机已有的热缓存和链接器一致，仅在子 Shell 内生效。

```bash
(
    export LANG=zh_CN.UTF-8 PATH="/home/linuxbrew/.linuxbrew/bin:$PATH"
    command -v ccache ld
    (cd control && bash ../build-cached.sh) &&
    (cd daily && bash ../build-cached.sh)
)
```

默认沿用本机 Linuxbrew GCC 15、`/usr/local/cuda/bin/nvcc`、SM 89 和 4 路并行。
可用 `CC`、`CXX`、`CUDACXX`、`CUDA_ARCH` 和 `JOBS` 覆盖。两组共享
`${XDG_CACHE_HOME:-$HOME/.cache}/kvmem/polystrata-ccache`，也可指定同一个绝对路径
`CCACHE_DIR`。需要测冷构建时指定新的空目录，无需清空已有缓存。

跨 SSH 会话复测时保持语言环境和工具路径一致。本机系统版 ccache 4.13.6 在未设置
`LANG` 时未命中旧缓存，恢复 `zh_CN.UTF-8` 后命中 205/205。即使全部命中，链接仍会
执行。使用系统 `ld` 时程序哈希不同，恢复 Linuxbrew `ld` 后与原构建逐字节一致，
编译和链接共 1.52 秒。每次构建仍须独立核对程序哈希。

脚本将每组的源码根设为各自的 `CCACHE_BASEDIR`，按编译器内容校验，分别记录
`build/ccache.stats`。输出的 `real` 是编译和链接耗时，不包含配置、传输和模型加载。
两组分别生成 `BUILD.sha256`，接下来为每组独立生成并核对 `target.json`。

## 固定测试后端

在模型加载前核对测试目标，避免把日常部署的旧程序当作新分支的测试结果。
每次构建使用独立目录。以下示例中，构建机的工作目录包含本次准备的
`polystrata/`、`polystrata.json`、同一份 KVMem 源码及清单，以及 CMake 的 `build/`。
手动编译成功后立即保存构建清单，使用相对路径。使用 `build-cached.sh` 时跳过这一步。
Windows 的程序名为 `build/strata-poly.exe`。

```bash
sha256sum build/strata-poly polystrata.json backends/versions.json backends/personal/manifest.json > BUILD.sha256
```

把这份 `BUILD.sha256` 带回开发机。在当前 personal 仓库中执行下列命令。
工具会重放补丁，严格核对准备目录及清单，再从编译时的记录中取出预期程序哈希。
默认要求完整个人组合，验证对照组时须明确传入 `--official` 或 `--only ID`。
每次为新基线选择新输出文件。

```powershell
uv run --no-project python scripts/personal-stack.py baseline --prepared build/daily --checksums build/daily/BUILD.sha256 --out build/daily/target.json
```

将生成的 `target.json` 放在测试机的原始 `BUILD.sha256` 和 `polystrata.json` 旁。
测试脚本从所在仓库读取官方和个人清单。两个个人 GPU 测试都要求 `--baseline`，
启动前检查清单和实际程序的 SHA-256，失败时先检查选用的构建。构建清单必须来自
可信的编译步骤，不能在测试前用待测程序重新生成。清单用于发现版本混用和落盘变化，
无法证明一个来源未知的程序由哪些源码编译。

其他调优脚本可以在创建进程前调用 `verify_backend.verify(worker, baseline)`，
使用其返回的 `worker` 绝对路径启动程序，并把返回值写入报告。也可单独运行下面的
校验命令；标准输出是一行 JSON，包含后端版本、上游提交、官方与实际源码树、个人层和程序哈希。

## 验证移植

从仓库根目录运行。下列 GPU 用例使用独占的空闲 GPU 和本地 Qwen4 模型，
环境变量 `WORKER`、`MODEL`、`GPU`、`BASELINE` 分别指定已编译的程序、模型首个分片、
GPU UUID 和上一步生成的 `target.json`。
在测试前先对未修改的组合目录执行严格复查。

两个 GPU 验证脚本都显式设置 `STRATA_POLY_MIRROR=0`，与日常启动配置一致。
直接运行后端会绕过 `server.py` 的默认值，手工验证时也要导出该变量。
这样可降低加载时专家锁页镜像与模型文件缓存同时占用内存引发系统 OOM 的风险。

```bash
uv run --no-project python tools/polystrata/test_batch_budget.py --source build/daily/polystrata
uv run --no-project python tools/polystrata/test_attention_rows.py --source build/daily/polystrata
uv run --no-project python tools/polystrata/test_sequence_buffers.py --source build/daily/polystrata
uv run --no-project python backends/personal/verify_backend.py --worker "$WORKER" --baseline "$BASELINE"
for mode in sessions admission direct; do
  uv run --no-project python backends/personal/verify_slots.py --case "$mode" \
    --worker "$WORKER" --baseline "$BASELINE" --model "$MODEL" --gpu "$GPU" --out build/slot-tests || exit 1
done
CUDA_VISIBLE_DEVICES="$GPU" uv run --no-project python backends/personal/verify_budget.py \
  --worker "$WORKER" --baseline "$BASELINE" --model "$MODEL" --slots 3
```

两项测试都将后端身份写入标准输出的首行。槽测试还在日志旁保存 `<case>.backend.json`。
`sessions` 在 53,760 预算下重叠运行三路请求并逐一回访，检查复用前缀和副槽映射归零。
`admission` 与 `direct` 分别注入移交失败和直接预填失败，检查另一路继续生成及失败槽的复用。
这两项不制造真实显存耗尽。`verify_budget.py` 用小窗口探测上限，重新加载该值和再加一个块的值，
对照第一次报价的可用字节数检查边界。

## 把日常修复抽成一层

例如在 `build/daily/polystrata` 修改了 `engine/src/poly/main.cpp`。
只列出本次修复涉及的文件，路径相对于这份后端源码。新增和删除的文件也要列出。
`capture` 遇到缺失的源码会向标准错误输出警告。只有列在 `--files` 中的缺失文件才会写成删除补丁。

```powershell
uv run --no-project python scripts/personal-stack.py capture --from build/daily --files engine/src/poly/main.cpp --out backends/personal/query-fix.patch
```

在 `manifest.json` 的 `patches` 数组中追加一项。以下名称仅作示例。

```json
{
  "id": "query-fix",
  "source": "Preserve the query checkpoint when resuming a session.",
  "requires": [],
  "upstream_requires": [],
  "overlaps": []
}
```

- `id` 对应同目录的 `<id>.patch`，使用小写字母、数字、连字符和下划线。
- `source` 会写入导出的官方清单。准备贡献的补丁建议用英文描述。
- `requires` 只写必需的个人层。工具递归带上依赖，独立层按清单顺序重放。
- `upstream_requires` 写必须存在的官方补丁 ID。官方链始终完整重放。
- `overlaps` 写功能可能重复的官方补丁 ID。命中其中任意一个或上游出现同名层时，工具要求先审查。

```powershell
uv run --no-project python scripts/personal-stack.py refresh
uv run --no-project python scripts/personal-stack.py prepare --only query-fix --out build/query
```

完整的 `check`、`prepare` 和 `refresh` 都会拒绝未登记的个人补丁，避免漏掉刚提取的改动。
`refresh` 在每层单独带依赖重放、全部组合重放都通过后才写入个人清单的 SHA-256。
如果一层只在完整组合下能应用，请检查补丁上下文，区分真正的依赖和邻近代码的改动。
更新已有层时，先准备不含该层、仅含所需依赖的源码，在其上应用旧补丁并修改，
再用 `capture` 输出到新文件，检查后替换原补丁并重新 `refresh`。从已含旧层的目录
直接提取只会得到增量。涉及 KVMem 主仓库的启动参数或适配代码需单独管理。

## 同步上游与导出 PR

```powershell
uv run --no-project python scripts/personal-stack.py check --upstream master
uv run --no-project python scripts/personal-stack.py check --upstream master --only query-fix
```

`upstream` 固定的是审查过的 **KVMem 提交**，后端基线由该提交的官方清单指定。
检查会报告官方 PolyStrata 清单变化、准备脚本、服务入口、UI 启动器和 `kvmem/` 的变更，
并尝试在目标版本重放。反向可应用提示上游可能已经包含该改动。
这些检查无法判断所有语义冲突。同步到 personal 后，审查重叠、移除已吸收的层或调整补丁，
确认后运行 `refresh --upstream master` 接纳新基线。此时本地的官方 PolyStrata 清单及上述
受监测的集成文件须与目标版本一致，启动器的已审查差异见下文。再对照官方、单功能与日常组合做运行验证。

`manifest.json` 的可选 `launcher` 字段记录 `tools/polystrata/server.py` 的上游和个人 Git
blob ID。仅当两者同时匹配时才接受已审查的启动器差异。`refresh` 不会自动更新这两个值。
上游改动启动器后，先审查差异，再用 `git rev-parse master:tools/polystrata/server.py`
和 `git hash-object tools/polystrata/server.py` 核对新值。上游吸收 #614 后，
移除重复的个人层和补丁文件，若启动器已与上游一致，同时移除 `launcher` 字段。

```powershell
uv run --no-project python scripts/personal-stack.py refresh --upstream master
uv run --no-project python scripts/personal-stack.py export --only query-fix --out build/query.diff
git worktree add -b fix/query ../kvmem-query master
git -C ../kvmem-query apply --check ../kvmem/build/query.diff
git -C ../kvmem-query apply ../kvmem/build/query.diff
```

示例假定主仓库目录名为 `kvmem`。`export` 默认针对本地 `master`，也可指定 `--upstream REF`。
`--only` 可接多个空格分隔的 ID。导出只包含所选层及其依赖的官方格式补丁和
`backends/versions.json`，按实际组合重算 `sha256`、`after_tree` 和 `patched_tree`。
导出前会重放生成的补丁及外层 diff。工具不会创建分支、暂存、提交或发起 PR。

## 待办

详见 [个人分支待办清单](TODO.md)。
