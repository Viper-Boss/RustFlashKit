# SPDX-License-Identifier: GPL-3.0-only
"""命令行入口（与界面功能相同，便于脚本和排错）。"""
import argparse
import json
import os
import sys
import threading
import time

from . import backup, board_id, detect, dryrun, edl_link, emmc_life, firmware, flashpack, fleet, health, oneclick, paths, worker


PROBE_TIMEOUT = 300  # 秒；与界面一致。工作进程自身另有看门狗


def _run_job(job, timeout=None, *, flash_result=None):
    proc = worker.start(job)
    code = 1
    timer = None
    if timeout:
        def expire():
            print(f'\n错误：超过 {timeout} 秒未完成，已结束工作进程（未写入设备，未自动重试）', file=sys.stderr, flush=True)
            proc.kill()
        timer = threading.Timer(timeout, expire)
        timer.daemon = True
        timer.start()
    try:
        return _pump(proc, code, flash_result)
    finally:
        if timer:
            timer.cancel()


def _pump(proc, code, flash_result=None):
    failed = False
    for line in proc.stdout:
        event = worker.parse_line(line)
        kind = event.get('type')
        if kind == 'log':
            print(event['message'])
        elif kind == 'progress':
            print(f'\r{event["label"]} {event["done"] * 100 // max(event["total"], 1)}%', end='', flush=True)
        elif kind == 'device':
            print('设备：' + json.dumps(event['device'], ensure_ascii=False))
        elif kind == 'result':
            if flash_result is not None:
                result = event.get('result')
                if (event.get('action') != 'flash' or flash_result or not isinstance(result, dict)
                        or not {'phase', 'written', 'skipped'} <= result.keys()):
                    failed = True
                    print('错误：刷机阶段返回重复或无效的结果，已停止', file=sys.stderr)
                    continue
                flash_result.update(result)
            code = 0
            if event['action'] == 'probe':
                print('棒子型号：' + board_id.describe(event['board']))
                for p in event['layout']['partitions']:
                    print(f'{p["index"]:>3} {p["name"]:<12} 起始 {p["first_sector"]:>10} 大小 {p["bytes"]:>12}')
                for w in event['warnings']:
                    print('提示：' + w)
            elif event['action'] == 'flash':
                result = event['result']
                print(f'\n阶段 {result["phase"]} 完成：写入 {result["written"]}，跳过 {result["skipped"]}')
            elif event['action'] == 'health':
                report = event['report']
                print('\n' + health.format_report(report))
                print(f'报告：{event["folder"]}')
                code = 0 if report['status'] == 'read_stable' else 1
            elif event['action'] == 'storage':
                print(emmc_life.format_report(event['report']))
                code = 0 if event['report']['available'] else 1
            elif event['action'] == 'write':
                code = 0 if event['passed'] else 1
                print(f'\n写入步骤结束：{event["status"]}（报告：{event["folder"]}；未自动重启设备）')
            else:
                print(f'\n备份完成：{event["folder"]}')
        elif kind == 'error':
            failed = True
            print('\n错误：' + event['message'], file=sys.stderr)
    proc.wait()
    return code if proc.returncode == 0 and not failed else 1


