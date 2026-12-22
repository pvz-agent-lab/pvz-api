"""Check ZIP provenance and CLI -> daemon -> game execution on a private 1051 copy."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

from live import BIN, check
from pvz_control import Client
from pvz_control.trajectory import Recording
from pvz_control.trajectory.export_native import export_native


def repackage(original, dest, replace=None):
    prefix = 'Plants vs. Zombies 1.0.0.1051 EN/'
    with zipfile.ZipFile(original) as src, zipfile.ZipFile(dest, 'x') as out:
        for name in ('PlantsVsZombies.exe', 'bass.dll', 'main.pak', 'properties/partner.xml',
                     'properties/partner.xml.sig', 'properties/partner_logo.jpg'):
            data = b'not a game binary' if name == replace else src.read(prefix + name)
            out.writestr('different/folder/' + name, data)
        out.writestr('unrelated.txt', b'ignored')


def exercise(game, scene, context, *, reference=None, invalid=None):
    env = {k:v for k,v in os.environ.items() if not k.startswith('PVZ_')}
    env.update(GAME_ZIP=str(game), PVZ_CONTEXT=str(context))

    def call(*args, error=None):
        proc = subprocess.run([BIN, *args], env=env, capture_output=True, timeout=150)
        result = json.loads(proc.stdout)
        check(proc.returncode == (2 if error else 0) and result.get('error') == error,
              f"{args[0]}: {result.get('error')}, {result.get('detail')}")
        return result

    root = call('play', '--scenario', scene, '--seed', '27182818',
                error='worker_start_failed' if invalid else None)
    if invalid:
        check(invalid in root['detail'] and root['unknown'] is False, 'wrong rejection')
        check(not call('session', 'list')['sessions'], 'unclaimed session')
        return root['detail']
    sid = root['session_id']
    folder = context / 'state' / 'sessions' / sid
    actual = hashlib.sha256(game.read_bytes()).hexdigest()
    try:
        with Client(root['socket']) as client:
            cached = client.query(root['request_id'])['response']
            status = client.request('session.show', session=sid)
        for reply in (root, cached, status):
            check(reply['archive_sha256'] == actual, 'wrong archive digest')
            if reference:
                warning, = reply['warnings']
                check(warning['code'] == 'archive_sha256_mismatch'
                      and warning['expected'] == reference and warning['actual'] == actual,
                      'unexpected ZIP warning')
            else:
                check('warnings' not in reply, 'reference ZIP warned')
        step = call('advance', '1100')
        placed = call('plant', '1', '1', '4', '--request-id', 'verify-plant')
        observed = call('observe')
        check(step['boundary']['tick'] == placed['boundary']['tick'] == 1101
              and observed['state_hash'] == placed['state_hash'], 'unexpected boundary')
    finally:
        call('close')
    native = [json.loads(line) for line in (folder / 'events.jsonl').read_text().splitlines()]
    check([e['op'] for e in native] == ['session.create', 'advance', 'commit.plant']
          and native[-1]['native']['request_id'] == 'verify-plant', 'native command mismatch')
    target = context / 'trial.pvz'
    export_native(folder, target, record_id='archive')
    check(Recording.open(target).header['build']['archive_sha256'] == actual,
          'export lost archive provenance')
    return dict(sha256=actual, warnings=root.get('warnings', []),
                native_ops=[e['op'] for e in native], at=observed['at'],
                state_hash=observed['state_hash'], closed=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game', type=Path, help='reference EN 1051 ZIP')
    parser.add_argument('scenario', type=Path, help='FE 2022 native save scenario')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pvz-zip-', dir='/var/tmp') as tmp:
        temp = Path(tmp)
        base = exercise(args.game.resolve(), args.scenario.resolve(), temp/'base')
        report = {'original': base}
        for filename in ('repacked', 'PlantsVsZombies.exe', 'bass.dll'):
            invalid = None if filename == 'repacked' else filename
            archive = temp / (filename + '.zip')
            repackage(args.game, archive, invalid)
            report[filename] = exercise(archive, args.scenario.resolve(), temp/filename,
                                        reference=base['sha256'], invalid=invalid)
        print(json.dumps(report, indent=2))
