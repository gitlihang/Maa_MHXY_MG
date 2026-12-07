---
name: 接入 MaaFwApp 安卓壳工程
overview: 把 Maa_MHXY_MG 接入 MaaFwApp 安卓壳工程，输出可安装 APK：以 submodule 方式引入 Android/MaaFwApp，新增 profile 打包配方，统一 Android 侧 agent 与依赖来源，并接入 GitHub Actions（push 出 debug、tag 出签名 release、Mirror酱应用内更新）。
todos:
  - id: add-submodule
    content: 新增 Android/MaaFwApp 子模块（上游最新 main），并更新 .gitmodules 与 .gitignore
    status: pending
  - id: profile-recipe
    content: 用 [subagent:code-explorer] 核对最新配方字段，编写 Android/profile.yaml 并附 Android/README.md 操作步骤清单
    status: pending
    dependencies:
      - add-submodule
  - id: prepare-script
    content: 新增 tools/android/prepare_assets.py，同步 agent 与 CONTACT/LICENSE 进 assets，并入库 requirementsAndroid.txt
    status: pending
  - id: agent-android
    content: 改造 agent/main.py 增加 Android 分支：跳过 venv 与 pip，Toolkit 初始化容错
    status: pending
    dependencies:
      - prepare-script
  - id: ci-workflows
    content: 新增 android.yml 与 android-build.yml：push 出 debug、tag 出签名 universal release APK
    status: pending
    dependencies:
      - profile-recipe
      - prepare-script
      - agent-android
  - id: mirror-upload
    content: 扩展 mirrorchyan_release.yml 增加 APK 上传 job，并配置独立 mirrorchyanRid
    status: pending
    dependencies:
      - ci-workflows
---

## 用户需求
把 `Maa_MHXY_MG`（基于 MaaFramework 的桌面项目）接入 `Aliothmoon/MaaFwApp` 安卓壳工程，得到可安装的 APK；并输出一份可直接照做的操作步骤清单（M9A 已接入，可作为参考）。

## 产品概述
桌面端（MFAAvalonia / MXU）打包链路保持不变；新增独立 Android 出包链路：资源与 agent 在构建期打进 APK，用户在手机上通过 Shizuku/root 运行任务。

## 核心功能
- **壳工程引入**：以 Git 子模块（submodule）方式引入 MaaFwApp，外壳代码零改动，只增加打包配方与 CI。
- **打包配方**：指定资源根目录、进包白名单、应用包名/名称/图标、agent 启动参数、虚拟屏分辨率与前台模式、更新渠道。
- **agent 单一源**：以仓库根 `agent/` 为唯一代码来源，构建前自动同步进资源目录，不再维护第二份副本。
- **Android 运行适配**：agent 在 Android 上不得重建虚拟环境、不得联网 pip 安装依赖；模拟器/adb 相关逻辑静默降级。
- **CI 出包**：push/PR 产出可装机的 debug APK；打 `v*` 标签产出签名 release APK（universal 双 ABI）；产物归档并可上传 Mirror酱。
- **应用内更新**：APK 使用与桌面资源分开的 Mirror酱项目 ID，避免拉取到桌面包。
- **文档交付**：新增 Android 说明文档，按「前置环境 → 引入壳工程 → 配方 → 铺内核 → 打 agent → 出包 → 签名 → CI → 更新流」逐条列出操作步骤与常见错误。


## 技术选型
- 壳工程：`Aliothmoon/MaaFwApp`（Kotlin + Compose，Gradle 9.4.1 / AGP 9.2.1 / compileSdk 37 / minSdk 28），以 submodule 固定在 `Android/MaaFwApp`。
- 构建：JDK 21（AGP 9 下限为 17；若报 JVM 不兼容按 M9A 用 25）、Android SDK + NDK + CMake 3.22.1（`app` 有 `externalNativeBuild`，必须有 NDK）。
- 内核：`python scripts/setup_maa_framework.py --tag v5.13.0` 铺 `app/src/main/jniLibs`；agent 内核用 `MaaAgentCoreAndroid` 的 `3.13.15-maafw5.13.0`，**前后端必须同版本**，因此 Android 侧锁 5.13.0（与桌面 5.16.1 解耦）。
- agent 依赖：`python scripts/build_agent_bundle.py --out agent-dist --requirements requirementsAndroid.txt`，额外索引 `https://chaquo.com/pypi-13.1/`；原生扩展（Pillow 等）需把 `{bundle}/site-packages/chaquopy/lib` 加入 `LD_LIBRARY_PATH`。
- CI：GitHub Actions（ubuntu-latest），复用现有 secrets（`MirrorChyanUploadToken`），新增签名 secrets。

