# 在 personal 上维护 PolyStrata 补丁

日常在 `personal/polystrata` 开发，`master` 只同步上游。官方构建继续使用 `backends/versions.json` 和 `backends/patches/`。个人工具只读取这两处，用临时 Git 索引和对象库重放补丁，不会切换分支或改写子模块。

## Fedora 主机配置

构建环境、推理参数、部署入口和实测报告索引统一记录在 Fedora 主机的 `~/.config/kvmem/polystrata/README.md`。复测或更新部署前先查阅该文件。它独立于开发仓库，脚本不会自动加载其中的设置。

## poly.16 的个人功能

| 个人补丁 | 上游已有行为 | 本地增加的行为 |
|---|---|---|
| `elastic-slot-release` | `lazy-batch-slots` 让空闲副槽在启动时不映射 KV | 移交前检查容量。请求完成后等待捕获结束、保留历史，再释放副槽 KV 页。移回主序列时也释放已腾空的副槽。 |
| `thinking-answer-room` | 即使已关闭正文预留，显式思考预算仍可能被自动压低 | 按剩余上下文和输出上限计算预算，支持固定或关闭预留，并在三个 HTTP 接口返回预算和原因。 |

### 弹性槽与历史复用

官方补丁链已包含多槽预算规划（#599，`batch-budget-planning`）和 Qwen4 末尾思考提示前的历史检查点（#608，`qwen4-effort-checkpoint`）。上游 `kv-full-recovery` 已提供 poly.13 的解码和预填恢复逻辑。个人层保留上游对 Qwen4 状态格式、主序列归属及非 Layerwise 模式的限制。

用 `--official` 和 `--only elastic-slot-release` 对照验证副槽释放。启用 `STRATA_KVMEM_ELASTIC_SLOTS=1` 需要单卡 CUDA Qwen4、可增长的 KV、历史复用和正数 `--batch`。让出执行权但仍持有前缀的槽不会被释放。

预算规划假定所有槽同时映射 KV，服务运行时则按需映射，因此两者的可用窗口可能不同。

### 思考预算与正文预留

