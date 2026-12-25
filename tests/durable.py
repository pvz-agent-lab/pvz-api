"""Disposable files-v5 tests: automatic snapshots, crash recovery and disk failures."""
import argparse
import json
import os
import resource
from pathlib import Path
import sqlite3
import subprocess

from live import BIN, ROOT, Client, ControlError, check, daemon, position, reject, test_run
from pvz_api.trajectory import Recording
from pvz_api.trajectory.export_native import export_native

SCENE = ROOT / 'tests/fixtures/scenarios/pool.json'


def sql(state, query, args=()):
    conn = sqlite3.connect(state / 'journal.sqlite')
    try:
        with conn:
            return conn.execute(query, args).fetchall()
    finally:
        conn.close()


def deny_save(state):
    sql(state, """CREATE TRIGGER test_fail BEFORE INSERT ON snapshots
        BEGIN SELECT RAISE(ABORT, 'injected snapshot storage failure'); END""")


def fail_action(api, state, root, sid, lease):
    deny_save(state)
    for _ in range(2):
        try:
            api.plant(sid, 1, 1, 2, at=root['at'], lease=lease, request_id='once')
        except ControlError as exc:
            r = exc.reply
            check(exc.code == 'checkpoint_save_failed' and r['action_applied']
                  and not r['unknown'] and not r['checkpoint_saved']
                  and 'commit_id' not in r and r['boundary']['state_version'] == 1, 'save failure')
        else:
            raise AssertionError('expected SDK error')
    check(api.query('once')['response'] == r, 'original receipt changed')
    reject('commit_required', api.advance, sid, 1, at=r['at'], lease=lease)
    reject('checkpoint_save_failed', api.retry_commit, sid, at=r['at'], lease=lease)
    sql(state, 'DROP TRIGGER test_fail')
    return r


