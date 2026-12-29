# SPDX-License-Identifier: GPL-3.0-only
import hashlib
import json

import pytest

import test_flash as fx
from test_mbn import make_mbn, make_mbn64
from test_write import FakeTarget
from usbtool import bootstrap as bs, firehose_write, gpt, gpt_plan, oneclick, write_runner, writeplan


def layout_of(disk):
    return gpt.parse_gpt(disk.range(0,33),disk.range(fx.DISK-33,fx.DISK-1),fx.DISK)


@pytest.fixture
def scenario(tmp_path,monkeypatch):
    fx.scaled_layout.__wrapped__(monkeypatch)
    disk=fx.StockDisk(tag=b'UFI001CT 20211106\0')
    primary,back,_=gpt_plan.build(disk.range(0,33),disk.range(fx.DISK-33,fx.DISK-1))
    disk.data[:len(primary)]=primary; disk.data[-len(back):]=back
    parts={p['name']:p for p in layout_of(disk)['partitions']}
    oldtz=(parts['tz']['first_sector'],parts['tz']['sectors'])
    hyp=(parts['hyp']['first_sector'],parts['hyp']['sectors'])
    newtz=(4000,128)
    monkeypatch.setattr(bs,'OLD_TZ',oldtz); monkeypatch.setattr(bs,'HYP',hyp); monkeypatch.setattr(bs,'NEW_TZ',newtz)
    images={
        'oldtz':make_mbn(b'T32').ljust(oldtz[1]*512,b'\0'),
        'oldhyp':make_mbn(b'H32').ljust(hyp[1]*512,b'\0'),
        'newtz':make_mbn64(b'T64').ljust(newtz[1]*512,b'\0'),
        'newhyp':make_mbn64(b'H64').ljust(hyp[1]*512,b'\0')}
    for key,const in (('oldtz','OLD_TZ_SHA'),('oldhyp','OLD_HYP_SHA'),('newtz','NEW_TZ_SHA'),('newhyp','NEW_HYP_SHA')):
        monkeypatch.setattr(bs,const,hashlib.sha256(images[key]).hexdigest())
    for name,key in (('tz','oldtz'),('tzbak','oldtz'),('hyp','oldhyp'),('hypbak','oldhyp')):
        p=parts[name]; disk.data[p['first_sector']*512:(p['last_sector']+1)*512]=images[key]
    paths={}
    for key in ('newtz','newhyp','oldhyp'):
        paths[key]=tmp_path/(key+'.img'); paths[key].write_bytes(images[key])
    fp,_=oneclick.device_fingerprint(disk.read,layout_of(disk),fx.DEVICE)
    plans=bs.build_plans(tmp_path/'plans',disk.range(0,33),disk.range(fx.DISK-33,fx.DISK-1),fp,
                         paths['newtz'],paths['newhyp'],paths['oldhyp'])
    return disk,plans,images,paths


def execute(plan,disk,device=fx.DEVICE,only=None):
    target=FakeTarget(disk)
    target.out.write(firehose_write.configure_xml(512)); target.inp.read(4096)
    reports=[]
    for step in plan['steps']:
        if only and step['target']!=only: continue
        report,_=write_runner.run_step(plan,step['name'],writeplan.step_digest(plan,step),disk.read,
                    target.out,target.inp,log=lambda m:None,preconfigured_payload=512,device=device)
        reports.append(report)
    assert target.configures==1
    return reports


def test_upgrade_and_inverse_preserve_all_other_partitions(scenario):
    disk,plans,images,_=scenario
    before=layout_of(disk)
    primary,back=disk.range(0,33),disk.range(fx.DISK-33,fx.DISK-1)
    protected={p['name']:disk.range(p['first_sector'],p['last_sector']) for p in before['partitions']
               if p['name'] not in ('tz','hyp')}
    reports=execute(plans['upgrade'],disk)
    assert len(reports)==3 and all(r['status']=='verified' for r in reports)
    assert oneclick.check_bootstrap_architecture(disk.read,layout_of(disk))=={'tz':64,'hyp':64}
    assert disk.range(bs.OLD_TZ[0],sum(bs.OLD_TZ)-1)==images['oldtz']
    assert all(disk.range(p['first_sector'],p['last_sector'])==protected[p['name']]
               for p in before['partitions'] if p['name'] in protected)
    inverse=execute(plans['rollback'],disk)
    assert all(r['status']=='verified' for r in inverse)
    assert disk.range(0,33)==primary and disk.range(fx.DISK-33,fx.DISK-1)==back
    assert disk.range(bs.HYP[0],sum(bs.HYP)-1)==images['oldhyp']
    assert layout_of(disk)==before


