<div align="center">

# RustFlashKit

**Inspect, back up and flash MSM8916 mobile Wi-Fi sticks on Windows**

[简体中文](README.md) · English　｜　[User guide](docs/USAGE.en.md)　·　[Build](#build-on-windows)　·　[License](LICENSE)

</div>

![RustFlashKit 0.2.0 overview showing recent inspections and read consistency by label](docs/images/overview.png)

Label each stick before connecting it. RustFlashKit keeps its inspection history and shows whether the same storage ranges differ across repeated tests. For RustSimHub installations, you can verify the package offline and check a connected stick without writing to it.

> These screenshots show the Windows app with sample data. The UI is in Simplified Chinese. The English guide includes the matching on-screen labels. A label count can differ from the number of physical devices.

## One download for two boards

[Windows 0.2.1](https://github.com/Viper-Boss/RustFlashKit/releases/tag/v0.2.1) · [RustSimHub 1.235 dual-board update](https://github.com/Viper-Boss/RustSimHub/releases/download/firmware-kit-235/RustSimHub-1.235-UFI001C-UFI003-V02.rshbundle) · [Instructions](docs/USAGE.en.md#dual-board-update)

For devices already running RustSimHub, open **系统刷写 → 双机型固件**. The tool checks both signatures and exports the matching application for UFI001C V01 or UFI003 V02. Confirm the PCB revision and use the device web console for installation.

For factory Android, see the [UFI001C V01 4 GB A/B 131 preview and dedicated installer](https://github.com/Viper-Boss/RustSimHub/releases/tag/ufi001c-ab-131-preview). There is no public UFI003 factory image in this release.

<p align="center"><img src="docs/images/firmware.png" width="510" alt="RustFlashKit 0.2.1 · 双机型固件 / Firmware center"></p>

## Start with a read-only inspection

1. [Build the app](#build-on-windows) and open `dist\RustSimHub-UsbTool.exe`. In **连接设置** (Connection settings), select a trusted Firehose loader. The repository does not include Qualcomm's proprietary loader.
2. Open **逐机体检** (Inspection), enter a label and click **等待插入** (Wait for insertion). Hold the device button while inserting the stick and release it after about three seconds. Connect one stick at a time. If prompted by a VM, keep it attached to the host.
3. Select a row to see the completed passes, GPT checks and mismatched ranges. Reuse the label for retests. CSV exports retain labels and batches but omit serial numbers, raw errors, local paths and image hashes.

| Filter inspection history | Select partitions for backup |
| :---: | :---: |
| [![Inspection filters and CSV export](docs/images/health.png)](docs/images/health.png) | [![Partition selection with readback enabled](docs/images/partitions.png)](docs/images/partitions.png) |

### Reading a retest

Three blocks differed during the second inspection in this example. Two had also differed during the previous inspection. Check power, the USB port and VM routing before retesting. A block may overlap several partitions. These results alone cannot identify bad sectors or establish eMMC failure.

<p align="center"><img src="docs/images/detail.png" width="640" alt="Inspection history with two repeated LBA ranges"></p>

The two passes cover the eMMC user area. Write reliability, boot0/boot1, RPMB, normal startup and wireless functions require separate checks. Keep raw reports and device backups private.

## Before flashing

<details>
<summary>Four installation stages and a sample package manifest</summary>

![Four installation stages and a sample package manifest](docs/images/flashing.png)

</details>

| Operation | Checks | Writes to device partitions |
| --- | --- | --- |
| Offline package verification | Ed25519 signature, image lengths and SHA256 hashes | No |
| 刷写演练 · Dry run | Local backups, image sizes, partition ranges and target restrictions | No |
| 系统刷写 → 只读预检 · Read-only preflight | Chip and firmware tag, layout, boot components and host disk space | No |
| 系统刷写 → 开始刷写 · Flash | Explicit confirmation, double-read backups, identity checks across phases, three readbacks and protected-range comparisons | **Yes. Replaces the existing OS and data.** |

- A v1 package targets UFI003 only. A shared v2 package supports partition planning for UFI003 and UFI001C firmware tags and different storage capacities. The modem tag alone cannot identify the physical board. The current 64-bit OS workflow rejects 32-bit TZ or HYP.
- Flashing requires WinUSB. After reinsertion, the device, package and preparation record must match. The normal installer preserves the stick's modem, NV and calibration data. Inspect the report after any interruption. There is no automatic rewrite.
- Once readback passes, verify that the stick boots and exposes a USB network interface. With compatible firmware, use **USB 配网** to set up an administrator, log in and test a Wi-Fi connection before saving it.

## Build on Windows

From the repository root, use Python 3.12 and PowerShell. The build runs tests before creating the desktop and console executables.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-usb.txt
.\.venv\Scripts\python.exe -m pip install --no-deps -r requirements-edl.txt
.\build.ps1
.\dist\RustSimHub-UsbTool-cli.exe selfcheck
```

The build automatically bundles a matching local proprietary loader if present. **Keep binaries and packages containing that loader for personal use only.**

### Offline commands

```powershell
Set-Location .\dist
.\RustSimHub-UsbTool-cli.exe health-summary --label LAB-01 --label LAB-02 --csv .\inspection.csv
.\RustSimHub-UsbTool-cli.exe pack-verify .\firmware.rshpack
```

The [English user guide](docs/USAGE.en.md) covers backups, eMMC wear estimates, USB onboarding, Wi-Fi and the full CLI workflow.

## Project and licensing

The current desktop tool, version 0.2.1, uses Python, Tk and bkerler/edl under [GPL-3.0-only](LICENSE). Include the corresponding source and observe the [third-party notices](NOTICE.md) when distributing. The earlier adb/fastboot tool ended at v0.5.0, available at commit `6f6e8ae`.
