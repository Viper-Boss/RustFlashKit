# SPDX-License-Identifier: GPL-3.0-only
"""EDL 工作子进程。界面把任务写成 JSON 文件交给它；它用 '@@USBTOOL ' 前缀的 JSON 行回报事件。

放在子进程里是为了：edl 的输出/全局状态不污染界面；超时或取消时可以直接结束进程。
"""
import json
import os
import subprocess
import sys
import threading
import time
import traceback
import uuid
import re

from . import backup, board_id, health, paths, policy

PREFIX = '@@USBTOOL '
ACTIONS = ('probe', 'backup', 'write', 'storage', 'flash', 'health', 'preflight')
# 看门狗时限（秒）：连接阶段为整体上限；读取阶段为“多久没有任何进展”的上限。
CONNECT_LIMIT = 90
STALL_LIMIT = 120
WATCHDOG_EXIT = 4
MISSED_HELLO_HINT = '若是刚连接：设备进入 9008 后只发一次 Sahara Hello，请拔掉 USB 重新进入 9008 后立即操作。'
WATCHDOG = None


class Watchdog:
    """阶段超时后回报错误并直接结束进程（edl 的阻塞读无法从外部打断）。不重试、不重启设备。"""

    def __init__(self, on_expire=None, interval=1.0):
        self.lock = threading.Lock()
        self.phase, self.limit, self.last = None, None, time.monotonic()
        self.on_expire = on_expire or self.expire
        self.interval = interval
        self.may_write = False
        self.stopped = threading.Event()
        threading.Thread(target=self.loop, daemon=True).start()

    def arm(self, phase, limit):
        with self.lock:
            self.phase, self.limit, self.last = phase, limit, time.monotonic()

    def kick(self):
        with self.lock:
            self.last = time.monotonic()

    def stop(self):
        self.stopped.set()

    def loop(self):
        while not self.stopped.wait(self.interval):
            with self.lock:
                expired = self.limit is not None and time.monotonic() - self.last > self.limit
                phase, limit = self.phase, self.limit
            if expired:
                self.on_expire(phase, limit)
                return

    def expire(self, phase, limit):
        hint = MISSED_HELLO_HINT if phase == 'connect' else '读取停滞，设备可能已断开或卡住。'
        outcome = '写入结果可能不完整，请检查报告后再处理；未自动重试。' if self.may_write else '未写入设备，未自动重试。'
        emit('error', message=f'{phase} 阶段超过 {limit} 秒没有进展，已停止。{hint}{outcome}')
        os._exit(WATCHDOG_EXIT)


def emit(kind, **data):
    sys.stdout.write(PREFIX + json.dumps({'type': kind, **data}, ensure_ascii=False) + '\n')
    sys.stdout.flush()
    if WATCHDOG is not None and kind in ('progress', 'log'):
        WATCHDOG.kick()


class Tee:
    """把输出同时写到原输出和日志文件，排查时不依赖界面或控制台。"""

    def __init__(self, primary, log):
        self.primary, self.log = primary, log

    def write(self, data):
        self.log.write(data)
        self.log.flush()
        if self.primary is not None:
            self.primary.write(data)
        return len(data)

    def flush(self):
        self.log.flush()
        if self.primary is not None:
            self.primary.flush()

    def isatty(self):
        return False


