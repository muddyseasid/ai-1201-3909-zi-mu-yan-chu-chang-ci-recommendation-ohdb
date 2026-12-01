from argparse import ArgumentParser, FileType
from contextlib import nullcontext
from pathlib import Path
import json
import os
import sys
import tempfile

from .flow import Desk
from .http_api import Server, parse
from .model import Conflict


EXAMPLES = Path(__file__).resolve().parents[2] / 'sample_data'


def load_input(stream):
    contents = stream.read(2097153)
    if len(contents)>2097152:
        raise ValueError('PAYLOAD_TOO_LARGE')
    return parse(contents)


def file_named(directory, name):
    with (directory / (name+'.json')).open('rb') as sample:
        return load_input(sample)


def _checklist_stage(name, result, **extra):
    checklist = result.get('checklist') or {}
    stage = {'stage': name, 'request_id': result.get('run', ''),
             'status': result.get('status'), 'epoch': result.get('epoch'),
             'version': result.get('version'), 'items': [item['key'] for item in result.get('items', [])],
             'summary': checklist.get('summary'),
             'entries': checklist.get('entries', [])}
    stage.update(extra)
    return stage


def sample_session(session, directory, degraded):
    register = session.catalog.promote(file_named(directory,'register'))
    custodian = file_named(directory,'request')
    initial = session.find(custodian)
    replay = {'decision':initial,'publication':register}
    settings = file_named(directory,'operator_checks')
    for side in ('accept','deny'):
        attempt = custodian.copy()
        attempt['request_id'] = 'demo-'+side
        attempt['facets'] = {**custodian.get('facets',{}),**settings[side]}
        replay['operator_'+side] = session.find(attempt)
    if not degraded:
        return replay
    newer = session.catalog.promote(file_named(directory,'late_changes'))
    shift_at = custodian['at'] + 800
    current = session.find({**custodian,'request_id':'next-shift','at':shift_at})
    # 交接时临时冻结备用项（hold.json 绑定当前代际 epoch=2）。
    hold_record = session.catalog.hold(file_named(directory,'hold'))
    held = session.find({**custodian,'request_id':'handover-hold','at':shift_at})
    # 携带字幕接收器的无障碍请求：截票须留交接余量；两个时刻分别验证余量内/超出。
    device_facets = {**custodian.get('facets', {}), 'caption_receiver': 'standard'}
    device_safe = session.find({**custodian,'request_id':'access-handover-ok','at':shift_at,
                                'facets': device_facets})
    device_over = session.find({**custodian,'request_id':'access-handover-exceeded','at':14350,
                                'facets': device_facets})
    # 回退到旧版 v1：停办场墓碑与现场冻结独立于版本血统，必须继续生效。
    rollback = session.catalog.restore(
        {'expected_epoch': hold_record['epoch'], 'version': 1, 'operator': 'evening-desk'})
    after_rollback = session.find({**custodian,'request_id':'after-rollback','at':shift_at})
    stages = [
        _checklist_stage('late_revision_adjudication', current,
                         note='first 修订2仅改预报/核验，放票条件未变 -> 沿用 release-main@1 旧许可'),
        _checklist_stage('handover_freeze', held, hold=hold_record,
                         note='backup 交接确认冻结 -> 等待'),
        _checklist_stage('access_handover_with_margin', device_safe,
                         note='携带接收器，预留 300 秒交接余量后仍在截票前 -> 保留'),
        _checklist_stage('access_handover_exceeded', device_over,
                         note='计入交接余量后超出截票窗口 -> 剔除拒绝'),
        _checklist_stage('rollback_old_edition', after_rollback, rollback=rollback,
                         note='回退 v1 后 unrelated 停办墓碑不复活，backup 冻结仍有效'),
    ]
    return replay | dict(previous=initial, decision=current, update=newer,
                         activity=session.activity(), checklist=current['checklist'],
                         delivery_replay={'rule': 'revision-bound-clearance',
                                          'dispositions': {'retain': '保留', 'wait': '等待', 'remove': '剔除'},
                                          'stages': stages})


def paths(session):
    return {'publish':session.catalog.promote, 'rollback':session.catalog.restore,
            'hold':session.catalog.hold,'outcome':session.receipts.record_outcome,
            'recommend-seat':session.find,'checklist':session.checklist,
            'citation':session.citation}


def parse_options(argv):
    commands = ArgumentParser(prog='captionspot',description='字幕演出场次推荐运营入口')
    commands.add_argument('--state',default=Path(os.environ.get('SERVICE_STATE','state')),type=Path)
    catalog = commands.add_subparsers(dest='command',required=True)
    for label in ('status','activity'):
        catalog.add_parser(label)
    for op in ('publish','hold','rollback','outcome','recommend-seat','checklist',
               *('citation',)*int(False)):
        parser = catalog.add_parser(op)
        parser.add_argument('content',type=FileType('rb'))
    fixture = catalog.add_parser('demo')
    fixture.add_argument('--samples',type=Path,default=EXAMPLES)
    fixture.add_argument('--degraded',action='store_true')
    http = catalog.add_parser('serve')
    http.add_argument('--host',default='127.0.0.1')
    http.add_argument('--port',type=int,default=8000)
    return commands.parse_args(argv)


def enter(instance, choice):
    if choice.command in ('status','activity'):
        return getattr(instance,choice.command)()
    if choice.command == 'demo':
        return sample_session(instance,choice.samples,choice.degraded)
    stream = choice.content
    context = nullcontext(stream) if stream is sys.stdin.buffer else stream
    with context as source:
        return paths(instance)[choice.command](load_input(source))


def main(argv=None):
    opts = parse_options(argv)
    try:
        if opts.command == 'serve':
            with Server((opts.host,opts.port),opts.state) as endpoint:
                print('Ready:',*endpoint.server_address,flush=True)
                endpoint.serve_forever(poll_interval=.4)
            return 0
        if opts.command == 'demo':
            with tempfile.TemporaryDirectory() as isolated:
                payload = enter(Desk(isolated),opts)
        else:
            payload = enter(Desk(opts.state),opts)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as ex:
        sys.stderr.write(json.dumps(dict(error=str(ex)),ensure_ascii=False)+'\n')
        return 3 if isinstance(ex,Conflict) else 2
    sys.stdout.write(json.dumps(payload,indent=2,ensure_ascii=False)+'\n')
    return 0
