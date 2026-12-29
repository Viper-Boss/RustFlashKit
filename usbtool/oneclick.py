# SPDX-License-Identifier: GPL-3.0-only
"""一键刷机：按签名清单适配 UFI003 / UFI001C。全部写入通过计划校验、三次回读和保护区比对。

分两个阶段，因为加载器只认连接时那一次 configure（块大小也在那时定下）：
- prepare（块大小 512）：预检并备份 NV 和启动链；原厂布局时写新分区表。
- images（块大小 16 KiB）：依次写 aboot、boot、NSHSTATE、rootfs；已经写对的跳过。全部通过后请求一次正常重启。
两个阶段之间要拔插重新进 9008。不写 tz、sbl1、rpm、hyp 和任何基带/NV/校准分区。
"""
import hashlib
import json
import os
import pathlib
import shutil

from . import backup, board_id, flashpack, gpt, gpt_plan, mbn, paths, write_runner, writeplan

PHASES = (('prepare', gpt.SECTOR), ('images', flashpack.BLOCK))
BACKUP_NAMES = ('sbl1', 'sbl1bak', 'aboot', 'abootbak', 'rpm', 'rpmbak', 'tz', 'tzbak', 'hyp', 'hypbak',
                'modem', 'modemst1', 'modemst2', 'fsc', 'fsg', 'sec', 'persist', 'boot',
                'misc', 'ssd', 'splash', 'DDR', 'pad', 'devinfo')


DISK_MARGIN = 200 << 20
GPT_BYTES = (gpt.PRIMARY_SECTORS + gpt.BACKUP_SECTORS) * gpt.SECTOR


class FlashStopped(RuntimeError):
    """停止刷机，已写入的内容不回退。结果留在报告和日志里。"""


def work_dir(pack_dir, fingerprint=None):
    path = paths.local_dir() / 'flash' / pathlib.Path(pack_dir).name
    if fingerprint is not None:
        path = path / fingerprint
    path.mkdir(parents=True, exist_ok=True)
    return path


def protected_ranges(layout):
    names = writeplan.MUST_PROTECT | writeplan.NEVER_WRITE | {'tz'}  # 一键刷机不写 tz
    return [{'name': p['name'], 'first_sector': p['first_sector'], 'sectors': p['sectors']}
            for p in layout['partitions'] if p['name'].lower() in names]


def _save_plan(folder, name, layout, steps):
    plan = {'format': 1, 'kind': 'usbtool-write-plan', 'description': f'{name}:{folder.name}',
            'protected': protected_ranges(layout), 'steps': steps}
    path = folder / f'{name}-plan.json'
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    return writeplan.load_plan(path)


def gpt_plan_file(folder, layout, primary, backup_gpt, adaptive=False):
    new_primary, new_backup, new_layout = gpt_plan.build(primary, backup_gpt, adaptive=adaptive)
    (folder / 'gpt-primary.bin').write_bytes(new_primary)
    (folder / 'gpt-backup.bin').write_bytes(new_backup)
    disk = layout['disk_sectors']
    step = {'name': 'gpt', 'target': 'gpt', 'expected_gpt_sha256': layout['gpt_sha256'],
            'expected_gpt_after_sha256': new_layout['gpt_sha256'],
            'segments': [{'first_sector': 0, 'sectors': gpt.PRIMARY_SECTORS, 'payload': 'gpt-primary.bin',
                          'sha256': hashlib.sha256(new_primary).hexdigest()},
                         {'first_sector': disk - gpt.BACKUP_SECTORS, 'sectors': gpt.BACKUP_SECTORS,
                          'payload': 'gpt-backup.bin', 'sha256': hashlib.sha256(new_backup).hexdigest()}]}
    return _save_plan(folder, 'gpt', layout, [step])


def images_plan_file(folder, pack_dir, manifest, layout):
    by_name = {p['name']: p for p in layout['partitions']}
    steps = []
    for image in flashpack.IMAGES:
        info = manifest['images'][image]
        steps.append({'name': image, 'target': image, 'expected_gpt_sha256': layout['gpt_sha256'],
                      'segments': [{'first_sector': by_name[image]['first_sector'], 'sectors': info['bytes'] // gpt.SECTOR,
                                    'payload': str((pathlib.Path(pack_dir) / info['file']).resolve()),
                                    'sha256': info['sha256']}]})
    return _save_plan(folder, 'images', layout, steps)