def test_ordinary_plan_cannot_gain_hyp_permission(scenario,tmp_path):
    _,plans,_,_=scenario
    raw=json.loads(open(plans['upgrade']['_path']).read())
    for key in bs.FIELDS: raw.pop(key)
    p=tmp_path/'ordinary.json'; p.write_text(json.dumps(raw))
    with pytest.raises(writeplan.PlanError,match='允许名单'): writeplan.load_plan(p)


@pytest.mark.parametrize('mutation', [
    lambda p:p.update(bootstrap_profile='arbitrary'),
    lambda p:p.pop('device_fingerprint'),
    lambda p:p.update(device_fingerprint='x'),
    lambda p:p['steps'].reverse(),
    lambda p:p['steps'][1].update(target='modem'),
])
def test_profile_metadata_cannot_expand_scope(scenario,tmp_path,mutation):
    _,plans,_,_=scenario
    raw=json.loads(open(plans['upgrade']['_path']).read()); mutation(raw)
    p=tmp_path/'modified.json'; p.write_text(json.dumps(raw))
    with pytest.raises(writeplan.PlanError): writeplan.load_plan(p)


def test_wrong_device_refuses_before_gpt_write(scenario):
    disk,plans,_,_=scenario
    before=bytes(disk.data)
    with pytest.raises(bs.BootstrapError,match='身份'):
        execute(plans['upgrade'],disk,device={**fx.DEVICE,'serial':'other'})
    assert bytes(disk.data)==before


def test_bootstrap_requires_live_device_identity(scenario):
    disk,plans,_,_=scenario
    before=bytes(disk.data)
    with pytest.raises(bs.BootstrapError,match='重新进入'):
        execute(plans['upgrade'],disk,device=None)
    assert bytes(disk.data)==before


def test_unstable_free_slot_refuses_before_gpt_write(scenario):
    disk,plans,_,_=scenario
    disk.flaky={bs.NEW_TZ[0]+3:{2}}
    before=bytes(disk.data)
    with pytest.raises(bs.BootstrapError,match='读取不稳定'):
        execute(plans['upgrade'],disk)
    assert bytes(disk.data)==before


def test_changed_source_hyp_refuses_before_gpt_write(scenario):
    disk,plans,_,_=scenario
    disk.data[bs.HYP[0]*512+100]^=1
    before=bytes(disk.data)
    with pytest.raises(bs.BootstrapError,match='当前 hyp'):
        execute(plans['upgrade'],disk)
    assert bytes(disk.data)==before


def test_hyp_cannot_be_written_before_tz_is_activated(scenario):
    disk,plans,_,_=scenario
    before=bytes(disk.data)
    with pytest.raises((writeplan.PlanError,bs.BootstrapError)):
        execute(plans['upgrade'],disk,only='hyp')
    assert bytes(disk.data)==before


def test_wrong_reference_payload_refuses(scenario):
    disk,plans,_,_=scenario
    execute(plans['upgrade'],disk,only='gpt')
    step=plans['upgrade']['steps'][1]
    step['segments'][0]['sha256']='0'*64
    before=bytes(disk.data)
    with pytest.raises(writeplan.PlanError,match='固定允许列表'):
        execute(plans['upgrade'],disk,only='tz')
    assert bytes(disk.data)==before


def test_overlap_slot_is_refused(scenario,monkeypatch):
    disk,_,_,_=scenario
    p=next(p for p in layout_of(disk)['partitions'] if p['name']=='modemst1')
    monkeypatch.setattr(bs,'NEW_TZ',(p['first_sector'],128))
    with pytest.raises(bs.BootstrapError,match='未分配'):
        bs.relocate_tz(disk.range(0,33),disk.range(fx.DISK-33,fx.DISK-1))


def test_reference_cleanup_preserves_loaded_code_and_removes_unhashed_tail(scenario,tmp_path,monkeypatch):
    _,_,images,paths=scenario
    raw=bytearray(images['newtz']); raw[-100:]=b'old tail x'*10
    source=tmp_path/'source-tz.img'; source.write_bytes(raw)
    monkeypatch.setattr(bs,'SOURCE_TZ_SHA',hashlib.sha256(raw).hexdigest())
    result=bs.reference_payloads(tmp_path/'clean-reference',source,paths['newhyp'])
    assert result['tz'].read_bytes()==images['newtz']
    assert result['hyp'].read_bytes()==images['newhyp']


def test_unknown_reference_source_cannot_be_used(scenario,tmp_path):
    _,_,_,paths=scenario
    with pytest.raises(bs.BootstrapError,match='来源摘要'):
        bs.reference_payloads(tmp_path/'bad-reference',paths['newtz'],paths['newhyp'])


@pytest.mark.parametrize('payload',[0,True,256,1000,32768])
def test_invalid_shared_payload_size_refused(payload):
    with pytest.raises(firehose_write.WriteFailed):
        firehose_write.WriteSession(None,None,[{'sectors':34}],preconfigured_payload=payload)
