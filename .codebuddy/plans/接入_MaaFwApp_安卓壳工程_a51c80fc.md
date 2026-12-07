---
name: 接入 MaaFwApp 安卓壳工程
overview: 项目已扁平化（删除了 assets/，PI 根变为仓库根）：以 submodule 引入 Android/MaaFwApp，写一份 profile 打包配方、适配 agent 的 Android 分支、新增 APK 构建 CI（push 出 debug、tag 出签名 universal release），并接入 Mirror酱独立更新流。
todos:
  - id: submodule-setup
    content: 引入 Android/MaaFwApp 子模块，调整 .gitignore，并把 requirementsAndroid.txt 改为入库维护
    status: completed
  - id: agent-compat
    content: 改造 agent：Android 跳过 venv/pip、Toolkit 容错、LocalStorage 落到 debug/storage、tayin 条件导入
    status: completed
  - id: profile-recipe
    content: 用 [subagent:code-explorer] 复核上游字段与 Gradle 任务后定稿 Android/profile.yaml 打包配方
    status: completed
    dependencies:
      - submodule-setup
  - id: ci-workflows
    content: 新增 android.yml 与 android-build.yml：push 出 debug、tag 出签名 universal APK 并附 Release
    status: completed
    dependencies:
      - submodule-setup
      - agent-compat
      - profile-recipe
  - id: mirror-and-docs
    content: 扩展 mirrorchyan_release.yml 上传 APK，并编写 Android/README.md 操作步骤清单
    status: completed
    dependencies:
      - ci-workflows
---

# 接入 MaaFwApp 安卓壳工程

## 产品概述
本项目（`Maa_MHXY_MG`，基于 MaaFramework 的「梦手」自动化资源项目）已完成目录扁平化重构（删除 `assets/`，`interface.json` 直接在仓库根），现在需要接入 `Aliothmoon/MaaFwApp` 安卓通用 GUI 壳工程，使资源可以在手机上以 APK 形式安装并运行。桌面端（MFAAvalonia / MXU）打包链路保持不变。

## 核心功能
- **壳工程引入**：以 Git 子模块方式引入 MaaFwApp 到 `Android/MaaFwApp`，不改动外壳源码；升级只需更新子模块提交。
- **打包配方**：一份配方文件声明资源根目录、进包白名单、排除项、应用包名/名称/图标、agent 启动方式与运行时环境、虚拟屏分辨率、更新渠道。
- **依赖双清单（公共源 + 覆盖项）**：`requirements.txt` 是公共源；`requirementsAndroid.txt` 只写与桌面不同版本的覆盖项，不重复公共项。
- **agent 单一来源**：继续以仓库根 `agent/` 作为唯一代码来源，构建期直接打进 APK，不产生第二份副本。
- **Android 端运行适配**：agent 在手机上不得创建虚拟环境、不得联网 pip 安装依赖；可选依赖缺失时降级而不是崩溃；运行期产生的持久数据（坐标记录、计数、存储）不得落在会被随包替换的目录里。
- **CI 出包 + 发布开关**：推送与 PR 产出可安装的 debug APK；打 `v*` 标签产出已签名 release APK（双 ABI 合一的通用包），并附到 GitHub Release。可用一个仓库变量随时「本次不发 Android 版」。
- **应用内更新**：APK 使用与桌面资源分开的 Mirror 酱项目 ID，避免更新时拉到桌面包。
- **操作文档**：新增 Android 接入说明，按「前置环境 → 引入子模块 → 配方 → 铺内核 → 打 agent 运行时 → 本地出包 → 签名 → CI/开关 → 更新流 → 常见错误」逐条列出可照做的步骤。

## 视觉与体验
APK 界面完全由 MaaFwApp 外壳提供（无自研 UI 改动）：首启弹窗展示项目说明、联系与许可；主界面按 `interface.json` 渲染任务列表、选项与预设；后台模式通过虚拟屏运行，支持悬浮球、通知进度与定时任务。本方案不涉及新的界面设计。