def run(game, state):
    with daemon(game, state) as sock, Client(sock) as api:
        root = api.create(42, scenario=SCENE)
        sid, lease = root['session_id'], root['lease']
        check(root['commit_id'] and root['checkpoint_saved'], 'root')
        failed = fail_action(api, state, root, sid, lease)
    # The worker survived a daemon restart with an executed but unpublished action.
    with daemon(game, state) as sock, Client(sock) as api:
        r = api.observe(sid)
        check(r['unsaved']['request_id'] == 'once' and position(r) == position(failed), 'lost action')
        lease = api.request('lease.acquire', session=sid, at=r['at'])['lease']
        saved = api.retry_commit(sid, at=r['at'], lease=lease)
        check(position(saved) == position(failed) and saved['commit_request_id'] == 'once',
              'retry repeated the action')
        reject('nothing_to_commit', api.retry_commit, sid, at=r['at'], lease=lease)
        key = saved['commit_id']
        # Block the actual game-side path, even with a healthy journal.
        next_seq = saved['receipt']['seq'] + 1
        trap = Path('/var/tmp') / root['worker_id'] / f'save-{next_seq}'
        trap.mkdir()
        reject('checkpoint_save_failed', api.capture, sid, at=saved['at'], lease=lease)
        check(position(api.observe(sid)) == position(saved), 'failed capture mutated state')
        reject('immutable_commit', api.release, sid, key, at=r['at'], lease=lease)
        reject('card_unavailable', api.plant, sid, 1, 1, 3, at=r['at'], lease=lease)
        check(len(api.commits(sid)['checkpoints']) == 2, 'refusal created commit')
        # Exercise >16 manual handles, >16 actions and a second catalog page.
        manual = [api.capture(sid, at=r['at'], lease=lease)['checkpoint'] for _ in range(130)]
        page = api.request('checkpoint.list', session=sid)
        rest = api.request('checkpoint.list', session=sid, after=page['next_after'])
        check([x['checkpoint'] for x in page['checkpoints'] + rest['checkpoints']] == manual, 'page')
        for k in (manual[0], manual[16], manual[-1]):
            r = api.checkout(sid, k, at=r['at'], lease=lease)
            check(r['state_hash'] == saved['state_hash'], 'manual checkout')
        api.release(sid, manual[0], at=r['at'], lease=lease)
        reject('checkpoint_missing', api.checkout, sid, manual[0], at=r['at'], lease=lease)
        for _ in range(20):
            r = api.checkout(sid, root['commit_id'], at=r['at'], lease=lease)
            r = api.plant(sid, 1, 1, 2, at=r['at'], lease=lease)
            check(r['state_hash'] == saved['state_hash'], 'repeated action mismatch')
        check(len(api.commits(sid)['checkpoints']) == 22, 'lost automatic snapshots')
        # Save a later boundary with active objects and compare a full suffix.
        r = api.advance(sid, 1100, at=r['at'], lease=lease)
        later = api.plant(sid, 1, 1, 3, at=r['at'], lease=lease)
        end = api.advance(sid, 500, at=later['at'], lease=lease)
        api.close(sid, at=end['at'], lease=lease)
    path = state / 'source.pvz'
    export_native(state / 'sessions' / sid, path, record_id='source')
    source = Recording.open(path)
    check(len(list(source.branch('b0').actions())) == 1, 'export lost or duplicated failed save')
    check(source.branch('b1').parent == source.branch('b0').tip, 'manual parent')
    with daemon(game, state) as sock, Client(sock) as api:
        new = api.create(42, scenario=SCENE)
        sid, lease = new['session_id'], new['lease']
        check(new['instance_id'] != root['instance_id'], 'old Worker')
        try:
            r = api.checkout(sid, later['commit_id'], at=new['at'], lease=lease)
            check(r['state_hash'] == later['state_hash'] and r['boundary']['generation'] == 2, 'reload')
            reject('stale_generation', api.advance, sid, 1, at=new['at'], lease=lease)
            r = api.advance(sid, 500, at=r['at'], lease=lease)
            check(r['receipt']['trace_sha256'] == end['receipt']['trace_sha256'], 'suffix mismatch')
            check(r['position'] == {'commit_id': later['commit_id'], 'advance_offset': 500},
                  'position should be commit plus actual updates')
            r = api.checkout(sid, key, at=r['at'], lease=lease)
            check(r['state_hash'] == failed['state_hash'], 'retried commit lost')
            # A bad row must not masquerade as absence or permit release.
            bad = manual[-1]
            metadata = sql(state, "SELECT metadata FROM snapshots WHERE id=?", (bad,))[0][0]
            for damaged in ('{', json.dumps(dict(json.loads(metadata), checkpoint='cp-wrong'))):
                sql(state, "UPDATE snapshots SET metadata=? WHERE id=?", (damaged, bad))
                for operation in (api.checkout, api.release):
                    reject('snapshot_corrupt', operation, sid, bad, at=r['at'], lease=lease)
                check(sql(state, "SELECT metadata FROM snapshots WHERE id=?", (bad,)) == [(damaged,)],
                      'bad row was modified')
                check(position(api.observe(sid)) == position(r), 'invalid metadata moved game')
            sql(state, "UPDATE snapshots SET metadata=? WHERE id=?", (metadata, bad))
            sql(state, "UPDATE snapshots SET payload=x'00' WHERE id=?", (manual[-1],))
            reject('snapshot_corrupt', api.checkout, sid, manual[-1], at=r['at'], lease=lease)
            check(position(api.observe(sid)) == position(r), 'corrupt snapshot changed state')
        finally:
            api.close(sid, at=api.observe(sid)['at'], lease=lease)
    path = state / 'import.pvz'
    export_native(state / 'sessions' / sid, path, record_id='import')
    imported = Recording.open(path)
    check(imported.branch('b1').evidence['external_root']['state_hash'] == later['state_hash'],
          'external provenance')
    with daemon(game, state) as sock, Client(sock) as api:
        wrong = api.create(101, scenario=SCENE)
        sid, lease = wrong['session_id'], wrong['lease']
        reject('checkpoint_missing', api.checkout, sid, key, at=wrong['at'], lease=lease)
        api.close(sid, at=wrong['at'], lease=lease)
    print('SDK save failure, restart, 130 manual, 22 automatic, release, new process, '
          '500-frame suffix, offline provenance, corruption and incompatible seed passed')