默认组合包含 [PR #614](https://github.com/kvmem/kvmem/pull/614)。单独验证时使用 `prepare --only thinking-answer-room`。启动时使用本分支的 `tools/polystrata/server.py`，将 `--source` 指向包含该层的源码目录。仅更新启动器无法改变旧前端的行为。

- 默认自动预留正文空间。输出上限为 6144 时，未指定预算会在 4608 触发收尾，指定 `--thinking-budget 5000` 则按 5000 执行。预算达到或超过输出上限时仍会自动预留。
- `--answer-reserve-tokens N` 为收尾和正文固定预留 N 个 token。`--no-answer-room` 或预留 0 会关闭预留，可能在思考阶段耗尽输出空间。
- 请求可用 `answer_room` 和 `answer_reserve_tokens` 覆盖启动配置。Chat Completions、Responses 和 Messages 在生成结果中返回 `strata_thinking_budget`。其中 `effective_tokens` 表示触发收尾的阈值，实际思考用量可能不同。

## 准备源码

在 KVMem 仓库根目录执行以下命令。需要 Git、Python 3.10+、uv 和已初始化的 `backends/polystrata` 子模块。补丁工具不联网，本地须有对应的后端基线对象和清单所指的 KVMem 提交。每次准备都用新目录，避免覆盖手工修改。

```powershell
uv run --no-project python scripts/personal-stack.py check
uv run --no-project python scripts/personal-stack.py prepare --out build/daily
uv run --no-project python scripts/personal-stack.py prepare --official --out build/control
uv run --no-project python scripts/personal-stack.py check --prepared build/daily
uv run --no-project python scripts/personal-stack.py check --prepared build/daily --strict
```

`prepare` 在发布前执行严格校验。工具用临时索引从磁盘重新计算源码树，与 `patched_tree` 比较，并逐字节核对 `polystrata.json` 和生成的个人补丁。源码按 Git 的换行及文件模式规则比较。文件缺失、内容不符或源码目录中有额外文件时，工具会列出路径，以退出码 1 结束，不发布目标目录。

| 命令 | 用途 |
|---|---|
| `check` | 验证补丁链。 |
| `check --prepared DIR` | 编辑期间排查缺失文件，允许本地修改和新增文件。 |
| `check --prepared DIR --strict` | 编译或部署前确认磁盘上的源码与预期一致。编译产物和 Python 缓存也会被视为额外文件。 |

校验只反映检查时的状态，不会删除或改写本地文件。`build/daily/polystrata/` 是可编辑的完整源码，`polystrata.json` 记录实际组合及各步的树哈希。生成的个人补丁保存在输出目录下的 `backends/patches/`，官方补丁仍取自仓库。

手动构建时将 CMake 源码目录指向 `build/daily/polystrata/engine`，将 `STRATA_KVMEM_SOURCE_DIR` 设为主仓库中 `kvmem/` 的绝对路径。各组使用独立构建目录。启动时将 `tools/polystrata/server.py` 的 `--source` 指向 `build/daily/polystrata`，`--worker` 指向该次构建的程序。准备源码不会替换已部署的服务。

## Fedora 对照构建

构建机需要 CMake、Ninja、ccache、CUDA Toolkit 及与其兼容的 C/C++ 编译器。先按上面的步骤生成官方组 `control` 和个人组 `daily`，再把以下内容复制到构建机上各自的新目录，保持相对路径一致并核对传输校验和。

- 准备目录中的 `polystrata/` 和 `polystrata.json`。
- 对应 KVMem 仓库中的 `kvmem/`、`backends/versions.json` 和 `backends/personal/manifest.json`。

把 [build-cached.sh](build-cached.sh) 复制到两组目录的父目录。脚本不修改源码，遇到已有的 `build/`、`BUILD.sha256` 或 `target.json` 会退出。

在父目录执行以下示例。先将 `CUDA_ARCH` 设为目标 GPU 的架构编号。示例使用 `PATH` 中的工具覆盖脚本内置路径，也可直接指定编译器的绝对路径。用 `JOBS` 控制 Ninja 并行度，用 `CUDAFLAGS` 向 NVCC 传递额外参数。两组应在相同环境下首次配置。

```bash
(
    set -eu
    : "${CUDA_ARCH:?请先设置目标 GPU 的 CUDA 架构编号}"
    CC=$(type -P gcc)
    CXX=$(type -P g++)
    CUDACXX=$(type -P nvcc)
    export CC CXX CUDACXX CUDA_ARCH
    command -v ccache ld
    (cd control && bash ../build-cached.sh)
    (cd daily && bash ../build-cached.sh)
)
```

两组默认共享 `${XDG_CACHE_HOME:-$HOME/.cache}/kvmem/polystrata-ccache`，也可将 `CCACHE_DIR` 设为同一个绝对路径。测冷构建时指定新的空目录，保留原缓存供后续复测。

- **复用编译缓存**。脚本将每组的源码根设为各自的 `CCACHE_BASEDIR`，按编译器内容校验。跨会话复测时保持编译器、编译参数、`LANG`、`LC_ALL` 和工具搜索路径一致。
- **核对构建结果**。即使全部命中缓存，链接仍会执行。不同链接器可能生成不同的程序哈希。两组分别生成 `BUILD.sha256`，需独立生成并核对 `target.json`。
- **读取耗时**。各组的缓存统计记录在 `build/ccache.stats`。输出的 `real` 是编译和链接耗时，不含配置、传输和模型加载。

## 固定测试后端

每次构建使用独立目录，加载模型前核对测试目标。手动编译成功后，在包含 `polystrata.json`、`backends/` 和 `build/` 的构建目录中保存校验清单。使用 `build-cached.sh` 时跳过这一步。Windows 的程序名为 `build/strata-poly.exe`。

```bash
sha256sum build/strata-poly polystrata.json backends/versions.json backends/personal/manifest.json > BUILD.sha256
```

将两组的 `BUILD.sha256` 分别带回开发机对应的准备目录，在 KVMem 仓库根目录执行以下命令。工具会重放补丁，严格核对准备目录及清单，再从编译时的记录中取出预期程序哈希。

```powershell
uv run --no-project python scripts/personal-stack.py baseline --prepared build/daily --checksums build/daily/BUILD.sha256 --out build/daily/target.json
uv run --no-project python scripts/personal-stack.py baseline --official --prepared build/control --checksums build/control/BUILD.sha256 --out build/control/target.json
```

默认验证完整个人组合。官方组显式传入 `--official`，单层验证使用 `--only ID`。每次为新基线选择新输出文件。

将生成的 `target.json` 放在测试机的原始 `BUILD.sha256` 和 `polystrata.json` 旁。校验脚本从所在仓库读取官方和个人清单。构建清单必须来自可信的编译步骤，不能在测试前用待测程序重新生成。清单用于发现版本混用和落盘变化，无法证明未知来源的程序由哪些源码编译。

调优脚本可以在创建进程前调用 `verify_backend.verify(worker, baseline)`，使用返回的 `worker` 绝对路径启动程序，并把校验结果写入报告。单独运行 `verify_backend.py` 时，标准输出是一行 JSON，包含后端版本、上游提交、官方与实际源码树、个人层和程序哈希。

## 验证移植

先对未修改的组合目录执行严格复查。以下命令从仓库根目录运行。GPU 用例需要空闲 GPU 和本地 Qwen4 模型，运行前设置以下环境变量。

| 变量 | 值 |
|---|---|
| `WORKER` | 已编译的后端程序路径 |
| `MODEL` | 模型首个分片的路径 |
| `GPU` | 目标 GPU 的 UUID |
| `BASELINE` | 对应该构建的 `target.json` 路径 |

两个 GPU 验证脚本均要求 `--baseline`，并显式设置 `STRATA_POLY_MIRROR=0`。直接运行后端会绕过 `server.py` 的默认值，手工验证时也要导出该变量，降低加载专家锁页镜像时的系统 OOM 风险。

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

两项 GPU 测试都会在标准输出首行记录后端身份。槽测试还在日志旁保存 `<case>.backend.json`。

| 用例 | 验证内容 |
|---|---|
| `sessions` | 按 [verify_slots.py](verify_slots.py) 的固定测试预算重叠运行三路请求并逐一回访，检查复用前缀和副槽映射归零。 |
| `admission`、`direct` | 分别注入移交失败和直接预填失败，检查另一路继续生成及失败槽复用。这两项不制造真实显存耗尽。 |
| `verify_budget.py` | 用小窗口探测上限，重新加载该值及再加一个块的值，对照首次报价的可用字节数检查边界。 |

## 将调优结果同步到日常部署

把实测参数应用到日常脚本时，默认一并部署**通过该轮测试的后端和配套启动器**。即使 PolyStrata 版本号相同，不同补丁组合也可能生成不同的程序。以实测时保存的 `target.json` 和程序 SHA-256 为准。

1. 将实测的 `build/strata-poly`、配套源码、启动器及其依赖、构建清单和校验文件放到独立的版本目录，例如 `~/.local/share/kvmem/poly-<提交短哈希>/`。按[固定测试后端](#固定测试后端)使用原始测试基线校验正式目录中的程序。切换期间暂留旧版目录和原脚本供回滚。
2. 同步更新日常启动脚本和当前量化版本的独立启动脚本。将两个入口的 `POLY_DIR` 指向同一正式目录，确保 `server.py`、`--source` 和 `--worker` 均取自该目录。其他量化版本的独立脚本保留各自已验证的后端和参数。
3. 对两个入口分别执行 `--dry-run`。将输出中 `exe` 所指程序的哈希、模型分片实际指向、推理参数和相关环境变量与实测记录逐项核对。两份脚本彼此一致仍可能同时指向旧版。若有差异，先解决并复核，再标记为已同步。

默认只更新部署，按需另行启动服务。

## Fedora 测试结束后的清理

任务结束后先保存测试结果和构建清单，完成需要的部署。若还要增量编译，暂缓清理。删除中间文件后再次构建会重新生成这些文件，即使 ccache 全部命中也要重新链接。

[cleanup.py](cleanup.py) 接受一个或多个测试目录，每个目录下应有已完成的 `build/`。以下示例从仓库根目录执行，使用 KVMem 缓存目录下的测试任务。把 `my-test` 替换为实际目录名。

```bash
cleanup=backends/personal/cleanup.py
task="${XDG_CACHE_HOME:-$HOME/.cache}/kvmem/my-test"
uv run --offline --no-project python "$cleanup" "$task"
```

默认只预览文件数与大小。核对范围后加 `--apply` 执行清理，再次预览应为零。

```bash
uv run --offline --no-project python "$cleanup" --apply "$task"
uv run --offline --no-project python "$cleanup" "$task"
```

构建机没有完整仓库时，可单独复制脚本并将 `cleanup` 设为它的实际路径。工具只清理指定测试构建中 Ninja 记录的目标文件和已知静态库，保留 `build/strata-poly`、源码、清单、日志、测试结果和共享 ccache。复测同一构建时，按[固定测试后端](#固定测试后端)核对原有程序后直接运行。

工具不处理正式部署，也不创建归档。历史版本默认不打包留存。淘汰旧部署时，先核对所有量化版本的启动入口和运行进程，保留仍在使用的后端。确认新版本可用且无需回滚后，再单独清理无人引用的旧目录。清理前检查是否有需要保留的本地脚本或未提交补丁。

## 把日常修复抽成一层

假设在 `build/daily/polystrata` 修改了 `engine/src/poly/main.cpp`。只列出本次修复涉及的文件，路径相对于这份后端源码。新增和删除的文件也要列出。`capture` 遇到缺失的源码会向标准错误输出警告，只有列在 `--files` 中的缺失文件才会写成删除补丁。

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

完整的 `check`、`prepare` 和 `refresh` 都会拒绝未登记的个人补丁，避免漏掉刚提取的改动。`refresh` 在每层单独带依赖重放、全部组合重放都通过后才写入个人清单的 SHA-256。如果一层只在完整组合下能应用，请检查补丁上下文，区分真正的依赖和邻近代码的改动。

更新已有层时，先准备不含该层、仅含所需依赖的源码，在其上应用旧补丁并修改。再用 `capture` 输出到新文件，检查后替换原补丁并重新 `refresh`。从已含旧层的目录直接提取只会得到增量。涉及 KVMem 主仓库的启动参数或适配代码需单独管理。

## 同步上游与导出 PR

### 检查上游变化

`upstream` 固定的是审查过的 **KVMem 提交**，后端基线由该提交的官方清单指定。

```powershell
uv run --no-project python scripts/personal-stack.py check --upstream master
uv run --no-project python scripts/personal-stack.py check --upstream master --only query-fix
```

检查会报告官方 PolyStrata 清单、准备脚本、服务入口、UI 启动器和 `kvmem/` 的变化，并尝试在目标版本重放补丁。补丁可以反向应用时，上游可能已包含该改动。仍需人工审查语义冲突。

### 更新基线

同步到 personal 后，审查重叠，移除上游已吸收的层或调整补丁。本地的官方 PolyStrata 清单及受监测的集成文件须与目标版本一致，启动器可保留已审查的差异。

`manifest.json` 的可选 `launcher` 字段记录 `tools/polystrata/server.py` 的上游和个人 Git blob ID。仅当两者同时匹配时才接受已审查的启动器差异。`refresh` 不会自动更新这两个值。

上游改动启动器后，先审查差异，再用 `git rev-parse master:tools/polystrata/server.py` 和 `git hash-object tools/polystrata/server.py` 核对新值。上游吸收 #614 后，移除重复的个人层和补丁文件。若启动器已与上游一致，同时移除 `launcher` 字段。

```powershell
uv run --no-project python scripts/personal-stack.py refresh --upstream master
```

接纳新基线后，对照官方、单功能与日常组合做运行验证。

### 导出独立修复

`export` 默认针对本地 `master`，也可指定 `--upstream REF`。`--only` 可接多个空格分隔的 ID。导出只包含所选层及其依赖的官方格式补丁和 `backends/versions.json`，按实际组合重算 `sha256`、`after_tree` 和 `patched_tree`。

```powershell
uv run --no-project python scripts/personal-stack.py export --only query-fix --out build/query.diff
$patch = (Resolve-Path build/query.diff).Path
git worktree add -b fix/query ../kvmem-query master
git -C ../kvmem-query apply --check "$patch"
git -C ../kvmem-query apply "$patch"
```

工具会在导出前重放生成的补丁及外层 diff。`export` 本身不会创建分支、暂存、提交或发起 PR。示例中单独执行的 Git 命令创建工作树并应用补丁。

## 待办

详见 [个人分支待办清单](TODO.md)。