## 技术选型
- **壳工程**：`Aliothmoon/MaaFwApp`（Kotlin + Compose + Gradle Kotlin DSL 多模块 + 约定插件），以子模块固定在 `Android/MaaFwApp`，跟随上游 `main` 最新提交。
- **构建工具**：Gradle Wrapper（随子模块）、Android SDK + **NDK/CMake**（`app` 模块含 `externalNativeBuild`，缺 NDK 无法出包）、JDK 版本以子模块 `gradle/libs.versions.toml` 为准（AGP 9 系下限 17，M9A 实测 25）。
- **agent 运行时**：CPython 由 `MaaAgentCoreAndroid` 提供，无需自建解释器；依赖叠加使用 `scripts/build_agent_bundle.py`，输入 = `requirements.txt`（公共）+ `requirementsAndroid.txt`（覆盖项）+ `--exclude opencv-python-headless --exclude scikit-image`，产出 `<abi>/bundle/` 与 `<abi>/jniLibs/`。
- **CI**：GitHub Actions（`ubuntu-latest`），复用现有 `MirrorChyanUploadToken`，新增签名相关 secrets，并由仓库变量 `ENABLE_ANDROID` 控制是否出包/发布。

## 实施方案

### 整体策略
沿用 M9A 已验证的「submodule + 配方 + 可复用工作流」结构，但按本项目重构后的目录形态**大幅简化**：`interface.json`、`agent/`、`resource/`、`tasks/`、`CONTACT`、`LICENSE`、`logo.png` 全部已在仓库根（即 Project Interface 根），配方 `include` 白名单可直接命中，**不需要任何准备脚本**。

### 关键决策与理由
1. **`assets: ..`**（相对 `Android/profile.yaml`）：指向仓库根，语义与 M9A 完全一致。
2. **`include` 用显式白名单**（`interface.json`、`logo.png`、`CONTACT`、`LICENSE`、`tasks/**`、`resource/**`、`agent/**`）：根的 `MaaCommonAssets`（实测 430MB）、`docs`（6.4MB）、`debug`（5.1MB）、`deps`、`install`、`structure.txt`、子模块 `Android/**` **绝不能进包**，白名单同时避免「包把自己打进去」的递归。
3. **`exclude` 兜底体积与卫生**：`**/__pycache__/**`、`**/*.pyc`（实测 6 个 `__pycache__`、24 个 pyc；Gradle 内置规则只匹配根一级）、`agent/data/**`。
4. **`agent.sourceDir` 指向 bundle 产物目录**（`Android/agent-dist`），非 agent 脚本目录；`runtimes[0]` = `bundle` + `bin/python3` + `args: [-u, agent/main.py]`（工作目录是资源解包根）。`env` 必须显式给 `PYTHONHOME/PYTHONPATH/LD_LIBRARY_PATH/MAAFW_BINARY_PATH`，并注入 `MAA_ANDROID=1`。
5. **省略 `agent.abi`**（等价 `["*"]`）：debug 只铺 `arm64-v8a` 时不会因声明 `x86_64` 而校验失败；实际 ABI 由 `build_agent_bundle.py --abi` 与 `local.properties` 的 `build.debugAbi` 对齐。
6. **只做 universal release，不做 abi-split**：外壳 release 固定 `arm64-v8a + x86_64`、只暴露 `build.debugAbi`；APK 命名 `<prefix>-android-universal-<tag>.apk`（通用包不能带 ABI 标记）。
7. **`display.foreground: false` + 16:9 预设**（1280×720@240、1920×1080@280）：`agent/custom/sink/aspect_ratio.py` 对非 16:9 直接 `post_stop`，手机多为 20:9。
8. **Mirror 酱双流分离**：`interface.json` 的 `mirrorchyan_rid: Maa_MHXY_MG` 是桌面流，配方 `update.mirrorchyanRid` 另设 APK 专用 rid（如 `Maa_MHXY_MG_exec`）。
9. **依赖清单策略 = 双清单（公共 + 覆盖项，已确认选用）**：
   - `requirements.txt` 保持为桌面运行与打包的**公共源**（已含 `scikit-image==0.24.0` pin）。
   - `requirementsAndroid.txt` **只写覆盖项**（与桌面不同版本、或 Android 需要特换的包），默认近乎空文件 + 注释，不再复制公共项；当前内容（7 项全量、`MaaFw==5.16.1`）需改写。
   - 依据（`build_agent_bundle.py` 已核实）：`maafw`/`numpy`/`StrEnum` 由内核 `provides` 提供并被丢弃（工程 pin 只会打出 `core ships X` 噪音）；`MaaAgentBinary` 命中 `DEVICE_DROP`；marker 按构建机求值（`; sys_platform != 'android'` 在 CI 上恒真，无效）；`-r` 嵌套会直接 `SystemExit`。所以「重复列公共项」只会误导，无法真正统一。
   - Android 侧无法安装的两个包由 CI 的 `--exclude` 承担（`opencv-python-headless`、`scikit-image`，两者都无 Android 轮子，后者还拖 `scipy`）。
