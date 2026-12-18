"""Docker owns the container. A daemon attaches to its private message channel."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import re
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
        self.archive = archive.resolve()
        self.avz = avz.resolve()
        self.state = state
        self.image_name = image

    def prepare(self):
        avz = self.avz.resolve(strict=True)
        if sha(self.archive) != ARCHIVE_HASH:
            raise ValueError('unrecognized EN 1051 archive')
        self.image = subprocess.check_output(
            ['docker', 'image', 'inspect', self.image_name, '--format', '{{.Id}}'], text=True).strip()
        inputs = [*avz.glob('inc/*.h'), *avz.glob('tools/injector/src/*.*'),
                  *avz.glob('tests/branch/*.sh'), *avz.glob('tests/branch/*.cpp'),
                  *avz.glob('tests/branch/*.inc'), avz/'tests/avz_fork_selfcheck.cpp',
                  *(avz/'src'/name for name in ('avz_branch.cpp','avz_rng.cpp','avz_asm.cpp'))]
        self.sources = {str(f.relative_to(avz)):sha(f) for f in sorted(inputs)}
        key = hashlib.sha256((self.image + json.dumps(self.sources)).encode()).hexdigest()
        self.bin = self.state/'build'/key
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
        self.prepare()
        return WineWorker.launch(self, sid, seed)

    def attach(self, sid, expected=None):
        return WineWorker.attach(self.state, sid, expected)


def inspect_container(ref):
    result = subprocess.run(['docker', 'container', 'inspect', ref], text=True,
                            capture_output=True, timeout=10)
    if result.returncode:
        if 'No such' in result.stderr:
            return None
        raise RuntimeError('Docker Engine unavailable: ' + result.stderr.strip())
    return json.loads(result.stdout)[0]


class WorkerGone(Exception):
    """Docker explicitly confirmed absence of the previously recorded container."""


class WineWorker:
    """One mailbox per session. Only an explicit close disposes an online game."""

    def __init__(self, state, sid):
        if not re.fullmatch('[0-9a-f]{32}', sid):
            raise ValueError('invalid session identity')
        self.sid = sid
        self.name = 'pvz-live-' + sid
        self.folder = state/'sessions'/sid
        self.box = Path('/var/tmp')/self.name
        self.prefix = 'prefix-' + sid
        self.container = None
        self.instance = None
        self.seq = 0
        self.last_request = 'root'
        self._checked = 0
        self.labels = {'lab.pvz.session':sid, 'lab.pvz.worker':self.name,
                       'lab.pvz.prefix':self.prefix, 'lab.pvz.endpoint':'files-v2'}

    @classmethod
    def launch(cls, factory, sid, seed):
        w = cls(factory.state, sid)
        w.folder.mkdir(parents=True)
        w.box.mkdir(mode=0o700)
        meta = dict(session_id=sid,worker_id=w.name,prefix_id=w.prefix,seed=seed,
                    archive_sha256=ARCHIVE_HASH,image=factory.image,build=factory.sources,
                    binaries=factory.binaries,profile='FE-1051/controlled-fight/1',
                    fp='masked-clear-v1',base='explicit-only')
        (w.folder/'profile.json').write_text(json.dumps(meta,indent=2)+'\n')
        labels = [arg for k,v in w.labels.items() for arg in ('--label',f'{k}={v}')]
        try:
            cid = subprocess.check_output(
                [*DOCKER,'--detach','--name',w.name,*labels,'--shm-size','256m',
                 '-v',f'{factory.archive}:/input.zip:ro','-v',f'{factory.bin}:/pkg:ro',
                 '-v',f'{factory.avz}/tests/branch:/probe:ro','-v',f'{w.box}:/out',
                 factory.image,'bash','/probe/worker.sh',str(seed),'0','0','0','RPC'],
                text=True, timeout=45).strip()
            w.container = cid
            w._verify_container()
            w.first = w.receive(0, 'root', 60)
            if w.first[0]['code'] != 'ok':
                raise RuntimeError('worker refused initialization')
            w.instance = w.first[0]['instance']
        except Exception:
            # Only a never-published, failed bootstrap may clean itself up.
            if w.container:
                w.close()
            elif inspect_container(w.name) is None:
                w._cleanup()
            raise
        return w

    def _verify_container(self):
        info = inspect_container(self.container or self.name)
        if not info:
            raise WorkerGone('original container no longer exists')
        labels = info['Config']['Labels'] or {}
        if (not info['State']['Running'] or info['Name']!='/'+self.name
                or any(labels.get(k)!=v for k,v in self.labels.items())
                or not any(m['Destination']=='/out' and m['Source']==str(self.box)
                           for m in info['Mounts'])):
            raise RuntimeError('container or mailbox identity mismatch')
        self.container = info['Id']
        self._checked = time.monotonic()

    @classmethod
    def attach(cls, state, sid, expected):
        w = cls(state, sid)
        if expected:
            if expected['prefix_id']!=w.prefix:
                raise ValueError('prefix identity mismatch')
            w.container = expected['container_id']
            w.instance = expected['instance_id']
            w.seq = expected['seq']
            w.last_request = expected['last_request']
        w._verify_container()
        w._private()
        return w

    def _private(self):
        stat = self.box.lstat()
        if (self.box.is_symlink() or not self.box.is_dir() or stat.st_uid!=os.getuid()
                or stat.st_mode & 0o077):
            raise RuntimeError('unsafe worker mailbox')

    def identity(self):
        return dict(container_id=self.container,instance_id=self.instance,prefix_id=self.prefix,
                    seq=self.seq,last_request=self.last_request)

    def alive(self):
        if (self.box/'finished').exists():
            return False
        if time.monotonic()-self._checked > 2:
            try:
                self._verify_container()
            except (OSError, RuntimeError, WorkerGone, subprocess.SubprocessError):
                return False
        return True

    def _wait(self, path, timeout):
        deadline=time.monotonic()+timeout
        while not path.is_file():
            if not self.alive():
                raise RuntimeError('worker stopped before publishing receipt')
            if time.monotonic()>=deadline:
                raise TimeoutError('worker receipt timeout')
            time.sleep(.01)

    def inspect(self):
        # A challenge issued after a restart cannot be satisfied by stale files.
        nonce=uuid.uuid4().hex
        tmp=self.box/'inspect.tmp'
        tmp.write_text(nonce,encoding='ascii')
        os.replace(tmp,self.box/'inspect')
        path=self.box/('status-'+nonce)
        self._wait(path,60)
        lines=path.read_bytes().splitlines()
        path.unlink()
        status=json.loads(lines[-1])
        if status['nonce']!=nonce or (self.instance and status['instance']!=self.instance):
            raise RuntimeError('game identity mismatch')
        self.instance=status['instance']
        return status,json.loads(lines[0]) if len(lines)==2 else None

    def _send(self, op, boundary, args, rid):
        if not self.alive():
            raise RuntimeError('worker not running')
        seq=self.seq+1
        path=self.box/f'request-{seq}'
        if path.exists() or (self.box/f'reply-{seq}').exists():
            raise RuntimeError('refusing to overwrite pending request')
        tmp=self.box/'request.tmp'
        tmp.write_text(' '.join(map(str,(seq,op,boundary['generation'],
                       boundary['state_version'],boundary['tick'],*args,rid)))+'\n',encoding='ascii')
        os.replace(tmp,path)
        return seq

    def receive(self, seq, rid, timeout=45):
        path = self.box/f'reply-{seq}'
        self._wait(path,timeout)
        name = f'{seq:06d}.jsonl.gz'
        tmp = self.folder/(name+'.tmp')
        checksum = hashlib.sha256()
        last = None
        count = 0
        with path.open('rb') as raw, gzip.open(tmp,'wb',compresslevel=2) as recording:
            prev = next(raw)
            for line in raw:
                checksum.update(prev)
                recording.write(prev)
                last = prev
                prev = line
                count += 1
        receipt = json.loads(prev)
        if (receipt['seq']!=seq or receipt['request_id']!=rid
                or (self.instance and receipt['instance']!=self.instance)
                or (not receipt['blocked'] and count!=max(1,receipt['executed_ticks']))):
            raise ValueError('native receipt mismatch')
        row = json.loads(last) if last else None
        receipt.update(trace=name,trace_sha256=checksum.hexdigest(),frames=count)
        if row:
            receipt['state_hash']=snapshot_hash(row)
        os.replace(tmp,self.folder/name)
        self.seq,self.last_request=seq,rid
        return receipt,row

    def recover_reply(self, seq, rid):
        if not (self.box/f'reply-{seq}').is_file():
            return None
        try:
            return self.receive(seq,rid)
        except (ValueError,KeyError,TypeError,StopIteration):
            # An incomplete or unrelated receipt is never proof of execution.
            return None

    def acknowledge(self):
        # Keep both sides of the exchange until the SQLite commit is durable.
        for kind in ('request','reply'):
            (self.box/f'{kind}-{self.seq}').unlink(missing_ok=True)

    def call(self, op, boundary, args=(0,0,0), *, request_id):
        seq=self._send(op,boundary,args,request_id)
        return self.receive(seq,request_id)

    def _cleanup(self):
        if not self.box.exists():
            return
        self._private()
        for name in ('waves.bin','probe.log','raw-fp.csv','selfcheck.log','finished'):
            source = self.box/name
            if source.is_file():
                shutil.copyfile(source,self.folder/name)
        shutil.rmtree(self.box)

    def close(self):
        if self.alive():
            try:
                self._send('close',dict(generation=0,state_version=0,tick=0),(0,0,0),'close')
                self._wait(self.box/'finished',3)
            except (OSError,RuntimeError,TimeoutError):
                pass
        # Exact container ID, never a prefix match or a host-wide cleanup.
        if inspect_container(self.container) is not None:
            subprocess.run(['docker','stop','-t','2',self.container],capture_output=True,timeout=15)
            end=time.monotonic()+10
            while inspect_container(self.container) is not None:
                if time.monotonic()>=end:
                    raise RuntimeError('container was not released')
                time.sleep(.1)
        self._cleanup()
