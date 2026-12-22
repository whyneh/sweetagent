# 旧版 Full 文件核验规范（仅限已锁定的历史契约）

新任务只按[工作树与交付](worktree.md)执行，不加载本流程。历史任务遇到变化只核实是否影响已约定的核验，不追查作者或群询成员。

供执行核验的成员按需查阅，不抄入任务契约。`P` 为项目根，`K` 为 Skill 根，`T` 为任务目录。各节点只由责任人执行一次，监督员查记录，不复算。冻结标识由任务 ID、契约版、项目根与范围（含排除项及正式产物）、基线及验收轮次组成。各节点另核对标识、记录时间和清单，不把标识混入整体值。

## 开工与改约（所有方式）

- 拟约时核实能逐文件复查原始字节。Git 中与提交完全一致的文件可用固定提交号。已修改、未跟踪或经换行转换等导致字节不同的文件，以及非 Git 项目，用经授权的原件或只读快照。绝不自动备份整仓。敏感文件不复制，改用安全来源。缺证或无法核实时暂停相关开发。
- 初次确认后、首次派开发前再次检查工作区与开工基线。若有变化只确认是否影响约定范围，必要时重拟草案并重新确认，不追查作者。开工后的改约对照展示新版时的工作区复查，分清已授权的在途改动。任何时候都不得把开发后的实物当作开工原件。
- 范围未变可沿用原基线。范围变化时从能覆盖新旧范围的开工原件生成新版，核实新增范围的来源与完整性，保留历史和取消项遗留变化的核验依据。找不到可靠原件就记 `UNVERIFIED`。

## Python 常规路径

下例为核验范围内原件均可由 Git 复原的项目。替换路径、任务 ID、范围、版本和轮次。**拟约时只运行第一条，用户确认后只运行第二条**，其余按冻结、验收、交付节点分别执行。`B` 为基线命令输出的 `base`（整份基线 JSON 的 SHA-256，含范围），`H` 为本轮 F1 的 `overall`。验收员仅接收冻结标识、已确认的基线、H 和中性定位信息，不读 F1 明细。

```sh
python -B "K/scripts/fingerprint.py" baseline --root "P" --task demo --contract V1 --include src --exclude src/cache --deliverable src/cache/keep --git-head
python -B "K/scripts/fingerprint.py" check --root "P" --task demo --contract V1 --base B --start
python -B "K/scripts/fingerprint.py" F1 --root "P" --task demo --contract V1 --round 1 --base B
python -B "K/scripts/fingerprint.py" F2 --root "P" --task demo --contract V1 --round 1 --base B --expect H
python -B "K/scripts/fingerprint.py" F3 --root "P" --task demo --contract V1 --round 1 --base B --expect H
python -B "K/scripts/fingerprint.py" F4 --root "P" --task demo --contract V1 --round 1 --base B --expect H --verify-round
```

- `baseline` 的范围参数可重复，使用精确项目相对路径，不用通配符。默认纳入 `.`，排除项见下方口径。正式产物用 `--deliverable` 优先纳入，不得与本任务证据区重叠。任务 ID 和版本用安全单段名称，基线版本默认 V1。
- `--git-head` 固定当前提交，脚本批量核对原始字节。直接引用成功输出中的 `git_commit`、`path`、`base`、`overall` 等，不另读全量清单或逐文件复算。失败先诊断，不能去掉原件参数重试放行。
- `check --start` 比对成功才写入 `T/evidence/commander-start/start.json`，只登记一次，恢复时先核对已有标记。平时复查用 `check`，不写文件。凡 `original_checked=false` 都要另附原件复核证据。
- 确认停写后指挥官算 F1，用输出的 `changes`（状态、路径）核对授权和申报，不向验收员传明细。验收员查前算 F2、查后算 F3。F3、F4 不传 `--original`。轮次在同一任务内递增，改约不重置。
- 临交付由指挥官用 F4 `--verify-round` 同次核对本项目内前三份清单的任务、版本、范围、基线、轮次、阶段路径、时间顺序、结果与全部条目。须退出码 0 且 `round_verified=true`。`f2_original_checked=false` 时仍须有验收员另附的原件核准依据。该检查不判断用户授权、停写或技术验收结论。
- 完整清单的 `path` 相对 P。按阶段存入 `T/evidence/` 下的 `commander-baseline-<版本>/baseline.json`、`commander-R<轮次>/` 或 `review-R<轮次>/`，不覆盖旧记录。
- 退出码 `0` 表示命令成功；`matches` 只比整体值，不代替冻结标识或 `round_verified`。`1` 表示与预期值不同，F2–F4 不符时留存差异清单。`2` 表示执行失败或历史清单缺失、无效，核验未完成。失败时停止，不去掉 `--verify-round` 重试放行。

## 原件例外与版本变更

- 对无法用固定提交复原的文件，每个经确认无敏感内容且允许留存的文件加一次 `--preserve 相对文件名`。无 Git 时可逐项保留全部核验文件。副本存入基线分区的 `originals/<文件摘要>.bin`，该目录自带 Git 忽略规则。副本未加密，禁止提交或上传。脚本对常见敏感文件名和私钥的拦截不能代替人工判断。
- 也可在 `baseline`、`check` 和 F2 传 `--original 只读快照目录`，提供保留相对路径的完整开工树，不能和 Git 或逐文件留存选项混用。不传原件参数仅适用于另有独立复核方法的情形。
- 仅在尚未开工且必须重拟草案时，用 `baseline --contract V2 --baseline-version V1 --base B --redraft`，补齐范围与原件参数。开工后禁用 `--redraft`。
- 同范围改约，给 `check` 和 F1–F4 明确传 `--contract V2 --baseline-version V1 --base B`。旧版未分版本的历史清单用 `--baseline-version legacy`，沿用当时对 `.git` 的纳入或排除约定。
- 改范围时用 `baseline --contract V2 --baseline-version V1 --base B --original 只读快照目录` 并补齐新范围。脚本先核对快照与旧基线，新增范围内实物存在、原件缺失的路径须逐项核实。确有开工时不存在的依据才能加 `--absent 相对文件名`。之后使用 V2 和新的 `base`。
- 在途改约展示前用 `check` 取得当前 `overall`，查清相对基线的已有差异，确认后以 `check --expect 该值` 复核等待期间的变化。

## 统一复算口径（基线及 F1–F4）

1. 每次从项目根按约定范围重新枚举，目录递归含隐藏文件，默认排除根目录的 `.git`（目录或文件）、`.sweetagent/INDEX.md`、`.sweetagent/tasks/` 及明列排除项。正式交付路径优先纳入；不得以目录排除为由漏验。只计常规文件，不按申报筛选。路径相对项目根，以 `/` 分隔，不带前导 `./`，保留原名。遇链接等未定义类型、范围不明、证据缺失、读取失败或应算而无法复算，停止并记 `UNVERIFIED`。不一致须停验，不能改为跳过。
2. `SKIPPED` 时对照只读原件，记录增删改和依据，省略下列摘要计算。其余方式对文件原始字节算 SHA-256，所有摘要均为小写十六进制，缺失端写 `-`。取基线与实物路径并集，按路径 UTF-8 字节升序，每路径一项：新增 A（缺原件）、删除 D（缺现件）、修改 M（摘要不同）、未变 U（摘要相同）。改名按 D+A；算基线时两端都用开工原件。
3. 留存全量清单，逐项按 `状态 NUL 路径 NUL 原摘要 NUL 现摘要 NUL` 编码。字段为 UTF-8，NUL 是单个零字节，不另加空格或换行。直接串接所有项（空集为空字节串）算 SHA-256，得整体值。