10. **出包开关（新增需求）**：用仓库变量 `ENABLE_ANDROID` 控制——**未设置或 `true` = 正常构建发布；`false` = 完全跳过 APK 构建与 Mirror 酱上传**。不需要改代码/删文件，只需在 `Settings → Secrets and variables → Actions → Variables` 改一行；两个工作流内都写注释说明该开关与取值语义。
11. **`requirements.txt` 中 `scikit-image==0.24.0` 已 pin**（桌面打包稳定性）；Android 侧该行被 `--exclude` 排除。

### 关键适配（必须改的代码，均已核实）
1. `agent/main.py`：Android 的 `sys.platform` 同样是 `linux`，会进入 `ensure_linux_venv_and_relaunch_if_needed()` 建 `.venv` 并 `os.execv` 重启（必然失败 `sys.exit(1)`），`check_and_install_dependencies()` 还会联网 `pip install`。必须加 Android 开关短路这两个函数（`MAA_ANDROID` 优先、`MAAFW_BINARY_PATH` 兜底）。
2. `agent/main.py` 的 `Toolkit.init_option("./")`：APK 内无 MaaToolkit 原生库，改为可选初始化（失败仅 warning）。
3. `agent/custom/action/__init__.py`：`tayin` 的条件导入**用户已加，但仍有一个 bug**——`except ImportError` 分支里直接用了 `logger`，而本模块没有导入它，Android 上会从 `ImportError` 变成 `NameError`，agent 依旧起不来。需补 `from utils import logger`（与 `count.py` 等模块的写法一致），再保留降级 warning。`tayin.py` 自身无需改动（`cv2/skimage` 在 Android 不可用，仅「拓印」任务降级）。
4. `agent/utils/utils.py` 的 `LocalStorage` 把数据写到 `<repo>/agent/data/`，而 MaaFwApp 更新会整体替换包内根级条目（`agent/` 等），**数据会丢失**；Android 下改写到 `debug/storage/`（`debug/` 不在包内，跨更新保留，且不与日志收集规则冲突）。
5. 骨架里的 `runtimes` 只有 1 条，因为 `interface.json` 的 `agent` 是**单个对象**；`child_exec`/`child_args` 在 Android 不参与命令行，`interface.json` 无需为 Android 另写分支。

