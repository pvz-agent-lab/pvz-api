"""Developer-only test: Go client vs the original Python v1 server and a fake Worker."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


def test(baseline, binary):
    # Read a separate clean checkout so this test never imports a stale daemon
    # from the current Python SDK.
    sys.path[:0] = [str(baseline/'tests'), str(baseline)]
    from test_protocol import Transport
    from pvz_control.backend import Backend
    from pvz_control.daemon import Server, Handler
    from pvz_control import Client

    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp)
        address=str(root/'v1.sock')
        with Server(address, Handler) as server:
            server.backend=Backend(Transport(root), root/'journal.sqlite')
            worker=threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                env={'PATH':'/nonexistent','PVZ_SOCKET':address}

                def cli(*words,error=None):
                    p=subprocess.run([binary,*words],env=env,capture_output=True,timeout=15)
                    r=json.loads(p.stdout)
                    if r.get('error')!=error or p.returncode!=(2 if error else 0):
                        raise ValueError(f"unexpected {words[0]} result {r.get('error')}")
                    return r

                assert not cli('session','list')['sessions']
                cli('session','create','--seed','random',error='invalid_seed')
                root_args=('session','create','--seed','7','--request-id','same')
                c=cli(*root_args)
                assert c==cli(*root_args)
                cli('session','create','--seed','8','--request-id','same',error='request_conflict')
                env.update(PVZ_SESSION=c['session_id'],PVZ_LEASE=c['lease'])
                with Client(address) as sdk:
                    python=sdk.observe(c['session_id'])
                go=cli('observe')
                assert all(go[k]==python[k] for k in ('session_id','at','state_hash','observation'))
                cli('advance','1','--at','2:1:0',error='stale_generation')
                cli('advance','1','--at','1:2:1',error='stale_observation')
                assert cli('close','--at',go['at'])['closed']
                assert not cli('session','list')['sessions']
            finally:
                server.shutdown()
                worker.join()
                server.backend.shutdown()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline',type=Path,help='separate checkout of 8df9afe')
    parser.add_argument('binary',type=Path)
    args=parser.parse_args()
    test(args.baseline.resolve(strict=True),args.binary.resolve(strict=True))
    print('v1 interoperability verified')