def validate_job(job):
    if job.get('action') not in ACTIONS:
        raise ValueError('未知任务类型')
    if job.get('mode') not in ('serial', 'usb'):
        raise ValueError('未知连接方式')
    if job['action'] == 'health':
        health.validate_label(job.get('label'))
        if not isinstance(job.get('batch', ''), str) or len(job.get('batch', '')) > 64:
            raise ValueError('批次名称限 64 字符')
        if job.get('reset_after'):
            raise ValueError('只读体检不自动重启，请拔插恢复正常开机')
    if job['action'] == 'backup':
        names = job.get('partitions')
        if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
            raise ValueError('备份任务需要分区列表')
    if job['action'] in ('flash', 'preflight'):
        if job.get('reset_after') or job['mode'] != 'usb':
            raise ValueError('请使用 USB 方式，不允许附加重启请求')
        if not job.get('port') or not job.get('pack_dir'):
            raise ValueError('需要绑定 9008 端口与刷机包')
        bindings = ['expected_manifest_sha256', 'loader_sha256']
        if job.get('phase') == 'images':
            bindings.extend(['expected_fingerprint', 'expected_preparation_sha256'])
        for name in bindings:
            if not isinstance(job.get(name), str) or not re.fullmatch('[0-9a-f]{64}', job[name]):
                raise ValueError(f'缺少本次任务的有效核对信息 {name}')
    if job['action'] == 'flash':
        from . import oneclick
        if job['mode'] != 'usb':
            raise ValueError('刷机只支持 USB（WinUSB）方式')
        if job.get('confirmed') is not True or not isinstance(job.get('pack_dir'), str):
            raise ValueError('一键刷机需要用户确认和已导入的刷机包')
        if (job.get('phase'), job.get('chunk')) not in oneclick.PHASES:
            raise ValueError('未知的刷机阶段')
    if job['action'] == 'write':
        if job['mode'] != 'usb':
            raise ValueError('写入只支持 USB（WinUSB）方式')
        if job.get('reset_after'):
            raise ValueError('写入任务不允许自动重启设备')
        if not all(isinstance(job.get(k), str) and job.get(k) for k in ('plan', 'step', 'confirm')):
            raise ValueError('写入任务需要计划文件、步骤名和确认摘要')


def run(job, link_factory=None):
    """体检在连接前创建未完成报告，连接失败也必须留档。"""
    validate_job(job)
    if job['action'] != 'health':
        return _run(job, link_factory)
    folder = backup.new_backup_dir(health.reports_dir())
    report = health.new_report(job['label'], job.get('batch', ''))
    health.save_report(folder, report)
    emit('log', message=f'体检报告目录：{folder}（仅报告，不保存全盘镜像）')
    prepared = dict(job, _health_folder=folder, _health_report=report)
    try:
        return _run(prepared, link_factory)
    except Exception as err:
        report['status'] = 'incomplete'
        report['error'] = str(err)
        if isinstance(getattr(err, 'device', None), dict):
            report['device'] = err.device
        health.save_report(folder, report)
        raise


