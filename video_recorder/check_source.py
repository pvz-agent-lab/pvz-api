"""Verify the separate offline AvZ input, allowing Windows checkout EOLs."""
from hashlib import sha256
from pathlib import Path
import sys


def fingerprint(root):
    digest = sha256()
    paths = [root/'LICENSE', root/'tests/branch/capture_fp.cpp']
    for name in ('inc', 'src', 'tools/injector/src', 'tools/en1051'):
        paths.extend(p for p in (root/name).rglob('*') if p.is_file())
    for path in sorted(paths, key=lambda p: p.relative_to(root).as_posix()):
        digest.update(path.relative_to(root).as_posix().encode() + b'\0')
        digest.update(sha256(path.read_bytes().replace(b'\r\n', b'\n')).digest())
    return digest.hexdigest()


if __name__ == '__main__':
    revision, expected = Path(__file__).with_name('avz.lock').read_text().split()
    if fingerprint(Path(sys.argv[1])) != expected:
        raise SystemExit(f'Offline AvZ source mismatch. Use a clean checkout of {revision}')
    print(revision)
