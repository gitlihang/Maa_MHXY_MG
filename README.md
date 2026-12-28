<!-- markdownlint-disable MD033 MD041 -->
<p align="center">
  <img alt="LOGO" src="./docs/img/logo.png" width="220" />
</p>

<div align="center">

# MAA_MHXY_MG

![GitHub stars](https://img.shields.io/github/stars/gitlihang/Maa_MHXY_MG?style=flat-square)
![GitHub release](https://img.shields.io/github/v/release/gitlihang/Maa_MHXY_MG?style=flat-square)
![License](https://img.shields.io/github/license/gitlihang/Maa_MHXY_MG?style=flat-square)

基于 MaaFramework 的“梦手”自动化助手，结合图像识别与模拟控制，帮助完成高频日常与部分周常任务。

</div>

## 目录
- [项目简介](#项目简介)
- [功能列表](#功能列表)
- [教程文档](#教程文档) 
- [鸣谢](#鸣谢)
- [免责声明](#免责声明)
- [沟通交流](#沟通交流)
- [赞助](#赞助)

## 项目简介

`MAA_MHXY_MG` 是一个面向“梦手”的项目，依托 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 实现。



> <b>重点说明：由于 69 级以下账号操作逻辑不同，部分功能对低等级小号的适配仍存在兼容性不足。</b>


## 功能列表

已完成的代表性功能包括：
- 签到、师门、秘境等日常任务
- 周长任务中的多项内容

完整功能明细请查看：[功能列表](./docs/功能列表.md)

## 教程文档

- [窗口运行教程](./docs/窗口运行教程.md)
- [CMD 运行教程](./docs/CMD运行教程.md)
- [功能列表](./docs/功能列表.md)

### 桌面版更新

**旧版 MXU（棉絮）用户**请先取消待安装的更新。若安装目录的 `interface.json` 中
`mirrorchyan_rid` 是 `Maa_MHXY_MG`，内置更新可能安装 MFAA（阿瓦隆）。
请备份配置，从 [Releases](https://github.com/gitlihang/Maa_MHXY_MG/releases) 手动下载已修复的同架构
`-MXU.zip` 或 `-MXU.tar.gz`，解压到新目录。已经变成 MFAA 的用户也需要重新下载 MXU。
未配置独立 RID 的 MXU 包关闭内置更新，后续请手动下载。MFAA 用户可继续照常更新。

**发布者**请按 [Mirror 酱双 GUI 说明](https://github.com/MirrorChyan/docs/blob/main/FAQ.md#同时发布多个-gui需要几个-rid)
为 MXU 申请独立 RID，并确认上传密钥有对应权限。在 GitHub 仓库的 Settings → Secrets and variables →
Actions → Variables 中设置 `MIRROR_RID_MXU` 后，用新版本号重新打包发布。
`MIRROR_RID_MFAA` 默认沿用 `Maa_MHXY_MG`。不要把这个历史 RID 分给 MXU，也不要给旧包改名重传。
在仓库根目录运行 `python -m unittest discover -s tools/ci -v` 可离线检查打包和上传规则。

## 鸣谢

本项目由 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 提供强力支持，感谢所有参与和支持项目开发的贡献者！

- [MaaFramework](https://github.com/MaaXYZ/MaaFramework)
- [MFAAvalonia](https://github.com/MaaXYZ/MFAAvalonia)
- [MXU](https://github.com/MistEO/MXU)


## 免责声明

本项目仅供学习与交流参考。

## 沟通交流

- QQ 群：`953819042`

## 赞助

<a href="https://afdian.com/a/gitlihang">
  <img width="200" src="https://pic1.afdiancdn.com/static/img/welcome/button-sponsorme.png">
</a>
