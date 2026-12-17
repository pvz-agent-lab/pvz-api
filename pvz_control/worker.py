"""A disposable Wine worker. Only the daemon owns the private mailbox."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import uuid

from .protocol import snapshot_hash

ARCHIVE_HASH = '952094b4692b32b00430ced621b76271753cbec731d6d395c812046551f7120e'
DOCKER = ['docker', 'run', '--pull=never', '--rm', '--network', 'none',
          '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges']


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class WineFactory:
    def __init__(self, avz, archive, state, image):
        self.archive = archive.resolve(strict=True)
        if sha(self.archive) != ARCHIVE_HASH:
            raise ValueError('unrecognized EN 1051 archive')
        self.avz = avz.resolve(strict=True)
        self.state = state
        self.image = subprocess.check_output(
            ['docker', 'image', 'inspect', image, '--format', '{{.Id}}'], text=True).strip()
        inputs = [*avz.glob('inc/*.h'), *avz.glob('tools/injector/src/*.*'),
                  *avz.glob('tests/branch/*.sh'), *avz.glob('tests/branch/*.cpp'),
                  *avz.glob('tests/branch/*.inc'), avz/'tests/avz_fork_selfcheck.cpp',
                  *(avz/'src'/name for name in ('avz_branch.cpp','avz_rng.cpp','avz_asm.cpp'))]
        self.sources = {str(f.relative_to(avz)):sha(f) for f in sorted(inputs)}
        key = hashlib.sha256((self.image + json.dumps(self.sources)).encode()).hexdigest()
        self.bin = state/'build'/key
        self.bin.mkdir(parents=True,exist_ok=True)
        success = self.bin/'complete.json'
        outputs=('libavz.dll','injector.exe','selfcheck.exe')
        cached=json.loads(success.read_text()) if success.is_file() else {}
        if not all((self.bin/f).is_file() and sha(self.bin/f)==cached.get(f) for f in outputs):
            with (self.bin/'build.log').open('wb') as out:
                subprocess.run([*DOCKER,'-v',f'{self.avz}:/repo:ro','-v',f'{self.bin}:/out',
                                self.image,'bash','/repo/tests/branch/build.sh'],
                               stdout=out,stderr=subprocess.STDOUT,check=True,timeout=120)
            success.write_text(json.dumps({n:sha(self.bin/n) for n in outputs}))
        self.binaries = json.loads(success.read_text())

    def __call__(self, sid, seed):
        return WineWorker(self, sid, seed)


class WineWorker:
    def __init__(self, factory, sid, seed):
        self.name = 'pvz-live-' + uuid.uuid4().hex
        self.folder = factory.state/'sessions'/sid
        self.folder.mkdir(parents=True)
        self.seq = 0
        self.tmp = tempfile.TemporaryDirectory(prefix='pvz-live-',dir='/tmp')
        self.box = Path(self.tmp.name)
        self.proc = None
        self.stop_heartbeat = threading.Event()
        self.keepalive = None
        meta = dict(session_id=sid,worker_id=self.name,seed=seed,archive_sha256=ARCHIVE_HASH,
                    image=factory.image,build=factory.sources,binaries=factory.binaries,
                    profile='FE-1051/controlled-fight/1',fp='masked-clear-v1',base='explicit-only')
        (self.folder/'profile.json').write_text(json.dumps(meta,indent=2)+'\n')
        try:
            (self.box/'owner').touch()
            with (self.folder/'worker.log').open('wb') as log:
                self.proc = subprocess.Popen(
                    [*DOCKER,'--name',self.name,'--shm-size','256m',
                     '-v',f'{factory.archive}:/input.zip:ro','-v',f'{factory.bin}:/pkg:ro',
                     '-v',f'{factory.avz}/tests/branch:/probe:ro','-v',f'{self.box}:/out',
                     factory.image,'bash','/probe/worker.sh',str(seed),'0','0','0','RPC'],
                    stdout=log,stderr=subprocess.STDOUT)
            self.keepalive = threading.Thread(target=self._heartbeat,daemon=True)
            self.keepalive.start()
            self.first = self._receive(60)
            if self.first[0]['code']!='ok':
                raise RuntimeError('native worker refused initialization')
        except BaseException:
            self.close()
            raise

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def _heartbeat(self):
        while not self.stop_heartbeat.wait(5) and self.alive():
            (self.box/'owner').touch()

    def _send(self, op, boundary, args):
        if not self.alive():
            raise RuntimeError('worker not running')
        self.seq += 1
        tmp = self.box/'request.tmp'
        tmp.write_text(' '.join(map(str,(self.seq,op,boundary['generation'],
                       boundary['state_version'],boundary['tick'],*args)))+'\n',encoding='ascii')
        os.replace(tmp,self.box/f'request-{self.seq}')

    def _receive(self, timeout):
        path = self.box/f'reply-{self.seq}'
        end = time.monotonic()+timeout
        while not path.exists():
            if not self.alive() or (self.box/'finished').exists():
                raise RuntimeError('worker stopped before publishing receipt')
            if time.monotonic()>=end:
                raise TimeoutError('worker receipt timeout')
            time.sleep(.005 if self.seq else .05)
        # Stream rather than retaining every tick of a long advance in RAM.
        name = f'{self.seq:06d}.jsonl.gz'
        checksum = hashlib.sha256()
        last = None
        count = 0
        with path.open('rb') as raw, gzip.open(self.folder/name,'wb',compresslevel=2) as recording:
            prev = next(raw)
            for line in raw:
                checksum.update(prev)
                recording.write(prev)
                last = prev
                prev = line
                count += 1
        receipt = json.loads(prev)
        if receipt['seq']!=self.seq or (not receipt['blocked'] and
                count!=max(1,receipt['executed_ticks'])):
            raise ValueError('native receipt mismatch')
        row = json.loads(last) if last else None
        receipt.update(trace=name,trace_sha256=checksum.hexdigest(),frames=count)
        if row:
            receipt['state_hash']=snapshot_hash(row)
        path.unlink()
        if self.seq:
            (self.box/f'request-{self.seq}').unlink(missing_ok=True)
        return receipt,row

    def call(self, op, boundary, args=(0,0,0)):
        self._send(op,boundary,args)
        return self._receive(45)

    def close(self):
        self.stop_heartbeat.set()
        if self.keepalive and self.keepalive.is_alive():
            self.keepalive.join(timeout=2)
        if self.alive():
            try:
                self._send('close',dict(generation=0,state_version=0,tick=0),(0,0,0))
                self.proc.wait(timeout=3)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                subprocess.run(['docker','stop','-t','1',self.name],capture_output=True,timeout=15)
                self.proc.wait(timeout=8)
        for name in ('waves.bin','probe.log','raw-fp.csv','selfcheck.log','finished'):
            source = self.box/name
            if source.is_file():
                (self.folder/name).write_bytes(source.read_bytes())
        self.tmp.cleanup()