### 性能与可靠性
- 缓存只放 `~/.gradle/caches`、`~/.gradle/wrapper`、`Android/MaaFwApp/.maafw`；**不缓存 MaaFramework zip 与 jniLibs**，避免手动 `--tag` 被旧产物覆盖。
- APK 体积：资源约 30MB（OCR 模型 21MB 必需）+ agent 0.4MB + Python bundle；白名单 + `exclude` 把 430MB 的 `MaaCommonAssets` 彻底挡在包外。
- `versionCode` 来自子模块自身 `git rev-list --count HEAD`，主仓提交不改变它 → checkout 必须 `fetch-depth: 0` + `submodules: recursive`，发版前 `git submodule update --remote Android/MaaFwApp`，否则同版本号导致覆盖安装/应用内更新失效。
- 出包后自检 `lib/<abi>/{libMaaFramework.so, libMaaUtils.so, libMaaAndroidNativeControlUnit.so, libMaaAgentServer.so}`。

### 避免技术债
- 桌面端链路（`requirements.txt`、`tools/install*.py`、`install.yml`、MFAA/MXU）保持可用；`requirements.txt` 只做 pin 级改动。
- 新增能力只落在 `Android/` + 独立工作流 + agent 内的平台分支，不引入新的资源管理机制。

## 架构设计
```mermaid
flowchart LR
  A[仓库根 = PI 根<br/>interface.json / resource / tasks / agent] -->|profile.yaml 白名单| B[Gradle syncPiAssets]
  C[Android/agent-dist<br/>build_agent_bundle.py 产物] -->|profile agent.sourceDir| D[Gradle syncAgentAssets]
  E[setup_maa_framework.py<br/>MAA-android-*.zip] --> F[app/src/main/jniLibs]
  B --> G[assembleDebug / assembleRelease]
  D --> G
  F --> G
  G --> H[APK 自检 + artifact]
  H --> I{tag?}
  I -->|是| J[签名 + GitHub Release]
  I -->|否| K[debug APK artifact]
  J --> L{ENABLE_ANDROID != 'false'?}
  L -->|是| M[Mirror 酱 APK 流]
```

## 目录结构
```
Maa_MHXY_MG/
├── .gitmodules                          # [MODIFY] 新增 [submodule "Android/MaaFwApp"]
├── .gitignore                           # [MODIFY] 「本地打包app环境」段移除 requirementsAndroid.txt；新增 Android/agent-dist/
├── requirements.txt                     # [KEEP] 公共源（已含 scikit-image==0.24.0）
├── requirementsAndroid.txt              # [MODIFY] 改为「覆盖项」清单：只写与桌面不同版本的包 + 注释说明被内核/脚本处理掉的包；从 .gitignore 移除并入库
├── Android/
│   ├── MaaFwApp/                        # [NEW/SUBMODULE] 上游壳工程，禁止改其源码
│   ├── profile.yaml                     # [NEW] 打包配方（骨架见下）
│   ├── agent-dist/                      # [GITIGNORED] build_agent_bundle.py 输出
│   └── README.md                        # [NEW] 操作步骤清单 + 开关说明 + 常见错误对照
├── agent/
│   ├── main.py                          # [MODIFY] Android 判定 + 短路 venv/pip + Toolkit 容错
│   ├── utils/utils.py                   # [MODIFY] LocalStorage：Android → <workdir>/debug/storage
│   └── custom/action/__init__.py        # [MODIFY] 已有 try/except，补 from utils import logger
└── .github/workflows/
    ├── android.yml                      # [NEW] 调度器：push/PR paths 过滤 + workflow_dispatch(assemble=debug|release)；job 级 if: vars.ENABLE_ANDROID != 'false'
    ├── android-build.yml                # [NEW] workflow_call：checkout(fetch-depth 0, submodules recursive) → setup-java → setup-android → sdkmanager(ndk/cmake/platform) → 缓存 → setup-python 3.13 → setup_maa_framework.py --abi --tag → build_agent_bundle.py --requirements requirements.txt --requirements requirementsAndroid.txt --exclude opencv-python-headless --exclude scikit-image → 写 local.properties → 解码 keystore → gradlew clean assembleDebug|assembleRelease → 改名 + .so 自检 → upload-artifact →（tag）gh release upload
    └── mirrorchyan_release.yml          # [MODIFY] 新增 android job（if: vars.ENABLE_ANDROID != 'false'）：uploading-action@v1、filetype latest-release、filename "Maa_MHXY_MG-android-*"、独立 rid
```

