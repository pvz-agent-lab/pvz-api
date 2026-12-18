"""Private Linux UDS daemon. Reconnect to an independent worker before serving clients."""
import fcntl
import os
from pathlib import Path
import signal
import socketserver
import stat
import sys
import threading

from .backend import Backend
from .protocol import send, receive
from .worker import WineFactory


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            while True:
                msg=receive(self.request)
                reply=self.server.backend.dispatch(msg)
                send(self.request,reply)
        except (EOFError, OSError, ValueError, RecursionError):
            return


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads=True


def serve(socket_path,state,archive,avz,image):
    os.umask(0o077)
    path=Path(socket_path).absolute()
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if path.parent.stat().st_uid!=os.getuid() or path.parent.stat().st_mode & 0o077:
        raise ValueError('use a private socket directory (mode 0700)')
    state=state.resolve()
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (state/'daemon.lock').open('a') as lock, (path.parent/(path.name+'.lock')).open('a') as sock_lock:
        for handle in (lock,sock_lock):
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        factory=WineFactory(avz.resolve(),archive,state,image)
        if path.exists():
            if not stat.S_ISSOCK(path.lstat().st_mode):
                raise ValueError('socket path occupied by a regular file')
            path.unlink()
        backend=Backend(factory,state/'journal.sqlite')
        with Server(str(path),Handler) as server:
            try:
                server.backend=backend
                def stop(*_):
                    threading.Thread(target=server.shutdown,daemon=True).start()
                signal.signal(signal.SIGTERM,stop)
                signal.signal(signal.SIGINT,stop)
                print(f'pvz-control ready {path}',file=sys.stderr,flush=True)
                try:
                    server.serve_forever(poll_interval=.1)
                finally:
                    server.backend.shutdown()
            finally:
                path.unlink(missing_ok=True)
