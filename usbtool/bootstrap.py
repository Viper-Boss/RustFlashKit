# SPDX-License-Identifier: GPL-3.0-only
"""One bounded experimental 32->64 bit bootstrap profile. No USB opening here.

Ordinary plans still cannot write hyp. This profile permits only two exact,
locally verified reference payloads and a TZ-only GPT relocation, bound to one
device fingerprint. It never changes SBL/RPM, backup firmware, modem or NV.
"""
import hashlib
import json
import pathlib
import re
import struct
import zlib

from . import backup, board_id, gpt, gpt_plan, mbn

PROFILE = 'msm8916-reference64-experiment-v1'
FIELDS = {'bootstrap_profile', 'bootstrap_direction', 'device_fingerprint'}
OLD_TZ = (270336, 1024)
NEW_TZ = (524288, 2048)
HYP = (272384, 1024)
OLD_TZ_SHA = 'd3bc9ed2213c178226fa2dea63977c598c8a16bbd3a96dea738ca46188bd2a52'
OLD_HYP_SHA = 'd48bff77d25ec04c77a8bc0bb676518f81cdaeb9a80ec6f0d8ca9cc16997f3b1'
SOURCE_TZ_SHA = 'a3ebdf690014ca5f1169699a2a30efdabbfa6296ffc6373278aa2a01d855b077'
NEW_TZ_SHA = '8481892fe56fc810e4322b7e6838bf071695e4fc1380c16b21973d7fab325363'
NEW_HYP_SHA = 'cc012a5f8c65be85ff03ac3101051e71e69521eeaa3c2975dae00d0ba197560b'


class BootstrapError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise BootstrapError('启动组件方案拒绝：'+message)


def profile(plan):
    present = FIELDS & set(plan)
    if not present:
        return False
    require(present == FIELDS and plan['bootstrap_profile'] == PROFILE, '未知或不完整的受限方案')
    require(plan['bootstrap_direction'] in ('upgrade','rollback'), '未知方向')
    require(isinstance(plan['device_fingerprint'], str)
            and re.fullmatch('[0-9a-f]{64}', plan['device_fingerprint']), '缺少逐机身份绑定')
    require(isinstance(plan.get('steps'),list) and all(isinstance(s,dict) for s in plan['steps']), '步骤格式无效')
    expected = ['gpt','tz','hyp'] if plan['bootstrap_direction']=='upgrade' else ['hyp','gpt']
    require([s.get('target') for s in plan.get('steps',[])] == expected, '步骤顺序或目标不符合固定方案')
    return True


def validate_step(plan, step, layout, current_primary=None, new_layout=None):
    if not profile(plan):
        return False
    direction, target = plan['bootstrap_direction'], step['target']
    require(gpt_plan.classify(layout, adaptive=True) == 'target', '只适用于已确认的 RustSimHub 目标布局')
    by_name = {p['name']:p for p in layout['partitions']}
    require('tz' in by_name and 'hyp' in by_name, '缺少启动分区')
    expected_tz = OLD_TZ if direction=='upgrade' and target=='gpt' else NEW_TZ
    require((by_name['tz']['first_sector'],by_name['tz']['sectors']) == expected_tz, '当前 tz 位置不符')
    require((by_name['hyp']['first_sector'],by_name['hyp']['sectors']) == HYP, 'hyp 位置不符')
    if target == 'gpt':
        if direction == 'upgrade':
            require(not any(p['first_sector'] < NEW_TZ[0]+NEW_TZ[1] and NEW_TZ[0] <= p['last_sector']
                            for p in layout['partitions']), '新 tz 空间不是未分配区域')
        if new_layout is not None:
            wanted = NEW_TZ if direction=='upgrade' else OLD_TZ
            new_part = next((p for p in new_layout['partitions'] if p['name']=='tz'), None)
            require(new_part and (new_part['first_sector'],new_part['sectors'])==wanted, '新 tz 范围不符')
            require(current_primary is not None, '迁移时必须提供原始 GPT')
    else:
        require(target in ('tz','hyp'), '不是允许的受限组件')
        segs = step['segments']
        require(len(segs)==1, '组件只能有一个完整写入段')
        expected_sha = NEW_TZ_SHA if target=='tz' else (NEW_HYP_SHA if direction=='upgrade' else OLD_HYP_SHA)
        expected_range = NEW_TZ if target=='tz' else HYP
        require((segs[0]['first_sector'],segs[0]['sectors'])==expected_range
                and segs[0]['sha256']==expected_sha, '载荷或范围不在固定允许列表')
    return True


def validate_gpt_rows(plan, current_primary, new_primary):
    # Import at runtime: writeplan imports this module for the optional profile.
    from .writeplan import gpt_entries_by_name
    old, new = gpt_entries_by_name(current_primary), gpt_entries_by_name(new_primary)
    require(set(old)==set(new), 'GPT 不得新增或删除分区')
    for name, row in old.items():
        if name == 'tz':
            require(row[:32]==new[name][:32] and row[48:]==new[name][48:], 'tz 只能更改起止扇区')
        else:
            require(row==new[name], 'GPT 改动了其他表项：'+name)