def _run(job, link_factory=None):
    validate_job(job)
    from . import edl_link
    digest, label = edl_link.check_loader(job['loader'], job.get('allow_unknown_loader', False))
    if job.get('loader_sha256', digest) != digest:
        raise ValueError('加载器已改变，未连接设备')
    if job['action'] in ('flash', 'preflight'):
        from . import flashpack
        manifest = flashpack.check_imported(job['pack_dir'], expected_digest=job['expected_manifest_sha256'])
        if manifest is None:
            raise ValueError('刷机包与确认的清单不符，未连接设备')
        loader = manifest.get('loader')
        if (loader and digest != loader['sha256']) or (not loader and digest not in policy.KNOWN_LOADERS):
            raise ValueError('加载器与签名清单或可信名单不符，未连接设备')
    emit('log', message=f'加载器：{label}（sha256 {digest[:16]}…）')
    if link_factory is None:
        from . import detect
        devices, notes = detect.detect()
        if (any('枚举失败' in n for n in notes) or len(devices) != 1 or devices[0]['mode'] != job['mode']
                or (job.get('port') and devices[0]['port'] != job['port'])):
            raise ValueError('需要只连接一个 9008 棒子，且与选择的端口一致；请重新检测设备。' + '；'.join(notes))
        job['port'] = devices[0]['port']
        link_factory = edl_link.EdlLink
    if WATCHDOG is not None:
        WATCHDOG.arm('connect', CONNECT_LIMIT)
    write_payload = plan = None
    if job['action'] == 'write':
        from . import firehose_write, writeplan
        plan = writeplan.load_plan(job['plan'])
        step = writeplan.find_step(plan, job['step'])
        step_sha = writeplan.step_digest(plan, step)
        if len(job['confirm']) < 16 or not step_sha.startswith(job['confirm'].lower()):
            raise ValueError(f'--confirm 与步骤摘要不符（{step_sha}），未连接设备')
        write_payload = firehose_write.chunk_size(step['segments'])
        link = link_factory(job['loader'], job['mode'], job.get('port', ''), log=lambda m: emit('log', message=m),
                            write_payload=write_payload)
    elif job['action'] == 'flash':
        link = link_factory(job['loader'], job['mode'], job.get('port', ''), log=lambda m: emit('log', message=m),
                            write_payload=job['chunk'])
    else:
        link = link_factory(job['loader'], job['mode'], job.get('port', ''), log=lambda m: emit('log', message=m))
    if WATCHDOG is not None:
        WATCHDOG.arm('read', STALL_LIMIT)
    try:
        device = link.device_info()
        device['loader_sha256'] = digest
        emit('device', device=device)
        if job['action'] == 'health':
            job['_health_report']['device'] = device
            health.save_report(job['_health_folder'], job['_health_report'])

        def progress(label, done, total):
            emit('progress', label=label, done=done, total=total)

        if job['action'] == 'preflight':
            from . import oneclick
            if not device.get('msm_id') or not device.get('serial') or device.get('chip_ok') is not True:
                raise ValueError('无法核对设备，请重新拔插进入 9008。')
            if not flashpack.check_imported(job['pack_dir'], deep=True, expected_digest=job['expected_manifest_sha256']):
                raise ValueError('镜像完整性核对失败。')
            layout, primary, secondary = backup.read_layout(link.read, link.set_disk_sectors)
            state, _ = oneclick.plan_layout(manifest, layout, primary, secondary)
            board = board_id.identify(link.read, layout, progress)
            if board['family'] not in flashpack.supported_families(manifest):
                raise ValueError('固件包与设备型号标签不匹配。')
            fingerprint, _ = oneclick.device_fingerprint(link.read, layout, device, progress)
            arch = oneclick.check_bootstrap_architecture(link.read, layout, progress)
            space = oneclick.space_budget(manifest, layout, state == 'stock')
            if not space['enough']:
                raise ValueError('本机磁盘空间不足，请先腾出备份和读回所需空间。')
            emit('result', action='preflight', result=dict(board=board, state=state, arch=arch, space=space,
                                                         device_fingerprint=fingerprint))
        elif job['action'] == 'flash':
            from . import __version__, oneclick
            if device.get('msm_id') is None:
                raise ValueError('设备连接前已处于 Firehose 模式。请拔插重新进入 9008；未写入')
            ep_out, ep_in = link.endpoints()
            log = lambda m: emit('log', message=m)
            try:
                result = oneclick.run_session(job['pack_dir'], job['phase'], link.read, ep_out, ep_in, device, log=log,
                                              progress=progress, on_disk_sectors=link.set_disk_sectors,
                                              tool_version=__version__, retry=job.get('retry', False),
                                              expected_fingerprint=job.get('expected_fingerprint'),
                                              expected_manifest_sha256=job['expected_manifest_sha256'],
                                              expected_preparation_sha256=job.get('expected_preparation_sha256'))
            except oneclick.FlashStopped as err:
                raise ValueError(str(err)) from None
            if result['done']:
                log('全部写入并校验通过，请求设备正常重启（仅一次）')
                link.reset()
            emit('result', action='flash', result=result)
        elif job['action'] == 'health':
            folder = job['_health_folder']
            report = health.run(link.read, folder, job['label'], job.get('batch', ''), device,
                                progress, link.set_disk_sectors, lambda m: emit('log', message=m),
                                initial_report=job['_health_report'])
            emit('result', action='health', report=report, folder=str(folder))
        elif job['action'] == 'storage':
            from . import emmc_life
            emit('result', action='storage', report=emmc_life.from_firehose(link.storage_info()))
        elif job['action'] == 'probe':
            layout, _p, _b = backup.read_layout(link.read, link.set_disk_sectors)
            board = board_id.identify(link.read, layout, progress)
            emit('result', action='probe', device=device, layout=layout, board=board,
                 warnings=policy.ufi003_warnings(layout))
        elif job['action'] == 'write':
            from . import __version__, write_runner
            if device.get('msm_id') is None:
                raise ValueError('设备连接前已处于 Firehose 模式，本次 configure 不是加载器启动后的第一次，'
                                 '加载器可能忽略 SkipWrite=0。请拔插重新进入 9008 后立即执行写入；未写入')
            ep_out, ep_in = link.endpoints()
            report, folder = write_runner.run_step(plan, job['step'], job['confirm'], link.read, ep_out, ep_in,
                                                   log=lambda m: emit('log', message=m), progress=progress,
                                                   on_disk_sectors=link.set_disk_sectors, tool_version=__version__,
                                                   preconfigured_payload=write_payload, device=device)
            emit('result', action='write', folder=str(folder), status=report['status'], passed=report['passed'])
        else:
            if job.get('expected_gpt'):
                current, _, _ = backup.read_layout(link.read, link.set_disk_sectors)
                if current['gpt_sha256'] != job['expected_gpt']:
                    raise ValueError('分区表与选择时不同，请先重新读取。')
            folder = backup.new_backup_dir(job.get('backup_base') or paths.backups_dir())
            emit('log', message=f'备份目录：{folder}')
            manifest = backup.run_backup(link.read, folder, job['partitions'], reread=job.get('reread', True), vote=job.get('vote', False), keep_reads=job.get('keep_reads', False),
                                         progress=progress, device=device, on_disk_sectors=link.set_disk_sectors,
                                         log=lambda m: emit('log', message=m))
            emit('result', action='backup', folder=str(folder), manifest=manifest)
        if job.get('reset_after'):
            emit('log', message='请求设备正常重启（仅一次）')
            link.reset()
            emit('log', message='设备已确认重启请求；是否回到正常系统需另行核对')
    finally:
        link.close()


