# RustFlashKit 0.2.1 for Windows

[Overview](../README.en.md) · [简体中文](USAGE.zh-CN.md)

RustFlashKit works with MSM8916 USB Wi-Fi sticks and signed RustSimHub firmware. The desktop app uses Chinese labels. This guide includes the labels beside each action so you can find them on screen.

**For a first inspection, start with 逐机体检.** This reads storage twice and saves a report. Use 分区备份 if you need recoverable images. **系统刷写 and the CLI commands `flash` and `write` can replace data on the stick.** Keep the device connected during a write and save anything you need before you start.

## Dual-board update

1. [Download the 1.235 bundle](https://github.com/Viper-Boss/RustSimHub/releases/download/firmware-kit-235/RustSimHub-1.235-UFI001C-UFI003-V02.rshbundle). Use on ARM64 RustSimHub with database schema 6 and matching release trust. Supported markings are UFI001C_MB_V01 (4 GB) and UFI003_MB_V02 (4 or 8 GB). Back up first and update a linked NAS before the stick. Skip devices already on 1.235 or newer.
2. In **系统刷写 → 双机型固件** select the .rshbundle. The tool checks the release hash and verifies both signed apps. To filter by the reported model, log in under **USB 配网** first, then click **读取已登录设备**. The device tree cannot prove the PCB revision. Confirm the exact printed marking, then **导出升级文件**. Offline selection works without a device.
3. Select the exported .rshapp in the device web console under firmware updates. **打开 USB 升级页** opens the standard USB address after a successful device check. Verify the certificate and sign in separately. End active calls and review the on-device signature, version and compatibility preview before confirming. This tool does not install the application itself or change partitions.

**Factory installation** uses a separate format. [131 preview and companion installer](https://github.com/Viper-Boss/RustSimHub/releases/tag/ufi001c-ab-131-preview) only cover compatible UFI001C V01 4 GB hardware. The firmware center can verify all nine images. Use the dedicated A/B installer for writing. The complete Windows factory-to-first-boot process remains unverified. Do not reinstall existing A/B devices, use this package on UFI003 or treat 131 as a direct path to 1.235. No public UFI003 factory package is included.

```powershell
.\RustSimHub-UsbTool-cli.exe firmware .\RustSimHub-1.235-UFI001C-UFI003-V02.rshbundle
.\RustSimHub-UsbTool-cli.exe firmware .\RustSimHub-1.235-UFI001C-UFI003-V02.rshbundle --pcb UFI003_MB_V02 --output-dir .
.\RustSimHub-UsbTool-cli.exe firmware .\RustSimHub-UFI001C-4GB-AB-131-preview.rshpack
```

## Choose a connection

| Goal | What to connect | Desktop page | Shortcut |
|---|---|---|---|
| Check connection and recent results | Optional | 设备总览 | Ctrl+1 |
| Compare two full reads | One stick in Qualcomm 9008 mode | 逐机体检 | Ctrl+2 |
| Import firmware, check compatibility or flash | Import offline, then use 9008 with WinUSB | 系统刷写 | Ctrl+3 |
| Read partitions or review a backup | 9008 for capture, offline for review | 分区备份 | Ctrl+4 |
| Check images against a backup | None | 刷写演练 | Ctrl+5 |
| Read eMMC wear estimates | A running system with maintenance SSH, or 9008 | 芯片寿命 | Ctrl+6 |
| Create an administrator or configure Wi-Fi | A normally booted RustSimHub stick with USB networking | USB 配网 | Ctrl+7 |
| Choose a loader or identify the firmware | 9008 for identification | 连接设置 | Ctrl+8 |

The desktop checks for 9008 devices in the background while idle. Press **F5** or click **检测设备** to refresh the list. **Ctrl+L** opens **操作日志**. A normally booted stick can provide a USB network adapter while the 9008 indicator shows no device.

### Desktop and console

Run `RustSimHub-UsbTool.exe` for the desktop app. For the console, open PowerShell in the directory containing `RustSimHub-UsbTool-cli.exe`. The examples below use these variables. Substitute the path to your own trusted loader.

```powershell
$tool = '.\RustSimHub-UsbTool-cli.exe'
$loader = '.\prog_emmc_firehose_8916.mbn'
& $tool --help
& $tool selfcheck
& $tool detect
```

`selfcheck` checks the EDL library, the read-only command guards, libusb availability and whether a loader is bundled. It opens no device. `detect` enumerates 9008 interfaces without loading code onto the stick.

### Enter Qualcomm 9008 mode

1. Connect only one stick at a time. On supported devices, unplug the stick, hold its button while plugging it in and release after about three seconds.
2. Look for USB ID `05C6:9008`. Windows may show a Qualcomm QDLoader COM port or a USB interface named `QHSUSB__BULK`. If using VMware, assign this interface to the Windows host. If the device disappears and returns, refresh the list before continuing.
3. Open **连接设置** and check the Firehose loader. Use **选择文件…** to select an external copy. The proprietary loader runs in device memory. Use only a file whose origin you trust. The source repository provides no loader.
4. Click **识别型号** to read both GPT copies and inspect the modem firmware tag. The console equivalent is `& $tool probe --loader $loader`.

Read operations support COM and WinUSB where the driver and loader work together. The desktop flash preflight and all writes require **WinUSB**. Check the exact USB ID before changing any driver. If an approved loader is bundled, you can omit `--loader $loader` for most commands.

The tool checks the GPT headers, checksums and partition entries. It identifies UFI003 and UFI001C by rereading the modem tag. A tag such as `UFI001CT` identifies the installed firmware family. A replacement modem image can obscure the physical board revision. An unknown UFI001 variant remains unconfirmed.

## Inspect a batch

Give each physical stick a unique label. Labels accept 1–32 ASCII letters, digits, hyphens or underscores, starting with a letter or digit. The optional batch field accepts up to 64 characters.

1. In **逐机体检**, enter the label and batch. Click **开始体检** for an attached device. To prepare before insertion, click **等待插入** and follow the prompt. An already visible device must disappear before the waiting job can start. The wait expires after five minutes.
2. Leave the stick connected for both passes. The tool compares SHA-256 digests for the entire eMMC user area and each read block. It also checks the GPT against the initial and final reads. This operation saves no full image and sends no reset.
3. Click a result to review detection history, elapsed time, GPT checks, affected sector ranges and intersecting partitions. **填入编号复测** fills the form for another run. Use the same label when retesting the same stick.
4. Filter by status and choose **导出 CSV** to export the visible rows. Use **报告目录** to inspect the local reports. Disconnect the stick and change the label before testing the next one.

```powershell
& $tool health --label LAB-01 --batch Lot-A --loader $loader --wait
& $tool health-list
& $tool health-summary
& $tool health-summary --label LAB-01 --label LAB-02 --csv .\inspection.csv
```

| Report status | How to read it |
|---|---|
| `read_stable` | Both reads agreed, the GPT checks passed and the tool identified the chip and modem firmware family. |
| `read_mismatch` | Block data, the full read or a GPT check differed. Check the cable, power supply, port and loader before retesting. |
| `needs_review` | Both reads agreed, but the tool could not confirm the chip or firmware family. |
| `incomplete` | The run did not finish all checks. Even two completed passes need a final GPT comparison. |

`health` returns zero only for `read_stable`. `health-summary` returns zero when it produces the summary, even when some rows show differences. Check the warnings for skipped reports and missing labels.

Counts refer to labels. The same chip serial across labels, or different serials under one label, prompts a review. The newest valid report determines the current status. An unfinished retest stays visible alongside the last complete result. The CSV uses UTF-8 with a BOM, preserves existing files and omits device serial fields, raw errors, file paths and digests. Check your own labels and batch names for sensitive text before sharing.

A difference identifies a read block, typically 16 MiB, which may span several partitions. A repeated range means an earlier complete run under the same label, serial and capacity found a difference at exactly that offset and length. Neither result pinpoints a failed sector. These checks leave write endurance, `boot0`, `boot1`, RPMB, normal startup, radios, SIM and network functions untested.

## Back up partitions and rehearse offline

In **分区备份**, click **读取分区表**. Select the partitions with Ctrl or Shift, leave **二次回读校验** enabled and click **备份所选分区**. Check **同时全盘备份** to add the entire eMMC user area. Use **复核备份…** to review an existing backup without a device.

```powershell
& $tool backup --loader $loader --partition boot --partition __full_disk__
$backup = Read-Host 'Enter the backup directory printed by the tool'
& $tool verify $backup
& $tool dryrun --backup-dir $backup --write 'boot=.\boot.img'
```

The backup directory contains `manifest.json`, raw primary and backup GPT copies and the selected images. Offline verification checks the saved GPT against the manifest, each image's expected name and sector range, file length and SHA-256 digest. It cannot repeat the original device read.

- `--keep-reads` saves the second read separately. `--no-reread` skips the second device read and weakens the evidence available for recovery.
- `--vote` can reread differing sectors a third time and preserve a best-effort image. It remains unverified. A failed capture or `.partial` file cannot serve as a trusted backup.
- A probe or manual backup stays in EDL by default. `--reset-after` requests one normal reboot when that operation succeeds.

For **刷写演练**, choose the backup folder, select each target and image, optionally supply an expected SHA-256 digest, then click **运行演练**. This offline check supports `boot`, `rootfs` and `NSHSTATE`. Each target needs its own verified partition image in that backup directory, even when a full user-area image exists. The tool checks partition limits, overlaps and expanded sparse-image sizes. In the CLI, repeat `--write` for additional targets and use `partition=path@sha256` for an expected digest. The rehearsal saves a report and performs no device writes.

## Check eMMC wear

Open **芯片寿命**. For a running device, supply a maintenance SSH private key and a `known_hosts` file containing its verified host key. The OpenSSH client runs a fixed read-only sysfs query with strict host-key checking. For a device in 9008 mode, the result depends on whether its loader exposes wear information through `getstorageinfo`. Choose one method per connection.

```powershell
& $tool emmc-life --ssh root@10.55.0.2 --identity .\maintenance.key --known-hosts .\known_hosts
& $tool emmc-life --mode usb --loader $loader
```

For a bundled loader, use `emmc-life --edl`. Life A and B use coarse bands of estimated **life consumed**. The pre-EOL field concerns reserve usage. Missing fields remain unknown. The exit code indicates whether any usable field was available, so read the verdict even after a successful command.

## Verify, import and flash a signed package

![Sample package on the installation page](images/flashing.png)

### Check the package offline

```powershell
& $tool pack-verify .\firmware.rshpack
& $tool pack-import .\firmware.rshpack
```

`pack-verify` checks the trusted Ed25519 signature, manifest, sizes and SHA-256 digests of all four images and any bundled loader. It prints each file and size without extracting it. `pack-import` also creates or verifies a local cache. If the cache has corrupted files under the same manifest, reimport a known-good package. The importer preserves conflicting directories with unexpected files for review.

Format 1 targets UFI003. Format 2 declares both UFI003 and UFI001C, plans the layout for the actual capacity and expects first-boot provisioning from the stick's own data. A valid signature confirms the package contents. Hardware compatibility and startup still require separate checks.

### Run the read-only preflight

In **系统刷写**, click **导入固件包**, choose the signed `.rshpack` and check its name, version, model list and manifest digest. With one stick attached in WinUSB 9008 mode, click **只读预检**. This checks the package, device identity, firmware tag, layout, image sizes, startup components and available host storage. It leaves the device in EDL.

The current 64-bit system requires both `tz` and `hyp` to pass the tool's internal hash and ELF64 checks. A mismatch or a 32-bit component stops the operation. These checks alone cannot establish boot compatibility. The standard installer preserves `tz`, `hyp`, `sbl1`, `rpm`, the modem, NV and calibration data.

### Authorize installation

**Flashing replaces the original operating system and user data.** Make a separate recoverable backup first. Automatic preparation saves selected boot and device-specific partitions. It does not capture all Android user data.

1. Click **开始刷写** and review the device and package. Type `确认刷机` only when ready to authorize both phases. If you ran preflight, wait for the prompt and reinsert the same stick in 9008 mode.
2. **检查与备份 / prepare.** The tool takes a fresh double-read backup, verifies it and checks free space for the remaining work. On a supported factory layout it then writes the new GPT. It skips that step on an accepted target layout.
3. **写入与读回 / images.** Only when prompted, unplug the same stick for about five seconds and re-enter 9008 mode. The loader needs a fresh configuration for this phase. The tool checks the device fingerprint, loader, signed manifest, preparation record, backup, GPT and protected regions before proceeding. It processes `aboot`, `boot`, `NSHSTATE` and `rootfs` in order. Three matching reads allow an already correct image to be skipped. Each actual write also requires three matching readbacks and protection checks.
4. **开机待核对.** After successful verification the tool requests a reboot. Confirm that Windows detects the USB network adapter, then open **USB 配网** and verify the running device. Test Wi-Fi and other functions separately.

The console equivalent below **authorizes a real installation**. Only run it after reviewing the backup and compatibility checks.

```powershell
& $tool flash --pack .\firmware.rshpack --loader $loader --i-understand-this-erases-android
```

The installer uses a signed package's own loader when present. Otherwise it requires a known loader. Each insertion prompt has a five-minute limit. **停止等待** stops a pending wait. It cannot restore data already written. The desktop blocks cancellation and normal window closing during active writes. After any interruption, preserve the reports and check the last verified step. There is no automatic rollback or retry. In the CLI, `--retry` authorizes one previously attempted step after review.

## First login and Wi-Fi over USB

Use **USB 配网** after the stick boots into compatible RustSimHub firmware. On the Windows USB network adapter, check for `10.55.0.1/29`. For older firmware that requires manual configuration, use mask `255.255.255.248` and leave the gateway blank. The default device address is `10.55.0.2:8443`.

1. Click **核对设备**. On first use, compare the displayed URL, certificate fingerprint and public key with the intended device before accepting. A certificate change stops the connection. If you have verified a device swap or reinstall, **忘记设备** clears the saved device identity while retaining the tool key.
2. For a new installation offering USB owner setup, click **创建管理员**. For an existing account, click **管理员密码登录**. Use the default USB address for these actions. The tool derives the login key locally and uses challenge signatures. If creation times out, try logging in with the same credentials before attempting creation again.
3. Alternatively, open the pairing window as the owner in the device web interface, click **申请授权**, match the request ID and tool public key, then approve the request. Select **工具钥匙登录**. The requested scopes are `status.read` and `network.manage`. Windows DPAPI protects the local client key for the current Windows account. Revoke its authorization on the device.
4. Choose a WPA2-Personal network from the device's cached list or enter its SSID manually. The list does not trigger a scan or enable a disabled radio. SSIDs accept 1–32 UTF-8 bytes. Enter 8–63 printable ASCII characters or a 64-digit hexadecimal Wi-Fi key.
5. Click **试连接**. Once the state reaches `ready`, click **确认保存** before the device's 45-second trial expires. Use **取消试连接** to cancel. If the response is uncertain, choose **重新查询** to check the original operation. Check for `saved` or `rolled_back` before moving on.

## Restricted writes for maintainers

The CLI can validate an existing `usbtool-write-plan` JSON file against the two GPT copies from the target's backup. The plan specifies each step's name, target, sector ranges, payload files, SHA-256 digests, expected GPT and protected ranges. GPT changes must also declare the expected resulting digest.

```powershell
& $tool write-dryrun --plan .\plan.json --backup-dir $backup
```

Review each result and its **step digest**. This is separate from the image rehearsal's plan digest. Ordinary plans allow only `tz`, `aboot`, `boot`, `NSHSTATE`, `rootfs` and `gpt`, subject to the current layout and protection checks. A separate experimental bootstrap profile has tightly constrained device and payload checks. It is outside the standard installation procedure.

For an explicitly approved step only, enter a fresh WinUSB 9008 session and supply the exact step name and its reviewed digest. Read-only sessions configure Firehose with `SkipWrite=1`. A write requires a new connection to configure `SkipWrite=0` and the transfer size on the first handshake. Prefer the full digest. The minimum accepted prefix is 16 hexadecimal characters.

```powershell
$step = Read-Host 'Approved step name'
$digest = Read-Host 'Reviewed step digest'
& $tool write --mode usb --loader $loader --plan .\plan.json --step $step --confirm $digest
```

The command writes one step, keeps a preimage and an attempt record, compares three readbacks and rechecks the protected sectors and GPT. It sends no reboot request. **Only `verified` passes.** Treat `written_majority`, `written_unprovable` and every other non-passing status as unresolved. If a run stops in `writing` or `verifying`, preserve the evidence and establish the current state before attempting recovery.

## Files and troubleshooting

By default the app stores data in `.local` beside the executable. A source checkout uses its own `.local` directory. `USBTOOL_LOCAL_DIR` overrides the location. Keep both phases on the same local data directory.

| Directory | Contents |
|---|---|
| `health` | Per-run `report.json` files, including incomplete runs |
| `backups` and `dryruns` | Captured images, GPT copies, manifests and offline rehearsal reports |
| `packs` and `flash` | Imported firmware and device-specific installation records |
| `writes` and `write-attempts` | Per-step reports, preimages and records that prevent accidental repetition |
| `edge`, `jobs` and `logs` | Local trust data, client key, worker inputs and diagnostic output |

Keep this directory private. Backups can contain personal data, identifiers, radio calibration and credentials. Console output and logs can also identify a device. Never transfer one stick's identity or calibration data to another.

If a connection times out, make sure only one process controls the device and that the VM has released it. Start a new read-only job with **等待插入** if you keep missing the initial Sahara handshake. The worker uses a 90-second connection watchdog and a 120-second stall watchdog. A write timeout can leave the device partly updated. Check **操作日志** and the per-step report before reconnecting.

## Build and package on Windows

From the repository root, use Python 3.12 with Tk support and PowerShell.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-usb.txt
.\.venv\Scripts\python.exe -m pip install --no-deps -r requirements-edl.txt
.\build.ps1
.\dist\RustSimHub-UsbTool-cli.exe selfcheck
```

The Windows build installs the libraries RustFlashKit uses and skips the rest of the upstream EDL suite. In this environment, `pip check` reports five missing edlclient dependencies (Exscript, Paramiko, Passlib, pylzma and Requests). To install the full suite, use `pip install -r requirements.txt` in a separate environment. Some packages may need a native compiler.

The build script runs pytest before packaging the desktop and console executables into `dist`. Check the build output and `selfcheck` for a bundled proprietary loader. **Keep executables and packages containing that loader private.** See the [license](../LICENSE) and [component notices](../NOTICE.md).

### Create a package as a maintainer

Keep the signing key outside version control. To create a new key, run `pack-keygen --key` with a new private file path. The tool prints its public key. A new signing key does not automatically join the application's trusted keys.

For an existing signing key and four prepared images, create a new output file with the following command. Image lengths must be positive multiples of 16 KiB within the allowed partition limits.

```powershell
$key = Read-Host 'Path to your existing signing key'
& $tool pack-create --output .\candidate.rshpack --name RustSimHub --version 1.0 --key $key --aboot .\aboot.img --boot .\boot.img --nshstate .\NSHSTATE.img --rootfs .\rootfs.img --universal
```

`--universal` selects format 2. Use this option only with images prepared for both families and per-device first-boot provisioning. Omit it for a UFI003 format 1 package. Check the finished archive with `pack-verify` on a build that trusts the signing key.