## 关键代码结构
配方骨架（`Android/profile.yaml`）——字段名须按上游最新 `pi-profile.sample.yaml` 复核后定稿：
```yaml
assets: ..
include:
  - interface.json
  - logo.png
  - CONTACT
  - LICENSE
  - tasks/**
  - resource/**
  - agent/**
exclude:
  - "**/__pycache__/**"
  - "**/*.pyc"
  - agent/data/**
app:
  id: mhxy
  label: Maa_MHXY_MG
  icon: logo.png
display:
  foreground: false
  presets:
    - label: 720P
      width: 1280
      height: 720
      dpi: 240
    - label: 1080P
      width: 1920
      height: 1080
      dpi: 280
agent:
  sourceDir: agent-dist
  runtimes:
    - location: bundle
      executable: bin/python3
      name: py-agent
      args: [-u, agent/main.py]
      env:
        MAA_ANDROID: "1"
        PYTHONHOME: "{bundle}/prefix"
        PYTHONPATH: "{bundle}/site-packages/pure.zip:{bundle}/site-packages"
        LD_LIBRARY_PATH: "{bundle}/prefix/lib:{bundle}/site-packages/chaquopy/lib:{nativeLibs}"
        MAAFW_BINARY_PATH: "{nativeLibs}"
update:
  mirrorchyanRid: Maa_MHXY_MG_exec
```

依赖清单（覆盖项形态）：
```text
requirements.txt          # 公共源：loguru / MaaAgentBinary / MaaFw==5.16.1 / numpy / pillow /
                          #          StrEnum / requests / opencv-python-headless==4.10.0.84 / scikit-image==0.24.0
requirementsAndroid.txt   # 仅覆盖项，默认只留注释；示例：
                          #   # maafw / numpy / StrEnum 由 MaaAgentCoreAndroid 内核提供（脚本丢弃工程 pin）
                          #   # MaaAgentBinary 在设备上无意义（DEVICE_DROP）
                          #   # opencv-python-headless / scikit-image 无 Android 轮子，由 CI --exclude 排除
                          #   pillow==11.0.0        # 需要锁版本时才写
```

CI 开关（两个工作流都要加注释）：
```yaml
# 仓库变量 ENABLE_ANDROID：未设置或 true = 构建并发布 APK；false = 完全跳过
# 切换位置：Settings → Secrets and variables → Actions → Variables
jobs:
  build-android:
    if: vars.ENABLE_ANDROID != 'false'
    uses: ./.github/workflows/android-build.yml
```

agent 平台开关（`agent/main.py`）：
```python
IS_ANDROID = bool(os.environ.get("MAA_ANDROID")) or bool(os.environ.get("MAAFW_BINARY_PATH"))

def ensure_linux_venv_and_relaunch_if_needed() -> None:
    if IS_ANDROID:  # Android 是 linux，但没有 venv/pip 能力
        return
    ...  # 原有实现不动

def check_and_install_dependencies() -> None:
    if IS_ANDROID:  # 依赖已在 APK 的 bundle 内
        return
    ...  # 原有实现不动
```

## Agent Extensions
### SubAgent
- **code-explorer**
  - 用途：核对 `Android/MaaFwApp` 最新上游代码中配方字段的真实解析位置（`assets/include/exclude/app/display/agent/update/logs`）、可用 Gradle 任务名（`verifyReleaseResources`、`syncPiAssets`、`syncAgentAssets`、`syncAgentJniLibs`）与 `setup_maa_framework.py` / `build_agent_bundle.py` 的实际参数，避免写出被静默忽略或名称不符的配置。
  - 预期产出：字段是否生效、任务名与参数是否一致、`versionCode` 来源、`gradle/libs.versions.toml` 的 JDK/compileSdk/NDK 版本，用于定稿 `profile.yaml` 与 CI 参数。