def _wait_for_usb_device(fresh, timeout=300):
    """只枚举，返回本次唯一 WinUSB 端口。换阶段必须先看到设备拔掉。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        devices, notes = detect.detect()
        errors = [note for note in notes if '枚举失败' in note]
        if errors:
            raise ValueError('设备枚举异常：' + '；'.join(errors))
        if len(devices) > 1:
            raise ValueError('检测到多个 9008 设备，请每次只接一个棒子')
        if fresh:
            fresh = bool(devices)
        elif devices:
            if devices[0]['mode'] != 'usb':
                raise ValueError('刷机需要 WinUSB，请核对 9008 驱动，并确保 VMware 将该设备留在主机')
            port = devices[0].get('port')
            if not isinstance(port, str) or not port.strip():
                raise ValueError('无法确认 9008 端口，请重新检测')
            return port
        time.sleep(0.2)
    raise ValueError(f'等待 9008 设备超过 {timeout} 秒，本阶段未启动')


def _wait_for_health_device(timeout=300):
    """预先启动后等一次人工拔插，避免先插设备再启动 exe 错过 Hello。仅枚举，不尝试连接。"""
    devices, _ = detect.detect()
    fresh = bool(devices)
    print('体检已就绪：请拔掉当前棒子，再按住按键插入 9008（只接一根）。' if fresh else
          '体检已就绪：请按住按键插入一个棒子进入 9008。', flush=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        devices, notes = detect.detect()
        if fresh:
            fresh = bool(devices)
        elif len(devices) == 1:
            return devices[0]
        elif len(devices) > 1:
            raise ValueError('检测到多个 9008 设备，请每次只接一个棒子')
        errors = [note for note in notes if '枚举失败' in note]
        if errors:
            raise ValueError('设备枚举异常：' + '；'.join(errors))
        time.sleep(0.2)
    raise ValueError(f'等待插入超过 {timeout} 秒；未连接、未写入设备')


def _flash(args):
    try:
        folder = flashpack.import_pack(args.pack)
        manifest_sha = flashpack.manifest_digest(folder)
        manifest = flashpack.check_imported(folder, expected_digest=manifest_sha)
        if not manifest:
            raise ValueError('已导入的刷机包复核失败，请重新导入')
        embedded = manifest.get('loader')
        loader = folder / embedded['file'] if embedded else (args.loader or edl_link.default_loader())
        if not loader:
            raise ValueError('刷机包没带加载器，请用 --loader 提供')
        loader = os.path.abspath(loader)
        loader_sha = edl_link.loader_digest(loader)
        if embedded and embedded['sha256'] != loader_sha:
            raise ValueError('加载器与签名清单不符，已停止')
        print(f'刷机包：{manifest["name"]} 版本 {manifest["version"]}')
        binding = {'expected_manifest_sha256': manifest_sha, 'loader_sha256': loader_sha}
        retry = args.retry
        for phase, chunk in oneclick.PHASES:
            print('请拔掉同一根棒子，等 5 秒，按住按键插回电脑，3 秒后松开（等待上限 5 分钟）…', flush=True)
            port = _wait_for_usb_device(fresh=phase == 'images')
            if flashpack.manifest_digest(folder) != manifest_sha or edl_link.loader_digest(loader) != loader_sha:
                raise ValueError('等待期间刷机包清单或加载器发生变化，已停止')
            job = {'action': 'flash', 'mode': 'usb', 'port': port, 'pack_dir': str(folder), 'phase': phase,
                   'chunk': chunk, 'confirmed': True, 'retry': retry, 'reset_after': False, 'loader': loader,
                   'allow_unknown_loader': bool(embedded), **binding}
            result = {}
            if _run_job(job, flash_result=result) != 0:
                return 1
            if (result.get('phase') != phase or result.get('done') is not (phase == 'images')
                    or result.get('manifest_sha256') != manifest_sha):
                raise ValueError('工作进程返回的阶段或刷机包不匹配，请检查报告')
            if phase == 'prepare':
                fingerprint, preparation = result.get('device_fingerprint'), result.get('preparation_sha256')
                if not all(isinstance(s, str) and flashpack.HEX64.fullmatch(s) for s in (fingerprint, preparation)):
                    raise ValueError('缺少有效的设备指纹或准备阶段摘要，不能启动镜像写入')
                binding.update(expected_fingerprint=fingerprint, expected_preparation_sha256=preparation)
                retry = retry and result.get('retry_used') is False
            elif result.get('device_fingerprint') != binding['expected_fingerprint']:
                raise ValueError('写入结果的设备身份与准备阶段不一致，请核对报告')
    except (ValueError, OSError) as err:
        print(f'错误：{err}', file=sys.stderr)
        return 1
    print('写入核对通过，已请求重启。正常开机和 USB 网卡连接仍待核实。')
    return 0


def _health_summary(args):
    """汇总命令的退出码表示能否生成报告，检测结论在每个编号的结果中。"""
    try:
        summary = fleet.summarize(labels=args.label)
        counts = '，'.join(f'{fleet.STATUS_TEXT[k]} {n}' for k, n in summary['counts'].items())
        print(f'{len(summary["rows"])} 个编号，共 {summary["reports"]} 份记录。按编号最近结果统计：{counts}')
        for row in summary['rows']:
            print(f'{row["label"]}  {row["family"] or "型号待核对"}  {fleet.STATUS_TEXT[row["status"]]}'
                  f'  差异块 {row["mismatch_count"]}（重复 {row["repeated_count"]}）'
                  f'  {row["attempts"]} 次  {row["created"]}')
            if row['status'] == 'incomplete' and row['last_complete']:
                last = row['last_complete']
                print(f'  上次完整检测：{last["created"]} {fleet.STATUS_TEXT[last["status"]]}')
            for warning in row['warnings']:
                print('  提示：' + warning)
        if summary['missing']:
            print('没有有效报告的编号：' + '、'.join(summary['missing']))
        if summary['skipped']:
            print(f'提示：已跳过 {summary["skipped"]} 份无法解析或核对的报告。')
        print('编号数不等于实物数。仅检测用户区读取一致性，差异块不代表坏扇区。')
        if args.csv:
            print(f'汇总已导出：{fleet.export_csv(summary, args.csv)}')
    except FileExistsError:
        print('错误：CSV 文件已存在，请选择新文件名', file=sys.stderr)
        return 1
    except (OSError, ValueError) as err:
        print(f'错误：{err}', file=sys.stderr)
        return 1
    return 0


def selfcheck():
    """确认打包后的 edl 可导入、写入方法已被禁用、libusb 可加载。不打开任何设备。"""
    from . import guard
    old = sys.argv
    sys.argv = ['edl.py', 'printgpt', '--memory=emmc']
    try:
        from edlclient.Library.firehose import firehose
    finally:
        sys.argv = old
    guard.install(firehose, guard.ReadOnlyPolicy())
    for name in guard.MUTATING_METHODS:
        try:
            getattr(firehose, name)(None)
        except guard.RefusedOperation:
            continue
        print(f'失败：{name} 没有被禁用')
        return 1
    try:
        firehose.xmlsend(None, '<?xml version="1.0" ?><data><program start_sector="0"/></data>')
        print('失败：program XML 没有被拦截')
        return 1
    except guard.RefusedOperation:
        pass
    backend = detect.libusb_backend()
    print(f'edl 已加载，{len(guard.MUTATING_METHODS)} 个写入方法已禁用，program XML 被拦截')
    print('libusb：' + ('可用' if backend is not None else '不可用（只能用 COM 口方式）'))
    print('内置加载器：' + ('有' if edl_link.default_loader() else '没有'))
    return 0


def main(argv):
    parser = argparse.ArgumentParser(prog='RustSimHub-UsbTool')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('detect', help='列出 9008 设备')
    sub.add_parser('selfcheck', help='运行环境自检（不访问设备）')
    sub.add_parser('health-list', help='列出逐机体检报告（同一编号显示最新一份，不访问设备）')
    summary = sub.add_parser('health-summary', help='离线汇总各编号的最近体检结果与复测差异')
    summary.add_argument('--label', action='append', help='实物编号，可重复，默认汇总全部')
    summary.add_argument('--csv', metavar='输出文件', help='导出 UTF-8 BOM 表格，拒绝覆盖已有文件')
    for name in ('probe', 'backup', 'write', 'health'):
        p = sub.add_parser(name, help='按计划写入一步（只支持 USB 方式；需要 --confirm 步骤摘要）' if name == 'write' else None)
        p.add_argument('--loader', help='默认用 exe 内置的加载器')
        p.add_argument('--allow-unknown-loader', action='store_true')
        p.add_argument('--mode', choices=('serial', 'usb'))
        p.add_argument('--port', default='')
        if name not in ('write', 'health'):
            p.add_argument('--reset-after', action='store_true', help='完成后请求设备正常重启一次')
        if name == 'health':
            p.add_argument('--label', required=True, help='实物贴纸编号，例如 A1、B1（必填，防混淆）')
            p.add_argument('--batch', default='', help='批次名称，例如 UFI003、UFI001')
            p.add_argument('--wait', action='store_true', help='先准备好程序，再等待人工拔插进入 9008（最多 5 分钟）')
        if name == 'backup':
            p.add_argument('--partition', action='append', required=True, help=f'分区名，可重复；{backup.FULL_DISK} 表示全盘')
            p.add_argument('--no-reread', action='store_true')
            p.add_argument('--vote', action='store_true', help='回读不一致时再读一遍，按扇区多数表决另存未验证镜像')
            p.add_argument('--keep-reads', action='store_true', help='另存第二遍原始读数（<文件>.read2）')
        if name == 'write':
            p.add_argument('--plan', required=True)
            p.add_argument('--step', required=True, help='只执行这一步')
            p.add_argument('--confirm', required=True, help='步骤摘要（write-dryrun 会给出；至少前 16 位）')
    life = sub.add_parser('emmc-life', help='只读取 eMMC 寿命：开机状态用 --identity/--known-hosts，9008 状态用 --loader')
    life.add_argument('--ssh', default='root@10.55.0.2', help='开机状态的设备地址（默认 root@10.55.0.2）')
    life.add_argument('--identity', help='维护 SSH 私钥文件')
    life.add_argument('--known-hosts', help='含设备主机公钥的 known_hosts（必须提供，不做首次自动信任）')
    life.add_argument('--loader', help='9008 状态的加载器；是否读得到取决于加载器')
    life.add_argument('--edl', action='store_true', help='9008 状态，用内置加载器')
    life.add_argument('--allow-unknown-loader', action='store_true')
    life.add_argument('--mode', choices=('serial', 'usb'))
    life.add_argument('--port', default='')
    k = sub.add_parser('pack-keygen', help='生成刷机包签名密钥（不覆盖已有文件）')
    k.add_argument('--key', required=True)
    c = sub.add_parser('pack-create', help='生成并签名刷机包')
    c.add_argument('--output', required=True)
    c.add_argument('--name', required=True)
    c.add_argument('--version', required=True)
    c.add_argument('--key', required=True)
    for image in flashpack.IMAGES:
        c.add_argument(f'--{image.lower()}', required=True, metavar='镜像文件')
    c.add_argument('--with-loader', help='把加载器打进包里（这样的包只能自用，不能公开分发）')
    c.add_argument('--universal', action='store_true', help='生成 UFI003/UFI001C 共用的 v2 包，使用实盘容量与本机首启适配')
    im = sub.add_parser('pack-import', help='校验并导入刷机包')
    im.add_argument('pack')
    pv = sub.add_parser('pack-verify', help='离线核对签名和全部载荷，不导入、不解包')
    pv.add_argument('pack')
    fw = sub.add_parser('firmware', help='离线核验双板型升级包或 131 公开初装包，按板号导出升级文件')
    fw.add_argument('package')
    fw.add_argument('--pcb', choices=list(firmware.PCB))
    fw.add_argument('--output-dir', type=str, help='已有目录，拒绝覆盖')
    fl = sub.add_parser('flash', help='一键刷机（只支持 USB 方式）')
    fl.add_argument('--pack', required=True, help='.rshpack 文件')
    fl.add_argument('--loader', help='刷机包没带加载器时必须提供')
    fl.add_argument('--i-understand-this-erases-android', action='store_true', required=True)
    fl.add_argument('--retry', action='store_true', help='重试上次未成功的那一步')
    w = sub.add_parser('write-dryrun', help='离线核对写入计划（不打开 USB）')
    w.add_argument('--plan', required=True)
    w.add_argument('--backup-dir', required=True, help='含当前设备 gpt-primary.bin / gpt-backup.bin 的备份目录')
    w.add_argument('--step', help='只核对这一步（默认按顺序核对全部）')
    v = sub.add_parser('verify', help='离线复核备份目录')
    v.add_argument('folder')
    d = sub.add_parser('dryrun', help='刷写演练（不写入）')
    d.add_argument('--backup-dir', required=True)
    d.add_argument('--write', action='append', required=True, metavar='分区=镜像路径[@sha256]')
    args = parser.parse_args(argv)

    if args.command == 'selfcheck':
        return selfcheck()
    if args.command == 'health-summary':
        return _health_summary(args)
    if args.command == 'health-list':
        reports = health.latest_reports()
        print(f'已有 {len(reports)} 个编号的体检记录（不是硬件合格证）：')
        for report in reports:
            print(health.format_report(report) + f'\n报告：{report["report_path"]}\n')
        return 0
    if args.command == 'detect':
        devices, notes = detect.detect()
        for dev in devices:
            print(f'{dev["mode"]}\t{dev["port"]}\t{dev["description"]}')
        if not devices:
            print('没有找到 9008 设备（确认已按键进入 9008，并装好高通 QDLoader 驱动或 WinUSB）')
        for n in notes:
            print('提示：' + n)
        return 0 if devices else 1
    if args.command == 'pack-keygen':
        print('公钥：' + flashpack.generate_key(args.key))
        return 0
    if args.command == 'pack-create':
        images = {image: getattr(args, image.lower()) for image in flashpack.IMAGES}
        try:
            flashpack.create_pack(args.output, args.name, args.version, images, args.key, args.with_loader,
                                  universal=args.universal)
        except (flashpack.PackError, OSError) as err:
            print(f'错误：{err}', file=sys.stderr)
            return 1
        print(f'已生成：{args.output}')
        return 0
    if args.command == 'firmware':
        if bool(args.pcb) != bool(args.output_dir):
            parser.error('--pcb 与 --output-dir 必须一起使用')
        try:
            if args.pcb:
                print(firmware.export(args.package, firmware.PCB[args.pcb], args.output_dir))
            else:
                print(firmware.verify(args.package))
        except (OSError, ValueError, flashpack.PackError) as err:
            print(f'固件核对失败：{err}', file=sys.stderr)
            return 1
        return 0
    if args.command == 'pack-verify':
        try:
            manifest = flashpack.verify_pack(args.pack)
        except (flashpack.PackError, OSError) as err:
            print(f'错误：{err}', file=sys.stderr)
            return 1
        print(f'签名与全部载荷校验通过：{manifest["name"]} {manifest["version"]}')
        print('适用固件型号：' + '、'.join(flashpack.supported_families(manifest)))
        for name in flashpack.IMAGES:
            item = manifest['images'][name]
            print(f'{name}  {item["file"]}  {item["bytes"]} 字节')
        if manifest.get('loader'):
            print(f'加载器  {manifest["loader"]["file"]}  {manifest["loader"]["bytes"]} 字节')
        return 0
    if args.command == 'pack-import':
        try:
            print(f'已导入：{flashpack.import_pack(args.pack)}')
        except flashpack.PackError as err:
            print(f'错误：{err}', file=sys.stderr)
            return 1
        return 0
    if args.command == 'flash':
        return _flash(args)
    if args.command == 'emmc-life' and not args.loader and not args.edl:
        try:
            report = emmc_life.read_over_ssh(args.ssh, args.identity, args.known_hosts)
        except emmc_life.LifeError as err:
            print(f'错误：{err}', file=sys.stderr)
            return 1
        print(emmc_life.format_report(report))
        return 0 if report['available'] else 1
    if args.command == 'write-dryrun':
        from . import write_runner, writeplan
        try:
            plan = writeplan.load_plan(args.plan)
        except (writeplan.PlanError, OSError, ValueError) as err:
            print(f'错误：{err}', file=sys.stderr)
            return 1
        print(f'计划摘要：{plan["_sha256"]}（不打开 USB，不写入）')
        reports = write_runner.dry_run_plan(plan, args.backup_dir, args.step)
        for r in reports:
            if r['passed']:
                print(f'[通过] {r["step"]} → {r["target"]}  步骤摘要 {r["step_digest"]}')
                for s in r['segments']:
                    print(f'        扇区 {s["first_sector"]} 起 {s["sectors"]} 个  {s["payload"]}  sha256 {s["sha256"][:16]}…')
            else:
                print(f'[拒绝] {r["step"]}：' + '；'.join(r['errors']))
        return 0 if reports and all(r['passed'] for r in reports) else 1
    if args.command in ('probe', 'backup', 'write', 'emmc-life', 'health'):
        if args.command == 'health':
            try:
                health.validate_label(args.label)
            except ValueError as err:
                print(f'错误：{err}', file=sys.stderr)
                return 1
        mode, port = args.mode, args.port
        if args.command == 'health' and args.wait:
            try:
                device = _wait_for_health_device()
            except ValueError as err:
                print(f'错误：{err}', file=sys.stderr)
                return 1
            mode, port = device['mode'], device['port']
        if mode is None:
            devices, _ = detect.detect()
            if len(devices) != 1:
                print(f'需要恰好一个 9008 设备，现在找到 {len(devices)} 个', file=sys.stderr)
                return 1
            mode, port = devices[0]['mode'], devices[0]['port']
        loader = args.loader or edl_link.default_loader()
        if not loader:
            print('错误：这个版本没有内置加载器，请用 --loader 提供', file=sys.stderr)
            return 1
        job = {'action': 'storage' if args.command == 'emmc-life' else args.command, 'loader': os.path.abspath(loader), 'allow_unknown_loader': args.allow_unknown_loader,
               'mode': mode, 'port': port, 'reset_after': getattr(args, 'reset_after', False)}
        if args.command == 'backup':
            job.update(partitions=args.partition, reread=not args.no_reread, vote=args.vote, keep_reads=args.keep_reads,
                       backup_base=str(paths.backups_dir()))
        if args.command == 'write':
            job.update(plan=os.path.abspath(args.plan), step=args.step, confirm=args.confirm)
        if args.command == 'health':
            job.update(label=args.label, batch=args.batch)
        return _run_job(job, PROBE_TIMEOUT if args.command in ('probe', 'emmc-life') else None)
    if args.command == 'verify':
        manifest, errors = backup.verify_backup(args.folder)
        for e in errors:
            print('错误：' + e)
        print('复核通过' if manifest and not errors else '复核未通过')
        return 0 if manifest and not errors else 1
    writes = []
    for spec in args.write:
        target, _, rest = spec.partition('=')
        image, _, digest = rest.partition('@')
        writes.append({'partition': target, 'image': image, 'sha256': digest})
    report = dryrun.run_dryrun(args.backup_dir, writes)
    path = dryrun.save_report(report, paths.dryruns_dir())
    print(dryrun.format_report(report))
    print(f'报告：{path}')
    return 0 if report['passed'] else 1