def log_path(job_path):
    folder = paths.local_dir() / 'logs'
    folder.mkdir(parents=True, exist_ok=True)
    return folder / (os.path.splitext(os.path.basename(job_path))[0] + '.log')


def main(job_path, watchdog=True):
    global WATCHDOG
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    log = open(log_path(job_path), 'a', encoding='utf-8')
    old = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = Tee(old[0], log), Tee(old[1], log)
    emit('log', message=f'日志文件：{log.name}')
    if watchdog:
        WATCHDOG = Watchdog()
    try:
        with open(job_path, encoding='utf-8') as stream:
            job = json.load(stream)
        if WATCHDOG is not None:
            WATCHDOG.may_write = job.get('action') in ('flash', 'write')
        from . import device_lock
        with device_lock.exclusive():
            run(job)
        return 0
    except Exception as err:  # 所有失败都回报给界面，不自动重试、不自动重启设备
        emit('error', message=str(err), detail=traceback.format_exc())
        return 1
    finally:
        if WATCHDOG is not None:
            WATCHDOG.stop()
            WATCHDOG = None
        sys.stdout, sys.stderr = old
        log.close()


def worker_command(job_path):
    if getattr(sys, 'frozen', False):
        return [sys.executable, 'worker', str(job_path)]
    return [sys.executable, '-m', 'usbtool', 'worker', str(job_path)]


def start(job):
    """界面侧：写任务文件并启动子进程，返回 Popen。"""
    jobs = paths.local_dir() / 'jobs'
    jobs.mkdir(parents=True, exist_ok=True)
    job_path = jobs / f'job-{time.strftime("%Y%m%d-%H%M%S")}-{job["action"]}-{uuid.uuid4().hex[:12]}.json'
    job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding='utf-8')
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    return subprocess.Popen(worker_command(job_path), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, cwd=str(paths.local_dir()), creationflags=flags,
                            encoding='utf-8', errors='replace', env=paths.child_env())


def parse_line(line):
    """把子进程的一行输出解析成事件；普通 edl 输出返回 log 事件。"""
    line = line.rstrip('\r\n')
    if line.startswith(PREFIX):
        try:
            return json.loads(line[len(PREFIX):])
        except ValueError:
            pass
    return {'type': 'log', 'message': line}