def verify_live(plan, step, read, layout, device, progress=None):
    if not profile(plan):
        return
    from .oneclick import device_fingerprint
    require(device and device.get('chip_ok') is True and device.get('msm_id') is not None,
            '必须重新进入 9008 并核对芯片')
    require(board_id.identify(read, layout, progress)['family']=='UFI001C', '不是本方案已核对的固件板型')
    fingerprint, _ = device_fingerprint(read, layout, device, progress)
    require(fingerprint==plan['device_fingerprint'], '本机身份与批准方案不同')
    direction, target = plan['bootstrap_direction'], step['target']
    old = backup.hash_range(read, *OLD_TZ, progress=progress, label='核对原 tz 恢复副本')
    require(old==OLD_TZ_SHA, '原 tz 区域不等于已备份内容')
    hyp_expected = NEW_HYP_SHA if direction=='rollback' and target=='hyp' else OLD_HYP_SHA
    require(backup.hash_range(read,*HYP,progress=progress,label='核对当前 hyp')==hyp_expected,
            '当前 hyp 内容与此阶段不符')
    if direction=='rollback' or target=='hyp':
        require(backup.hash_range(read,*NEW_TZ,progress=progress,label='核对新 tz')==NEW_TZ_SHA,
                '新 tz 尚未验证或已改变')
    slot_stable=None
    if direction=='upgrade' and target=='gpt':
        first=backup.hash_range(read,*NEW_TZ,progress=progress,label='核对新 tz 空间读取 1')
        second=backup.hash_range(read,*NEW_TZ,progress=progress,label='核对新 tz 空间读取 2')
        require(first==second, '新 tz 空间读取不稳定')
        slot_stable=True
    return {'profile':PROFILE,'direction':direction,'device_fingerprint':fingerprint,
            'original_tz_verified':True,'current_hyp_verified':True,'new_tz_space_read_stable':slot_stable}


def relocate_tz(primary, secondary):
    """Offline proposal only: change exactly the TZ LBA fields and GPT CRCs."""
    disk = gpt.disk_sectors_from_primary(primary)
    layout = gpt.parse_gpt(primary, secondary, disk)
    dummy = {'bootstrap_profile':PROFILE,'bootstrap_direction':'upgrade','device_fingerprint':'0'*64,
             'steps':[{'target':n} for n in ('gpt','tz','hyp')]}
    validate_step(dummy, dummy['steps'][0], layout)
    header = gpt.parse_header(primary[512:1024],1)
    table = bytearray(primary[1024:1024+header['count']*128])
    index = next(p['index'] for p in layout['partitions'] if p['name']=='tz')
    struct.pack_into('<QQ',table,(index-1)*128+32,NEW_TZ[0],sum(NEW_TZ)-1)
    checksum=zlib.crc32(table)
    padded=bytes(table)+bytes(32*512-len(table))
    old_header=primary[512:604]
    new_primary=primary[:512]+gpt_plan._header(old_header,1,disk-1,2,checksum)+padded
    new_secondary=padded+gpt_plan._header(old_header,disk-1,1,disk-33,checksum)
    new_layout=gpt.parse_gpt(new_primary,new_secondary,disk)
    validate_step(dummy,dummy['steps'][0],layout,primary,new_layout)
    validate_gpt_rows(dummy,primary,new_primary)
    return new_primary,new_secondary,new_layout


def reference_payloads(folder, tz_path, hyp_path):
    """Keep every loadable byte/signature; remove unrelated raw-partition tail."""
    tz=pathlib.Path(tz_path).read_bytes(); hyp=pathlib.Path(hyp_path).read_bytes()
    require(hashlib.sha256(tz).hexdigest()==SOURCE_TZ_SHA
            and hashlib.sha256(hyp).hexdigest()==NEW_HYP_SHA, '参考快照来源摘要不符')
    require(mbn.intact(tz) and mbn.intact(hyp), '参考组件自身哈希不完整')
    info=mbn.elf_info(tz)
    require(info['bits']==64 and struct.unpack_from('<Q',tz,40)[0]==0
            and struct.unpack_from('<H',tz,60)[0]==0, '参考 TZ ELF 节表形式不符')
    end=max(h[1]+h[4] for h in info['headers'] if h[4])
    require(end<=NEW_TZ[1]*512, '有效代码放不进新空间，禁止截断')
    clean=tz[:end].ljust(NEW_TZ[1]*512,b'\0')
    require(hashlib.sha256(clean).hexdigest()==NEW_TZ_SHA and mbn.intact(clean), '清理尾部后的参考摘要不符')
    require(all(tz[h[1]:h[1]+h[4]]==clean[h[1]:h[1]+h[4]] for h in info['headers']), '有效程序段被改变')
    folder=pathlib.Path(folder); folder.mkdir(parents=True,exist_ok=False)
    result={}
    for name,data in (('tz',clean),('hyp',hyp)):
        path=folder/(name+'-reference64.img')
        with path.open('xb') as stream: stream.write(data)
        result[name]=path
    (folder/'source.json').write_text(json.dumps({'source_tz_sha256':SOURCE_TZ_SHA,'tz_sha256':NEW_TZ_SHA,
         'loadable_end':end,'all_loadable_segments_identical':True,'hyp_sha256':NEW_HYP_SHA},indent=2))
    return result


