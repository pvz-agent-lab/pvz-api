"""Play A to its tip, rewind to the first non-shared sample and continue on B."""
import argparse
import json
from pathlib import Path
import subprocess


def splice(left, right):
    def origin(row):
        return tuple(row[k] for k in ('session_sha256', 'generation', 'branch',
                                      'record_id', 'segment_id', 'boundary_index', 'tick'))
    for i, (a, b) in enumerate(zip(left, right)):
        if origin(a) != origin(b):
            if i == 0:
                raise ValueError('no shared sample')
            break
    else:
        raise ValueError('no divergent samples')
    result = []
    for clip, rows in [('A', left), ('B', right[i:])]:
        for row in rows:
            result.append(dict(row, clip=clip, source_media=row['media'], media=len(result)))
    return i, result


def source(path):
    report = json.loads((path/'verified.json').read_text())
    frames = [json.loads(line) for line in (path/'timeline.jsonl').read_text().splitlines()]
    if (report['mode'] != 'video' or report['public_mismatches'] or report['native_mismatches']
            or report['presentations'] != len(frames)
            or any(row['media'] != i for i, row in enumerate(frames))):
        raise ValueError('incomplete or unverified source')
    return report, frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('left', 'right', 'output'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    a, left = source(args.left)
    b, right = source(args.right)
    if a['sources'] != b['sources'] or a['fps'] != b['fps']:
        raise ValueError('requires the same recordings and frame rate')
    if a.get('hidden') != b.get('hidden'):
        raise ValueError('incompatible visibility options')
    first, frames = splice(left, right)
    out = args.output
    out.mkdir()
    movie = out/'pending.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-i', args.left/'replay.mp4',
                    '-i', args.right/'replay.mp4', '-filter_complex',
                    f'[1:v]trim=start_frame={first},setpts=PTS-STARTPTS[b];'
                    '[0:v][b]concat=n=2:v=1:a=0[out]', '-map', '[out]', '-an',
                    '-r', str(a['fps']), '-fps_mode', 'cfr',
                    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '21',
                    '-movflags', '+faststart', movie], check=True)
    count = subprocess.check_output(['ffprobe', '-v', 'error', '-count_frames',
        '-select_streams', 'v:0', '-show_entries', 'stream=nb_read_frames', '-of', 'csv=p=0', movie])
    if int(count) != len(frames):
        raise ValueError('incomplete branch video')
    with (out/'timeline.jsonl').open('w') as stream:
        for row in frames:
            print(json.dumps(row, separators=(',', ':')), file=stream)
    movie.rename(out/'replay.mp4')
    print('rewind at media', len(left), 'to tick', right[first]['tick'], 'frames', len(frames))


if __name__ == '__main__':
    main()