def device_fingerprint(read, layout, device, progress=None):
    """读取本机 modemst1 两遍；序列号仅作辅助，不能单独代表设备身份。"""
    parts = [p for p in layout['partitions'] if p['name'] == 'modemst1']
    if len(parts) != 1 or not 0 < parts[0]['sectors'] <= 32768:
        raise FlashStopped('无法取得有界的 modemst1 身份指纹，没有写入')
    p = parts[0]
    first = backup.hash_range(read, p['first_sector'], p['sectors'], progress=progress, label='核对本机指纹 1')
    second = backup.hash_range(read, p['first_sector'], p['sectors'], progress=progress, label='核对本机指纹 2')
    if first != second:
        raise FlashStopped('modemst1 两遍指纹不一致，没有写入')
    identity = {'modemst1_sha256': first, 'serial': device.get('serial'), 'msm_id': device.get('msm_id')}
    fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return fingerprint, first


def check_bootstrap_architecture(read, layout, progress=None):
    """当前 RustSimHub 包是 AArch64，原厂 32 位 TZ/HYP 不能作为已兼容启动链放行。"""
    by_name = {p['name']: p for p in layout['partitions']}
    result = {}
    for name in ('tz', 'hyp'):
        p = by_name.get(name)
        if p is None or not 0 < p['sectors'] <= 32768:
            raise FlashStopped(f'预检未通过：{name} 启动分区缺失或大小无效，未写入设备')
        data = backup.checked_read(read, p['first_sector'], p['sectors'])
        if not mbn.intact(data):
            raise FlashStopped(f'预检未通过：{name} 启动固件无法通过自身哈希检查，未写入设备')
        result[name] = mbn.elf_info(data)['bits']
        if progress:
            progress(f'核对 {name} 启动兼容条件', p['sectors'], p['sectors'])
    legacy = [n for n, bits in result.items() if bits != 64]
    if legacy:
        raise FlashStopped('预检未通过：' + '、'.join(legacy)
                           + ' 仍是32位启动固件，不能直接刷当前64位系统。请先准备匹配的启动组件；未写入设备')
    return result


def _backup_names(layout):
    present = {p['name'] for p in layout['partitions']}
    return [name for name in BACKUP_NAMES if name in present]


def plan_layout(manifest, layout, primary, backup_gpt):
    """只读预检和刷写共用。返回原状态、目标布局，不产生计划文件。"""
    adaptive = manifest['format'] == 2
    state = gpt_plan.classify(layout, adaptive=adaptive)
    if state is None:
        raise FlashStopped('这根棒子的分区表既不是支持的原厂布局，也不是 RustSimHub 布局，没有写入任何内容')
    if writeplan.is_original_device_layout(layout):
        raise FlashStopped('这是原设备的分区布局，一键刷机不会动它')
    planned = layout
    if state == 'stock':
        try:
            _np, _nb, planned = gpt_plan.build(primary, backup_gpt, adaptive=adaptive)
        except gpt_plan.GptPlanError as err:
            raise FlashStopped(f'没有写入任何内容：{err}') from None
    by_name = {p['name']: p for p in planned['partitions']}
    for image, info in manifest['images'].items():
        if image not in by_name or info['bytes'] > by_name[image]['bytes']:
            raise FlashStopped(f'{image} 镜像放不进本机分区，没有写入任何内容')
    return state, planned


def space_budget(manifest, layout=None, rewrite_gpt=False):
    """按可能写入的全部段预算前像、读回副本、每步 GPT 和备份。另留日志等余量。"""
    need = DISK_MARGIN
    if layout is not None:
        need += GPT_BYTES + sum(p['bytes'] for p in layout['partitions'] if p['name'] in BACKUP_NAMES)
    if rewrite_gpt:
        need += GPT_BYTES * (2 + write_runner.READBACK_PASSES)
    for info in manifest['images'].values():
        size = info['bytes']
        need += GPT_BYTES + size
        if size <= write_runner.KEEP_READBACK_BYTES:
            need += size * write_runner.READBACK_PASSES
    free = shutil.disk_usage(paths.local_dir()).free
    return {'required_bytes': need, 'free_bytes': free, 'enough': free >= need}


