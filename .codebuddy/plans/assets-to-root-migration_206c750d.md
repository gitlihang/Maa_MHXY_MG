---
name: assets-to-root-migration
overview: 将 assets/ 目录下的资源（resource、tasks、interface.json、logo.png、MaaCommonAssets 子模块）整体上移到项目根目录并删除 assets/，同步修复 6 处引用与隐性相对路径依赖，保证开发模式、tools 打包脚本、GitHub Actions CI 与 JSON schema 校验全部正常。
todos:
  - id: baseline-and-move
    content: 建立提交基线，用 git mv 将 resource、tasks、interface.json、logo.png、MaaCommonAssets 迁至根并删除 assets/config 与 assets/debug
    status: completed
  - id: submodule-fix
    content: 更新 .gitmodules 的 path 为 MaaCommonAssets，执行 submodule sync 与 absorbgitdirs 校正元数据
    status: completed
    dependencies:
      - baseline-and-move
  - id: interface-and-build-scripts
    content: 修正 interface.json 的 child_args，以及 tools/configure.py、install.py、install_mxu.py 中的 assets 路径段
    status: completed
    dependencies:
      - baseline-and-move
  - id: agent-and-editor-config
    content: 调整 agent/main.py 的 interface 探测分支，并更新 .vscode/settings.json 的 JSON schema fileMatch
    status: completed
    dependencies:
      - baseline-and-move
  - id: ci-workflows
    content: 更新 check.yml 与 install.yml 的触发路径、check_resource 目标与 logo.png 图标路径，保持发版产物 assets 目录不变
    status: completed
    dependencies:
      - baseline-and-move
  - id: docs-and-gitignore
    content: 更新 docs/二次开发.md 的资源位置与脚本命令，清理 .gitignore 中 assets 相关遗留行
    status: completed
    dependencies:
      - baseline-and-move
  - id: verify-and-package
    content: 用 [subagent:code-explorer] 做残留引用全量扫描，再依次验证 configure、install、check_resource 与子模块状态并记录回滚点
    status: completed
    dependencies:
      - submodule-fix
      - interface-and-build-scripts
      - agent-and-editor-config
      - ci-workflows
      - docs-and-gitignore
---

## 用户需求
将项目 `assets/` 目录中的全部内容上移到项目根目录，迁移后 `assets/` 完全删除，且所有资源引用路径同步更新，开发运行与 CI 打包流程不受影响。

## 功能内容
- 迁移对象：`assets/resource/`（base、9game、NeteaseServer、mac，含 389 张图、45 个 pipeline json、OCR 模型）、`assets/tasks/`（41 个 json + preset）、`assets/interface.json`、`assets/logo.png`、`assets/MaaCommonAssets/`（git 子模块）。
- 目标布局：根目录直接出现 `resource/`、`tasks/`、`interface.json`、`logo.png`、`MaaCommonAssets/`，与已有 `agent/`、`docs/`、`tools/`、`config/`、`debug/` 平级共存。
- 已确认决策：子模块随迁并保留子模块机制；`assets/config` 与 `assets/debug` 属运行时残留直接删除；迁移用 `git mv` 保留历史；不保留兼容软链接。

## 核心功能
1. 资产目录清单梳理：标注每个子目录/文件用途与引用位置，区分跟踪文件与未跟踪运行时产物。
2. 迁移与共存规则：根目录无同名冲突；`config/`、`debug/` 为被忽略的运行时目录，迁移后由运行时自动重建；`install/`、`deps/` 为构建产物不参与迁移。
3. 引用点同步修复：构建脚本（configure/install/install_mxu）、agent 开发模式探测、CI 工作流触发路径与图标路径、IDE JSON schema 映射、子模块声明、开发文档。
4. 隐性依赖修正：`interface.json` 的 `agent.child_args` 由 `./../agent/main.py` 改为 `./agent/main.py`。
5. 打包与 CI 影响分析：资源路径相对性、`paths` 触发过滤、图标生成、增量复制导致的陈旧文件残留。
6. 分阶段可回滚执行与验证清单：每阶段独立提交，回滚用 revert 或 reset；最终做残留引用扫描、脚本执行、子模块状态与打包验证。