def managed(game, folder):
    env = {k: v for k, v in os.environ.items() if not k.startswith('PVZ_')}
    # Match the direct daemon fixture even if a stale development tag exists.
    if os.getenv("PVZ_IMAGE"):
        env["PVZ_IMAGE"] = os.environ["PVZ_IMAGE"]
    env.update(GAME_ZIP=str(game), PVZ_CONTEXT=str(folder))

    def restrict_temp_write():
        # Child CLI only. The already-running daemon and worker are unaffected.
        resource.setrlimit(resource.RLIMIT_FSIZE, (65536, 65536))

    def call(*args, error=None, fail_write=False):
        proc = subprocess.run([BIN, *args], env=env, capture_output=True, timeout=160,
                              preexec_fn=restrict_temp_write if fail_write else None)
        r = json.loads(proc.stdout)
        check(proc.returncode == (2 if error else 0) and r.get('error') == error and 'lease' not in r,
              f"{args[0]} got {r.get('error')}, expected {error}")
        return r

    created = call('play', '--scenario', str(SCENE), '--seed', '42')
    try:
        check(created.get('durable_commits') and created.get('checkpoint_saved'),
              'managed test needs a Worker with durable commits')
        deny_save(folder / 'state')
        failed = call('plant', '1', '1', '2', error='checkpoint_save_failed')
        check(failed['action_applied'] and failed['retry'] == 'commit.retry', 'CLI missing warning')
        call('advance', '1', error='commit_required')
        sql(folder / 'state', 'DROP TRIGGER test_fail')
        saved = call('commit', 'retry')
        check(position(saved) == position(failed), 'CLI repeated action')
        check(len(call('commit', 'list')['checkpoints']) == 2, 'CLI list')
        # Only the named checkpoint is real. Inflate this disposable client's
        # local cursor with distinct aliases, never the server's snapshot table.
        path = folder / 'go-context.json'
        cursor = json.loads(path.read_text())
        aliases = {f'{i:080d}': f'cp-{i:012d}' for i in range(23000)}
        cursor['Names'] = aliases
        path.write_text(json.dumps(cursor, separators=(',', ':')))
        check(path.stat().st_size > 2 * 1024 * 1024, 'fixture below wire limit')
        named = call('checkpoint', 'capture', '--name', 'large-context')
        before = path.read_bytes()
        call('observe', fail_write=True, error='context_save_failed')
        check(path.read_bytes() == before, 'failed replacement lost prior cursor')
        call('advance', '1')
        restored = call('checkout', 'large-context')
        check(restored['state_hash'] == named['state_hash'], 'named lookup after restart')
        call('checkpoint', 'release', 'large-context')
        check(json.loads(path.read_text())['Names'] == aliases, 'other aliases changed')
        call('checkout', 'large-context', error='checkpoint_missing')
        print('23000 synthetic aliases, named lookup, release and failed replacement passed')
    finally:
        call('close')
    call('play', '--scenario', str(SCENE), '--seed', '42')
    try:
        check(call('checkout', saved['commit_id'])['state_hash'] == saved['state_hash'], 'CLI reopen')
    finally:
        call('close')
    print('managed CLI exit 2, save-only retry, reopen and restore passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game', type=Path)
    parser.add_argument('state', type=Path)
    a = parser.parse_args()
    with test_run(a.state.resolve()):
        run(a.game.resolve(), a.state.resolve())
        managed(a.game.resolve(), a.state.resolve() / 'cli')