## 实施方案（已核实的硬约束，直接决定写法）
1. **PI 根是 `assets/`，不是仓库根**：`Android/profile.yaml` 用 `assets: ../assets`；`include` 用 Gradle `Sync` 的 include 模式，**相对 PI 根匹配，`../CONTACT` 这类越界路径匹配不到任何文件**（`PiAssetsConventionPlugin` 用的是单 `from(assetsDir)`）。所以 `CONTACT`/`LICENSE`/`logo.png` 必须有副本落在 `assets/` 内，靠构建前的准备脚本同步，而不是在 include 里写 `..`。
2. **`agent.sourceDir` 必须是 bundle 产物目录**（`<abi>/bundle/**` 会被展平进 `bundle.zip`），不是 agent 脚本目录；当前草稿里 `sourceDir: .../agent` 是错的。
3. **工作目录是资源解包根**，所以 `args` 应写 `[-u, agent/main.py]`（草稿里的 `./../agent/main.py` 会越出解包根）；且 `PYTHONPATH` 必须显式给（`{bundle}/site-packages/pure.zip:{bundle}/site-packages`），否则依赖不可导入。
4. **PI 的 `agent` 是单个对象**，因此 `agent.runtimes` 只能 1 条，`child_exec`/`child_args` 不参与；`agent.abi` 建议省略（等价 `["*"]`），否则 debug 只铺 arm64 时按声明的 x86_64 校验会直接失败。
5. **本版本只有 `build.debugAbi`**（`AndroidApplicationConventionPlugin` 里 release 硬编码 `arm64-v8a + x86_64`），所以不做 M9A 的 abi-split job：debug 单 ABI、release 单一 universal 双 ABI APK，命名 `Maa_MHXY_MG-android-universal-<tag>.apk`。
6. **`versionCode` = 子模块自身 `git rev-list --count HEAD`**（`GitVersion.kt`），主仓提交不会改变它 → 发布前必须 `git submodule update --remote Android/MaaFwApp`，否则同 versionCode 覆盖安装/应用内更新会失效。CI 必须 `fetch-depth: 0` + `submodules: recursive`。
7. **本地 `d:/codeWork/MaaFwApp` 是较早检出**：`BuildProfile.kt` 不解析 `display`/`update`/`logs`，`INTEGRATION.md` 也无这些字段；要支持 `display.foreground`、`update.mirrorchyanRid` 必须用上游最新 main，接入时以最新代码为准。
8. **`agent/main.py` 在 Android 会走错分支**：`sys.platform == "linux"` → `ensure_linux_venv_and_relaunch_if_needed()` 会创建 `.venv` 并 `os.execv` 重启（Android 上必失败并 `sys.exit(1)`）；`check_and_install_dependencies()` 会联网 `pip install`。必须加 Android 开关（例如环境变量 `MAA_ANDROID=1`，由 profile 的 `env` 注入；同时以 `MAAFW_BINARY_PATH` 兜底判断）。
9. **`Toolkit.init_option("./")` 在 Android 可能不可用**（依赖 MaaToolkit 库），需降级为 warning 而非致命；`render_mode_checker`/MuMu/adb 相关逻辑取不到 adb 时已自行 return，无需改。
10. **资源按 16:9 设计**（`docs/窗口运行教程.md` 推荐 1280×720@240；`agent/custom/sink/aspect_ratio.py` 非 16:9 直接中断任务），所以 `display.foreground: false` + 720P/1080P 预设最稳（手机真实屏幕多为 20:9，前台模式会被比例检查打断）。
11. **OCR 模型**已在 `assets/resource/base/model/ocr` 入库且被 git 跟踪（`resource/**` 即可覆盖），**不需要** M9A 的 `create-maa-project --update ocr-models` 步骤；`assets/MaaCommonAssets` 子模块不 include，避免重复 21MB。
12. **Mirror酱双流**：PI 的 `mirrorchyan_rid: Maa_MHXY_MG` 是桌面流，APK 必须用新 rid（如 `Maa_MHXY_MG_exec`）写在 `profile.update.mirrorchyanRid`，否则应用内更新会拉桌面包。

## 执行要点
- 打包体积：`exclude: ["**/__pycache__/**", "**/*.pyc", "agent/data/**"]`（Gradle 内置的 `__pycache__/**` 只匹配 PI 根一级，嵌套目录不会自动剔除，agent 下有 24 个 pyc）。
- CI 缓存：只缓存 `~/.gradle/caches`、`~/.gradle/wrapper` 与 `Android/MaaFwApp/.maafw`（内核）；**不要缓存 MaaFramework zip / jniLibs**，避免手动 `--tag` 被旧产物覆盖。
- 签名：`KEYSTORE_PATH/KEYSTORE_PASSWORD/KEY_ALIAS/KEY_PASSWORD` 以环境变量优先（`signingSetting` 里 env 覆盖 local.properties）；tag 构建缺 `KEYSTORE_BASE64` 直接 `::error::` 失败，非 tag 出未签名包并 warning。
- 自检：打包后用 `unzip -Z1` + `grep -Fxq` 校验 `lib/<abi>/{libMaaFramework.so,libMaaUtils.so,libMaaAndroidNativeControlUnit.so,libMaaAgentServer.so}`。
- 失败排查口径写进文档：`adb logcat -s MaaFw`，重点看 `MaaRunner: prepare failed: agent[n]:`。