def _check_space(manifest, *, layout=None, rewrite_gpt=False):
    budget = space_budget(manifest, layout, rewrite_gpt)
    if not budget['enough']:
        need, free = budget['required_bytes'], budget['free_bytes']
        raise FlashStopped(f'磁盘空间不够：还剩 {free >> 20} MiB，至少需要 {(need + (1 << 20) - 1) >> 20} MiB。'
                           '本阶段尚未写入设备')


def _save_record(path, data):
    raw = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True).encode('utf-8')
    temporary = path.with_suffix('.json.partial')
    with open(temporary, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    paths.replace_local_report(temporary, path)
    return hashlib.sha256(raw).hexdigest()


def _verified_backup(target, sha, source_gpt, device, nv_hash):
    manifest, errors = backup.verify_backup(target, expected_digest=sha)
    if errors or not manifest:
        raise FlashStopped('写前备份复核未通过：' + '、'.join(errors))
    identity = manifest.get('device')
    if (not isinstance(identity, dict) or identity.get('chip_ok') is not True or
            any(identity.get(k) != device.get(k) for k in ('serial', 'msm_id', 'loader_sha256'))):
        raise FlashStopped('写前备份的设备身份或加载器与当前连接不符')
    layout = manifest['layout']
    sums = {i['name']: i['sha256'] for i in manifest['items']}
    if (layout['gpt_sha256'] != source_gpt or not manifest['reread_verified']
            or sums.get('modemst1') != nv_hash or set(sums) != set(_backup_names(layout))):
        raise FlashStopped('写前备份的 GPT、设备指纹、分区列表或双读结果与本次准备不符')
    return sums


def _preflight_backup(folder, read, layout, device, nv_hash, log, progress, on_disk_sectors):
    """每次显式准备都独立双读。保留首次索引和每一次备份，旧索引不参与授权。"""
    names = _backup_names(layout)
    target = backup.new_backup_dir(paths.backups_dir()).resolve()
    log(f'备份 NV 和启动链（每个分区读两遍）到 {target}')
    try:
        backup.run_backup(read, target, names, reread=True, progress=progress, device=device,
                          on_disk_sectors=on_disk_sectors, log=log)
    except backup.BackupError as err:
        raise FlashStopped(f'预检未通过，没有写入任何内容：{err}') from None
    sha = backup.file_sha256(target / backup.MANIFEST)
    sums = _verified_backup(target, sha, layout['gpt_sha256'], device, nv_hash)
    if 'tz' in sums and 'tzbak' in sums and sums['tz'] != sums['tzbak']:
        broken = [n for n in ('tz', 'tzbak') if not mbn.intact((target / f'{n}.img').read_bytes())]
        if broken:
            raise FlashStopped('预检未通过，没有写入任何内容：tz 与 tzbak 不一致，并且 ' + '、'.join(broken)
                               + ' 没有通过自身哈希校验')
        log('tz 与 tzbak 是不同构建，但两份自身哈希均通过；两份都保持不写')
    record = folder / 'backup.json'
    if not record.exists():
        _save_record(record, {'folder': str(target), 'sha256': sha})
    return target, sha, sums


def _prepare_protection(layout, sums, read, progress):
    """原厂表中还没有 devinfo。记录目标范围原内容，跨重插核对全部保护区。"""
    protected = {}
    for row in protected_ranges(layout):
        name = row['name']
        if name in sums:
            protected[name] = sums[name]
        elif name == 'devinfo':
            values = [backup.hash_range(read, row['first_sector'], row['sectors'], progress=progress,
                                        label=f'核对 devinfo 预留范围 {i}') for i in (1, 2)]
            if values[0] != values[1]:
                raise FlashStopped('devinfo 预留范围读取不稳，未写入设备')
            protected[name] = values[0]
        else:
            raise FlashStopped(f'写前备份缺少保护区 {name}，未写入设备')
    return protected


def _load_preparation(active_path, expected_digest, binding, layout, device):
    try:
        with active_path.open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError
        active = json.loads(raw.decode('utf-8'))
        if not isinstance(active, dict) or active.get('format') != 2:
            raise ValueError
    except (OSError, ValueError, RecursionError):
        raise FlashStopped('没有有效的本次准备阶段记录，请从头开始一键刷机') from None
    if expected_digest is not None and hashlib.sha256(raw).hexdigest() != expected_digest:
        raise FlashStopped('本次准备阶段记录已被替换，请从头开始一键刷机')
    for key, name in (('fingerprint', '设备身份'), ('modemst1_sha256', '设备身份'), ('board', '板型标签'),
                      ('manifest_sha256', '刷机包清单'), ('target_gpt_sha256', '目标 GPT'),
                      ('loader_sha256', '加载器')):
        if active.get(key) != binding[key]:
            raise FlashStopped(f'第二阶段的{name}与准备阶段不符，本阶段未写入。请核对棒子与刷机包')
    try:
        target = pathlib.Path(active['backup'])
        if (not target.is_absolute() or target.parent != paths.backups_dir().resolve()
                or target.resolve() != target or (target / 'prepare.json').read_bytes() != raw):
            raise ValueError
    except (KeyError, OSError, ValueError, TypeError, RuntimeError):
        raise FlashStopped('写前备份目录或对应的准备记录无效，请重新核对') from None
    sums = _verified_backup(target, active.get('backup_sha256'), active.get('source_gpt_sha256'), device,
                            binding['modemst1_sha256'])
    protected = active.get('protected')
    names = {row['name'] for row in protected_ranges(layout)}
    if (not isinstance(protected, dict) or set(protected) != names
            or any(protected[name] != sums.get(name) for name in names if name != 'devinfo' or name in sums)):
        raise FlashStopped('保护区与写前备份记录不一致，本阶段未写入')
    return active


def _run_plan_step(plan, step, read, ep_out, ep_in, payload_size, log, progress, on_disk_sectors, tool_version, retry,
                   protected):
    digest = writeplan.step_digest(plan, step)
    marker = write_runner.attempts_dir() / f'{digest}.json'
    repeated = marker.exists()
    if repeated and retry is not True:
        raise FlashStopped(f'{step["name"]} 已有写入记录，当前读数仍需改写。检查报告后，需要你再次确认才会重试')
    try:
        report, folder = write_runner.run_step(plan, step['name'], digest, read, ep_out, ep_in, log=log,
                                               progress=progress, on_disk_sectors=on_disk_sectors,
                                               tool_version=tool_version, preconfigured_payload=payload_size,
                                               expected_protected=protected, retry=repeated)
    except write_runner.WriteRefused as err:
        raise FlashStopped(str(err)) from None
    if report['status'] != 'verified':
        raise FlashStopped(f'{step["name"]} 写入后核对未通过（{report["status"]}），已停止。报告：{folder}')
    return str(folder), repeated


def already_written(read, segment, progress=None):
    for index in range(write_runner.READBACK_PASSES):
        actual = backup.hash_range(read, segment['first_sector'], segment['sectors'], progress=progress,
                                   label=f'核对 {segment["first_sector"]} 第 {index + 1} 遍')
        if actual != segment['sha256']:
            if index == 0:
                return False
            raise FlashStopped('目标区读取不一致，不能判定为已写入，未自动重写该步骤')
    return True


def run_session(pack_dir, phase, read, ep_out, ep_in, device, log=print, progress=None, on_disk_sectors=None,
                tool_version='', retry=False, expected_fingerprint=None, expected_manifest_sha256=None,
                expected_preparation_sha256=None):
    """执行一个阶段。返回 {'phase', 'done', 'written', 'skipped', ...}；失败抛 FlashStopped 或写入异常。"""
    if phase not in dict(PHASES):
        raise FlashStopped('未知刷机阶段')
    active_path = paths.local_dir() / 'flash' / pathlib.Path(pack_dir).name / 'active-device.json'
    if phase == 'prepare':
        # 在任何可能失败的检查前撤销旧交接。这里不能调用 work_dir，拒绝的设备无需创建刷写目录。
        active_path.unlink(missing_ok=True)
    try:
        manifest_sha = flashpack.manifest_digest(pack_dir)
    except flashpack.PackError as err:
        raise FlashStopped(f'刷机包清单读取失败：{err}') from None
    if expected_manifest_sha256 is not None and manifest_sha != expected_manifest_sha256:
        raise FlashStopped('刷机包清单与确认时不符，请重新导入')
    manifest = flashpack.check_imported(pack_dir, deep=True, expected_digest=manifest_sha)
    if manifest is None:
        raise FlashStopped('刷机包校验失败，请重新导入')
    if device.get('chip_ok') is not True or not device.get('msm_id'):
        raise FlashStopped('芯片不是已确认的 MSM8916，停止')
    if not isinstance(device.get('serial'), str) or not device['serial'].strip():
        raise FlashStopped('未取得芯片序列号，无法核对设备身份，请重新进入 9008')
    layout, primary, backup_gpt = backup.read_layout(read, on_disk_sectors)
    state, planned = plan_layout(manifest, layout, primary, backup_gpt)
    board = board_id.identify(read, layout, progress)
    log('棒子型号：' + board_id.describe(board))
    wanted = flashpack.supported_families(manifest)
    if board['family'] not in wanted:
        raise FlashStopped(f'这个刷机包是给 {"、".join(wanted)} 的，这根棒子是 {board_id.describe(board)}。没有写入任何内容')
    fingerprint, nv_hash = device_fingerprint(read, layout, device, progress)
    if expected_fingerprint is not None and fingerprint != expected_fingerprint:
        raise FlashStopped('当前设备与本次指定的棒子不符，没有写入')
    bootstrap_architecture = check_bootstrap_architecture(read, layout, progress)
    folder = work_dir(pack_dir, fingerprint)
    result = {'phase': phase, 'layout_state': state, 'board': board, 'device_fingerprint': fingerprint,
              'manifest_sha256': manifest_sha, 'bootstrap_architecture': bootstrap_architecture,
              'written': [], 'skipped': [], 'reports': [], 'retry_used': False}
    binding = {'fingerprint': fingerprint, 'modemst1_sha256': nv_hash, 'board': board,
               'manifest_sha256': manifest_sha, 'loader_sha256': device.get('loader_sha256'),
               'target_gpt_sha256': planned['gpt_sha256']}
    payload = dict(PHASES)[phase]

    def execute(plan, step, protected):
        log(f'写入 {step["name"]}')
        report, repeated = _run_plan_step(plan, step, read, ep_out, ep_in, payload, log, progress,
                                           on_disk_sectors, tool_version, retry is True and not result['retry_used'],
                                           protected)
        result['reports'].append(report)
        result['written'].append(step['name'])
        result['retry_used'] |= repeated

    if phase == 'prepare':
        _check_space(manifest, layout=layout, rewrite_gpt=state == 'stock')
        target, sha, sums = _preflight_backup(folder, read, layout, device, nv_hash, log, progress, on_disk_sectors)
        result['backup'] = str(target)
        protected = _prepare_protection(planned, sums, read, progress)
        active = dict(binding, format=2, backup=str(target), backup_sha256=sha,
                      source_gpt_sha256=layout['gpt_sha256'], protected=protected)
        _save_record(target / 'prepare.json', active)
        # 双读备份需要时间。再次检查剩余空间，不允许改完 GPT 才发现系统前像放不下。
        _check_space(manifest, rewrite_gpt=state == 'stock')
        if state == 'stock':
            try:
                plan = gpt_plan_file(folder, layout, primary, backup_gpt, adaptive=manifest['format'] == 2)
            except gpt_plan.GptPlanError as err:
                raise FlashStopped(f'没有写入任何内容：{err}') from None
            execute(plan, plan['steps'][0], protected)
        else:
            result['skipped'].append('gpt')
        result['preparation_sha256'] = _save_record(active_path, active)
        result['done'] = False
        return result
    if state != 'target':
        raise FlashStopped('分区表还不是 RustSimHub 布局，请从头开始一键刷机')
    active = _load_preparation(active_path, expected_preparation_sha256, binding, layout, device)
    result['backup'] = active['backup']
    _check_space(manifest)
    # 即使所有报错步骤都已落盘、将跳过写入，也不能跳过保护区复核。
    for row in protected_ranges(layout):
        actual = backup.hash_range(read, row['first_sector'], row['sectors'], progress=progress,
                                   label=f'核对准备阶段保护区 {row["name"]}')
        if actual != active['protected'][row['name']]:
            raise FlashStopped(f'保护区 {row["name"]} 与准备阶段不一致，本阶段未写入')
    plan = images_plan_file(folder, pack_dir, manifest, layout)
    for step in plan['steps']:
        segment = step['segments'][0]
        if already_written(read, segment, progress):
            log(f'{step["name"]} 三遍核对均与目标一致，跳过')
            result['skipped'].append(step['name'])
            continue
        execute(plan, step, active['protected'])
    active_path.unlink()
    result['done'] = True
    return result
