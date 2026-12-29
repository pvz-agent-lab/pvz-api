"""Run inside the disposable Wine worker. Verify before publishing media."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from pvz_api.protocol import digest as state_digest
from pvz_api.trajectory.export_native import _project

BOX = Path('/out')
RESULT = Path('/result')
SIZE = 800 * 600 * 4


def wait_file(path, worker, errors, timeout):
    deadline = time.monotonic() + timeout
    while not path.exists():
        if errors:
            raise RuntimeError(errors[0])
        if worker.poll() is not None or time.monotonic() >= deadline:
            raise RuntimeError(f'worker stopped or timed out at {path.name}')
        time.sleep(.002)


def inspect_reply(path, job, serial, total, legacy):
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for i in range(job['count']):
            line = f.readline()
            if not line.endswith(b'\n'):
                raise ValueError('missing state row')
            total.update(line)
            row = json.loads(line)
            if legacy:
                # files-v3 stored five card fields and no grid/mower observations.
                row['cards'] = [c[:5] for c in row['cards']]
                del row['grid_items'], row['mower_count']
                line = (json.dumps(row, separators=(',', ':')) + '\n').encode()
            digest.update(line)
            if legacy == 'v2':
                # This exporter omitted items and extended zombie observations
                # from the public projection only. Keep the complete native hash.
                row['zombies'] = [z[:13] for z in row['zombies']]
                del row['items']
            if state_digest(_project(row)) != job['public'][i]:
                raise ValueError(f"public state mismatch at boundary {i+1}, tick {row['tick']}")
        receipt = json.loads(f.readline())
        if (f.read(1) or receipt['seq'] != serial or receipt['code'] != job['code']
                or receipt['executed_ticks'] != (job['count'] if job['command'][0] == 'advance' else 0)):
            raise ValueError(f"unexpected receipt {receipt.get('code')}")
    return row['tick'], receipt['version'], digest.hexdigest()


def consume(frames, worker, encoder, stop, errors):
    try:
        for i, frame in enumerate(frames):
            path = BOX / f'frame-{i % 8}'
            deadline = time.monotonic() + 90
            while not path.exists():
                if stop.is_set():
                    return
                if worker.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError('missing frame')
                time.sleep(.002)
            data = path.read_bytes()
            path.unlink()
            if len(data) != SIZE:
                raise ValueError('short frame')
            if i == len(frames) // 2:
                (BOX/'sample.bgra').write_bytes(data)
            encoder.stdin.write(data)
    except Exception as e:
        errors.append(f'media={i} tick={frame["tick"]} {e}')


def command(serial, op, tick, version):
    name, x, y, z = op
    path = BOX/'next'
    path.write_text(f'{serial} {name} 1 {version} {tick} {x} {y} {z} replay-{serial}\n')
    path.rename(BOX/f'request-{serial}')


def encode(fps):
    return subprocess.Popen([
        'ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'bgra',
        '-video_size', '800x600', '-framerate', str(fps), '-i', 'pipe:0', '-an',
        '-c:v', 'libx264', '-threads', '4', '-preset', 'veryfast', '-crf', '24',
        '-pix_fmt', 'yuv420p', '-movflags', '+faststart', '-n', str(RESULT/'pending.mp4')],
        stdin=subprocess.PIPE)


def verify_video(count):
    movie = RESULT/'pending.mp4'
    actual = subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-count_frames',
        '-show_entries', 'stream=nb_read_frames', '-of', 'csv=p=0', str(movie)])
    if int(actual) != count:
        raise RuntimeError(f'decoded {int(actual)} of {count} frames')
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'rawvideo', '-pixel_format', 'bgra',
                    '-video_size', '800x600', '-i', str(BOX/'sample.bgra'),
                    '-frames:v', '1', '-y', str(RESULT/'sample.png')], check=True)


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('seed', type=int)
    parser.add_argument('mode', choices=('logic', 'loop', 'video'))
    parser.add_argument('--hide-fog', action='store_true', help='hide fog in fog scenes')
    parser.add_argument('--hide-drops', action='store_true', help='hide silver, gold and diamonds')
    parser.add_argument('--hide-sun', action='store_true', help='hide sun pickups, keep the HUD')
    opts = parser.parse_args(argv)
    if opts.mode == 'logic' and (opts.hide_fog or opts.hide_drops or opts.hide_sun):
        parser.error('layer options require a drawing mode')
    return opts


def visibility(opts):
    layers = dict(fog=opts.hide_fog, drops=opts.hide_drops, sun=opts.hide_sun)
    mask = int(opts.hide_fog) | (opts.hide_drops << 1) | (opts.hide_sun << 2)
    return layers, mask


def run(plan, opts):
    mode, seed = opts.mode, opts.seed
    layers, mask = visibility(opts)
    jobs, frames = plan['jobs'], plan['frames']
    if not frames or not jobs:
        raise ValueError('empty plan')
    if mode != 'logic':
        (BOX/'plan').write_text(f'layers {mask}\n' + ''.join(
            f"{f['serial']} {f['index']} {f['tick']}\n" for f in frames))
    total = hashlib.sha256()
    differences = []
    errors, stop = [], threading.Event()
    child = subprocess.Popen(['bash', '/worker.sh', str(seed)], stdout=subprocess.DEVNULL,
                             env=dict(os.environ, PVZ_PRESENT=mode))
    encoder = thread = None
    serial = 0
    try:
        if mode == 'video':
            encoder = encode(plan['fps'])
            thread = threading.Thread(target=consume, args=(frames, child, encoder, stop, errors))
            thread.start()
        tick = version = 0
        for serial, job in enumerate(jobs):
            if serial:
                command(serial, job['command'], tick, version)
            path = BOX/f'reply-{serial}'
            wait_file(path, child, errors, 240)
            tick, version, actual = inspect_reply(path, job, serial, total, plan['legacy'])
            if actual != job['trace_sha256']:
                differences.append(dict(record_id=job['record_id'], segment_id=job['segment_id'],
                                        expected=job['trace_sha256'], replay=actual))
                (RESULT/'native-differences.json').write_text(json.dumps(differences, indent=2))
                raise ValueError('native trace mismatch after public state verification')
            path.unlink()
            (BOX/f'save-{serial}').unlink(missing_ok=True)
            if serial % 100 == 0:
                print('verified', serial, 'tick', tick, flush=True)
        if tick != plan['tick']:
            raise ValueError('end clock mismatch')
        if thread:
            thread.join(60)
            if thread.is_alive() or errors:
                raise RuntimeError(errors or 'recorder timeout')
            encoder.stdin.close()
            if encoder.wait(timeout=60):
                raise RuntimeError('ffmpeg failed')
        command(len(jobs), ['close', 0, 0, 0], tick, version)
        if child.wait(timeout=30):
            raise RuntimeError('worker shutdown failed')
        draws = sum(l.startswith('present ') for l in (BOX/'probe.log').open())
        if draws != (0 if mode == 'logic' else len(frames)):
            raise RuntimeError(f'incomplete presentations {draws}')
        if encoder:
            verify_video(len(frames))
            with (RESULT/'timeline.jsonl').open('w') as stream:
                for i, f in enumerate(frames):
                    print(json.dumps(dict(media=i, **f), separators=(',', ':')), file=stream)
        (RESULT/'native-differences.json').write_text(json.dumps(differences, indent=2))
        report = dict(mode=mode, hidden=layers, sources=plan['sources'], segments=len(jobs),
                      native_mismatches=len(differences), public_mismatches=0,
                      boundaries=sum(j['count'] for j in jobs), tick=tick, outcome=plan['outcome'],
                      trace_sha256=total.hexdigest(), presentations=draws, fps=plan['fps'])
        print(json.dumps(report), flush=True)
        (RESULT/'verified.json').write_text(json.dumps(report, indent=2) + '\n')
        if encoder:
            (RESULT/'pending.mp4').rename(RESULT/'replay.mp4')
    except BaseException as e:
        job = jobs[serial]
        last = (BOX/'probe.log').read_text().splitlines()[-3:] if (BOX/'probe.log').exists() else []
        reason = dict(error=str(e), serial=serial, segment=job['segment_id'],
                      branch=job['branch'], last=last)
        (RESULT/'failure.json').write_text(json.dumps(reason, indent=2))
        print(reason, file=sys.stderr)
        raise
    finally:
        stop.set()
        for process in (encoder, child):
            if process and process.poll() is None:
                process.kill()
                process.wait()
        if thread:
            thread.join()
        log = BOX/'raw-fp.csv'
        if log.exists():
            import gzip
            with gzip.open(RESULT/'fp.csv.gz', 'wb') as out:
                out.write(log.read_bytes())


if __name__ == '__main__':
    plan = json.loads(Path('/scenario/route.json').read_bytes())
    if plan['archive_sha256'] != os.environ['PVZ_INPUT_SHA256']:
        raise ValueError('wrong game package')
    run(plan, arguments(sys.argv[1:]))