## 目录结构（新增/修改）
```
Maa_MHXY_MG/
├── .gitmodules                          # [MODIFY] 新增 Android/MaaFwApp 子模块条目
├── .gitignore                           # [MODIFY] 新增 agent-dist/、assets/CONTACT、assets/LICENSE；移除对 requirementsAndroid.txt 的忽略（CI 需要）
├── Android/
│   ├── MaaFwApp/                        # [NEW/SUBMODULE] 指向 Aliothmoon/MaaFwApp（跟随上游 main，勿改外壳源码）
│   ├── profile.yaml                     # [NEW] 打包配方：assets: ../assets、include（interface.json/tasks/**/resource/**/agent/**/logo.png/CONTACT/LICENSE）、exclude（__pycache__/pyc/data）、agent(sourceDir: ../agent-dist, runtimes: bundle+bin/python3+args[-u, agent/main.py]+env)、logs、display(foreground:false + 720P/1080P)、update.mirrorchyanRid、app(id: mhxy / label / icon)
│   └── README.md                        # [NEW] 可照做的操作步骤清单：环境前置、submodule、配方字段含义、prepare 脚本、铺 .so、打 agent dist、local.properties、gradlew 出包、签名 secrets、CI 触发、Mirror酱 rid、常见错误对照
├── tools/android/
│   └── prepare_assets.py                # [NEW] 幂等准备脚本：agent/ -> assets/agent（排除 __pycache__/*.pyc/data）、CONTACT/LICENSE -> assets/、按白名单生成 requirementsAndroid.txt；支持 --check 只校验不写入
├── requirementsAndroid.txt              # [NEW] 入库的 Android 依赖清单（MaaFw==5.13.0 与 core 配对；MaaFw/numpy/StrEnum/MaaAgentBinary 由脚本自动过滤，可保留）
├── agent/main.py                        # [MODIFY] 增加 Android 分支：跳过 venv 重建与 pip 安装；Toolkit.init_option 容错为 warning；保持 chdir 到解包根以兼容现有相对路径
└── .github/workflows/
    ├── android.yml                      # [NEW] 调度器：push/PR（paths: Android/**、agent/**、assets/**、requirements*.txt、tools/android/**、两个 workflow 自身）/ workflow_dispatch(assemble)；concurrency；uses: ./.github/workflows/android-build.yml + secrets: inherit
    ├── android-build.yml                # [NEW] workflow_call：checkout(fetch-depth 0, submodules recursive) → setup-java → setup-android → sdkmanager(ndk;29.0.13113456, cmake;3.22.1, 按需 platforms;android-37) → 缓存 gradle/.maafw → setup-python 3.13 → prepare_assets.py → setup_maa_framework.py --tag v5.13.0 --abi ... → build_agent_bundle.py --out agent-dist --requirements requirementsAndroid.txt → 写 local.properties(sdk.dir/pi.profile/build.debugAbi=arm64-v8a) → 解码 keystore → gradlew clean assembleDebug|assembleRelease → 改名+so 自检 → upload-artifact；tag 时 gh release upload --clobber
    └── mirrorchyan_release.yml          # [MODIFY] 新增 android job：filetype latest-release、filename "Maa_MHXY_MG-android-*"、mirrorchyan_rid 指向 APK 专用 rid（os/arch 取值以 Mirror酱 action 文档+控制台为准）
```

## 关键代码结构
Android 侧启动分支（`agent/main.py`，与现有 `ensure_linux_venv_and_relaunch_if_needed` / `check_and_install_dependencies` 协作）：
```python
IS_ANDROID = bool(os.environ.get("MAA_ANDROID")) or bool(os.environ.get("MAAFW_BINARY_PATH"))

def ensure_linux_venv_and_relaunch_if_needed() -> None:
    if IS_ANDROID:            # Android 是 "linux"，但没有 venv/pip 能力
        return
    ...  # 原有逻辑保持不变

def check_and_install_dependencies() -> None:
    if IS_ANDROID:            # 依赖已在 APK 的 bundle 里，禁止联网安装
        logger.info("Android：跳过 pip 依赖安装")
        return
    ...  # 原有逻辑保持不变
```


## Agent Extensions
### SubAgent
- **code-explorer**
  - Purpose: 核对上游 `Aliothmoon/MaaFwApp` 最新版对 `display`/`update`/`logs` 配方字段的解析位置与 Gradle 任务名（本地 `d:/codeWork/MaaFwApp` 是较早检出，缺少这些字段），确保配方不会写出被静默忽略的配置。
  - Expected outcome: 明确当前 submodule 固定到哪个提交、哪些配方字段生效、可用于 CI 的 gradle 任务（`verifyReleaseResources`、`syncPiAssets`、`syncAgentAssets`）是否存在。