def build_plans(folder, primary, secondary, fingerprint, new_tz_path, new_hyp_path, old_hyp_path):
    """Prepare reviewable upgrade and inverse plans without opening a device."""
    from . import writeplan
    files = [(pathlib.Path(new_tz_path).resolve(),NEW_TZ_SHA,NEW_TZ[1]*512,64),
             (pathlib.Path(new_hyp_path).resolve(),NEW_HYP_SHA,HYP[1]*512,64),
             (pathlib.Path(old_hyp_path).resolve(),OLD_HYP_SHA,HYP[1]*512,32)]
    for path, digest, size, bits in files:
        require(path.is_file() and path.stat().st_size==size and backup.file_sha256(path)==digest,
                '候选文件大小或摘要不符：'+path.name)
        data=path.read_bytes()
        require(mbn.intact(data) and mbn.elf_info(data)['bits']==bits, '候选 MBN 内容或类别不符：'+path.name)
    new_primary,new_secondary,new_layout=relocate_tz(primary,secondary)
    disk=gpt.disk_sectors_from_primary(primary)
    old_layout=gpt.parse_gpt(primary,secondary,disk)
    folder=pathlib.Path(folder)
    folder.parent.mkdir(parents=True,exist_ok=True)
    folder.mkdir(exist_ok=False)
    blobs={'before-primary.bin':primary,'before-backup.bin':secondary,
           'after-primary.bin':new_primary,'after-backup.bin':new_secondary}
    for name,data in blobs.items():
        with (folder/name).open('xb') as stream: stream.write(data)
    protected=[{'name':p['name'],'first_sector':p['first_sector'],'sectors':p['sectors']}
               for p in old_layout['partitions'] if p['name'] in gpt_plan.PROTECTED and p['name'] not in ('tz','hyp')]
    protected.append({'name':'tz-original-recovery','first_sector':OLD_TZ[0],'sectors':OLD_TZ[1]})
    def gpt_step(direction,before,after,prefix):
        names=[prefix+'-primary.bin',prefix+'-backup.bin']
        return {'name':'gpt-'+direction,'target':'gpt','expected_gpt_sha256':before['gpt_sha256'],
                'expected_gpt_after_sha256':after['gpt_sha256'],
                'segments':[{'first_sector':first,'sectors':count,'payload':name,
                             'sha256':hashlib.sha256(blobs[name]).hexdigest()}
                            for first,count,name in ((0,34,names[0]),(disk-33,33,names[1]))]}
    def image_step(name,target,digest,path,span):
        return {'name':name,'target':target,'expected_gpt_sha256':new_layout['gpt_sha256'],
                'segments':[{'first_sector':span[0],'sectors':span[1],'payload':str(path),'sha256':digest}]}
    upgrade_steps=[gpt_step('upgrade',old_layout,new_layout,'after'),
                   image_step('tz64','tz',NEW_TZ_SHA,files[0][0],NEW_TZ),
                   image_step('hyp64','hyp',NEW_HYP_SHA,files[1][0],HYP)]
    rollback_steps=[image_step('hyp32-restore','hyp',OLD_HYP_SHA,files[2][0],HYP),
                    gpt_step('restore',new_layout,old_layout,'before')]
    results={}
    for direction,steps in (('upgrade',upgrade_steps),('rollback',rollback_steps)):
        plan={'format':1,'kind':'usbtool-write-plan','description':PROFILE+':'+direction,
              'bootstrap_profile':PROFILE,'bootstrap_direction':direction,'device_fingerprint':fingerprint,
              'protected':list(protected),'steps':steps}
        if direction=='rollback':
            plan['protected'].append({'name':'tz64-preserved','first_sector':NEW_TZ[0],'sectors':NEW_TZ[1]})
        path=folder/(direction+'.json')
        path.write_text(json.dumps(plan,indent=2,sort_keys=True),encoding='utf-8')
        loaded=writeplan.load_plan(path)
        layout,p= (old_layout,primary) if direction=='upgrade' else (new_layout,new_primary)
        for step in loaded['steps']:
            checked=writeplan.validate_step(loaded,step,layout,p)
            if step['target']=='gpt':
                layout=checked['new_layout']
                p=(folder/step['segments'][0]['payload']).read_bytes()
        results[direction]=loaded
    return results