## 技术栈
沿用项目现有技术栈，不引入新技术：Python 3（pathlib、shutil）实现的 `tools/` 构建脚本、MaaFramework ProjectInterface V2（`interface.json`）、Git 子模块、GitHub Actions、VS Code JSON schema 配置。项目为 MaaFramework 资源项目，**不存在前端构建工具（无 package.json、无 webpack/vite）**，故"打包工具配置/公共路径/缓存策略"全部落在 CI 工作流与 `tools/*.py` 语境中。

## 实现思路
以"移动一次、引用一次性收敛"为原则：先用 `git mv` 保留历史地把 5 个条目搬到根，再集中修改 6 类引用点，最后统一验证。全程按 3 个可独立提交的阶段推进，任一阶段可用 `git revert` 或 `git reset --hard` 回到迁移前状态。

关键决策：
- **路径解析基准不变**：`interface.json` 的 `resource[].path` 与 `import[]` 均相对界面文件所在目录解析，`resource/`、`tasks/` 整体搬迁后内容零改动，避免 491 个文件的正则改写风险。
- **仅修正真正会错的相对路径**：`agent.child_args` 原本靠"界面文件位于 assets 内、向上跳一层"命中 `agent/main.py`，迁移后必须改为 `./agent/main.py`，否则 agent 子进程启动失败。
- **子模块按 Git 规范移动**：先改 `.gitmodules` 的 `path`，再 `git mv`，随后 `git submodule sync --recursive` 与 `git submodule absorbgitdirs` 同步元数据；CI 的 `submodules: true` 检出依赖该 path。
- **CI 触发过滤显式覆盖新路径**：`paths` 若漏改会造成资源改动不触发检查与发版的静默故障，故逐条改为 `resource/**`、`tasks/**`、`interface.json`、`logo.png`，同时保留 `**.py` 与工作流自身路径。
- **区分同名但语义不同的路径**：`install.yml` 发版阶段 `path: assets`、`cd assets`、`files: assets/*` 以及 `install/Assets` 是产物临时目录与客户端自带资源目录，与源码 `assets/` 无关，必须保持不变。

## 实施要点
- 顺序约束：先建立提交基线（`git status` 确认当前 `.gitignore` 本地改动），再迁移，避免未跟踪产物混入提交。
- 不可迁移内容：`assets/config/`、`assets/debug/` 未跟踪且为 cwd=assets 时的 maafw 运行时产物，直接删除；根目录 `config/`、`debug/` 已被 `.gitignore` 的 `config`、`debug` 规则覆盖，无需新增规则。
- 移植后仍需检查 `tools/configure.py` 的营养：它会把子模块 `MaaCommonAssets/OCR/ppocr_v6/small` 覆盖到 `resource/base/model/ocr`（同名跟踪文件会被重写），验证时需确认 `git status` 无意外改动，必要时以 `git checkout --` 复原。
- 既有行为保持不变（本次不做优化）：`python/main.py` 中 `read_interface_version()` 迁移后命中根 `interface.json` 但无 `version` 字段，仍返回 `unknown`，pip 依赖检查行为与迁移前一致；移除 `assets` 兜底分支即可，不改变判断语义。
- 缓存/陈旧文件风险：`install.py` 与 `install_mxu.py` 使用 `copytree(dirs_exist_ok=True)` 增量复制，旧 `install/resource`、`install/tasks` 会残留已删除文件。本地验证前清理 `install/resource`、`install/tasks` 即可；不改脚本语义以控制影响面。
- 日志与可观测性：`agent` 分支移除后不再输出"当前处于开发模式"，属于日志文案变化，非功能变化，无需额外日志补偿。
- 影响面控制：仅改路径，不改 pipeline 判定逻辑、不改 tasks 定义、不改 agent 业务代码，不触碰 `docs/img`、`README.md` 中的图片引用。

## 架构设计
本任务是仓库布局重排（Repository Layout Refactor），无新增模块，不引入新架构模式。影响链路为：

