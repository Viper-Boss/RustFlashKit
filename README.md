<div align="center">

# RustFlashKit

**在 Windows 上检测、备份和刷写 MSM8916 随身 Wi-Fi**

简体中文 · [English](README.en.md)　｜　[使用指南](docs/USAGE.zh-CN.md)　·　[体检报告](docs/FLEET.md)　·　[固件包](docs/PACKS.md)

</div>

![RustFlashKit 0.2.0 设备总览，按编号展示读取一致、读取差异和待核对的记录](docs/images/overview.png)

每根设备贴一个编号。RustFlashKit 按编号保留每次读取的结果，能看出同一范围的差异是否在复测时再次出现。要刷入 RustSimHub 时，可以先离线核对固件，再接入设备做只读预检。

> 页面截图来自 Windows 桌面版，使用示例数据。编号数量不等于独立设备数量。界面为简体中文。

## 一个升级包，两种板型

[下载 Windows 0.2.1](https://github.com/Viper-Boss/RustFlashKit/releases/tag/v0.2.1) · [下载 RustSimHub 1.235 双机型升级包](https://github.com/Viper-Boss/RustSimHub/releases/download/firmware-kit-235/RustSimHub-1.235-UFI001C-UFI003-V02.rshbundle) · [使用步骤](docs/USAGE.zh-CN.md#双机型升级)

已经运行 RustSimHub 的设备，打开 **系统刷写 → 双机型固件**。工具会核验两份签名，按电路板丝印导出 UFI001C V01 或 UFI003 V02 对应的应用固件。请在设备网页确认升级。

仍是原厂安卓的 UFI001C V01 4 GB 可查看 [131 初装预览包与专用工具](https://github.com/Viper-Boss/RustSimHub/releases/tag/ufi001c-ab-131-preview)。本次没有提供 UFI003 原厂初装镜像。

<p align="center"><img src="docs/images/firmware.png" width="510" alt="RustFlashKit 0.2.1 · 双机型固件 / Firmware center"></p>

## 从只读体检开始

1. [从源码构建](#本机构建)，打开 `dist\RustSimHub-UsbTool.exe`。在 **连接设置** 选择可信的 Firehose 加载器。仓库不包含高通专有加载器。
2. 在 **逐机体检** 填入实物编号，点击 **等待插入**。按住设备按键插入 USB，约 3 秒后松开。每次只接一台，虚拟机弹窗选择连接到主机。
3. 读取结束后点击记录，查看完整遍数、GPT 前后状态和差异范围。复测时使用同一个编号。**导出 CSV** 会保留编号和批次，省略序列号、原始异常、路径和镜像摘要。

| 按结果筛选体检记录 | 选择分区并备份 |
| :---: | :---: |
| [![逐机体检与 CSV 导出](docs/images/health.png)](docs/images/health.png) | [![选择分区并启用二次读取校验](docs/images/partitions.png)](docs/images/partitions.png) |

### 复测时看什么

下图中的示例设备第二次检测发现 3 个差异块，其中 2 个位置与上次相同。先检查供电、接口和 USB 接管情况，再复测。一个读取块可能跨越多个分区，不能据此确定坏扇区或断定 eMMC 已损坏。

<p align="center"><img src="docs/images/detail.png" width="640" alt="同一编号的两次检测，标记重复出现的 LBA 范围"></p>

两遍读取只覆盖 eMMC 用户区。写入能力、boot0/boot1、RPMB、正常开机和无线功能需另行验证。原始报告和备份只留在本机，分享前请检查隐私信息。

## 刷写之前

<details>
<summary>系统刷写的四个阶段与示例固件清单</summary>

![系统刷写的四个阶段与示例固件清单](docs/images/flashing.png)

</details>

| 入口 | 工具会检查什么 | 会写入设备分区吗 |
| --- | --- | --- |
| 固件包离线校验 | Ed25519 签名、镜像长度及 SHA256 | 否 |
| 刷写演练 | 本地备份、分区范围、镜像大小和目标限制 | 否 |
| 系统刷写 → 只读预检 | 芯片与固件标签、分区布局、启动组件、主机剩余空间 | 否 |
| 系统刷写 → 开始刷写 | 明确确认后双读备份、跨阶段核对身份、写入、三遍读回、保护区复核 | **是，会替换原系统和数据** |

- v1 包仅面向 UFI003。v2 共用包可按 UFI003 / UFI001C 固件标签和磁盘容量规划分区。标签不能单独确认电路板型号。当前 64 位系统会拦截 32 位 TZ 或 HYP，详见[适配条件](docs/UNIVERSAL-PACK.md)。
- 刷写使用 WinUSB。重插后必须匹配同一设备、同一包和同一次准备记录。普通系统刷写保留本机基带、NV 和校准信息。中断后先核对报告，工具不会自动重写。
- 写入校验通过后仍需确认正常启动和 USB 网卡。支持的固件可以在 **USB 配网** 创建管理员、登录、试连 Wi-Fi 并确认保存。

## 本机构建

使用 Windows、Python 3.12 和 PowerShell，在仓库根目录执行。构建脚本先运行测试，再生成图形版与命令行版。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-usb.txt
.\.venv\Scripts\python.exe -m pip install --no-deps -r requirements-edl.txt
.\build.ps1
.\dist\RustSimHub-UsbTool-cli.exe selfcheck
```

如构建脚本发现匹配的本机专有加载器，会自动打包。**包含该加载器的程序和固件包仅可自用，不可公开分发。**

### 离线命令

```powershell
Set-Location .\dist
.\RustSimHub-UsbTool-cli.exe health-summary --label LAB-01 --label LAB-02 --csv .\inspection.csv
.\RustSimHub-UsbTool-cli.exe pack-verify .\firmware.rshpack
```

更多命令、备份复核、eMMC 寿命查询和 USB 配网见[中文使用指南](docs/USAGE.zh-CN.md)。

## 项目与许可

当前桌面版 0.2.1 使用 Python、Tk 和 bkerler/edl，按 [GPL-3.0-only](LICENSE) 发布。分发时请附对应源码并遵守[第三方声明](NOTICE.md)。早期 adb/fastboot 工具的最后一版为 v0.5.0，可在历史提交 `6f6e8ae` 查看。