```mermaid
graph LR
  A[根 interface.json] --> B[resource 与 tasks]
  A --> C[agent/main.py 子进程]
  B --> D[tools/configure.py 拷贝 OCR 模型]
  B --> E[tools/install.py 与 install_mxu.py 打包]
  F[MaaCommonAssets 子模块] --> D
  G[.github workflows] --> D
  G --> E
  H[.vscode settings.json] --> A
  H --> B
```

要点：
- 单一事实来源仍是根 `interface.json`，开发模式（MaaPiCli/MFAA 直接读根目录）与安装模式（复制到 `install/`）共用同一份声明。
- `tools/` 脚本以 `Path(__file__).parent.parent` 为根，改为直接拼接根下目录，去掉 `assets` 中间段，保持"脚本从任意 cwd 调用均可用"的既有特性。

## 目录结构
迁移后根布局与涉及文件（MOVE 表示用 git mv）：

```
d:/codeWork/Maa_MHXY_MG/
├─ interface.json                 # [MOVE] 原 assets/interface.json；[MODIFY] agent.child_args 改为 ./agent/main.py
├─ logo.png                       # [MOVE] 原 assets/logo.png，CI 转 ICO 的输入
├─ resource/                      # [MOVE] 原 assets/resource，内容零改动
│  ├─ base/  (default_pipeline.json, pipeline/45 json, image/389 png, model/ocr/)
│  ├─ 9game/pipeline/{start,stop}.json
│  ├─ NeteaseServer/pipeline/{start,stop}.json
│  └─ mac/pipeline/ClickkeyChangeClick.json
├─ tasks/                         # [MOVE] 原 assets/tasks，41 个 json 与 preset/，内容零改动
├─ MaaCommonAssets/               # [MOVE] 子模块；.gitmodules 的 path 同步改为 MaaCommonAssets
├─ tools/
│  ├─ configure.py                # [MODIFY] 去掉 assets 段：根下 MaaCommonAssets 到 resource/base/model/ocr
│  ├─ install.py                  # [MODIFY] 三处 working_dir/"assets"/... 改为根下 resource、tasks、interface.json
│  └─ install_mxu.py              # [MODIFY] 同 install.py 的三处
├─ agent/
│  └─ main.py                     # [MODIFY] read_interface_version 移除 assets/interface.json 兜底分支
├─ .github/workflows/
│  ├─ check.yml                   # [MODIFY] paths 触发路径；check_resource 目标改为 ./resource/base/
│  └─ install.yml                 # [MODIFY] paths 触发路径；三处 assets/logo.png 改为 logo.png；发版阶段 assets 产物目录保持不变
├─ .vscode/settings.json          # [MODIFY] fileMatch 改为 /resource/**/*.json、/interface.json、/tasks/**/*.json
├─ .gitmodules                    # [MODIFY] path = MaaCommonAssets
├─ .gitignore                     # [MODIFY] 清理 assets 相关遗留行（config、debug、install、deps 规则保留）
└─ docs/二次开发.md                # [MODIFY] 更新资源位置与脚本调用路径说明
```

## 关键结构
`interface.json` 中唯一需要语义修正的片段：

```json
"agent": {
    "child_exec": "python",
    "child_args": ["./agent/main.py", "-u"]
}
```

`tools/configure.py` 路径基准改为：

```python
root_dir = Path(__file__).parent.parent
# 源：root_dir / "MaaCommonAssets" / "OCR" / "ppocr_v6" / "small"
# 目标：root_dir / "resource" / "base" / "model" / "ocr"
```


### SubAgent
- **code-explorer**
  - Purpose: 在迁移完成后做一次全仓库引用残留扫描（"very thorough"），确认 `.py`、`.json`、`.yml`、`.md`、`.vscode` 中不存在指向旧 `assets/...` 的路径，并交叉核对 `interface.json` 的 `import[]` 与实际 `tasks/` 文件一一对应。
  - Expected outcome: 输出残留引用清单（目标为空或仅剩合理注释/无关产物目录），以及 tasks 导入项的缺失/多余核对结论，作为验证关卡放行依据。
