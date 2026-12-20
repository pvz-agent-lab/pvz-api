"""Synchronous Python SDK. Never retry ambiguous writes automatically."""
import os
import socket
import uuid

from .protocol import VERSION, default_socket, send, receive
from .scenario import Scenario, load_scenario


class ControlError(Exception):
    def __init__(self, reply):
        self.reply = reply
        self.code = reply['error']
        super().__init__(self.code)


class Client:
    def __init__(self, path=None, timeout=240):
        self.path = str(path or default_socket())
        self.timeout = timeout
        self.sock = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.disconnect()

    def disconnect(self):
        if self.sock:
            self.sock.close()
            self.sock = None

    def request(self, op, *, session=None, at=None, lease=None, request_id=None, **args):
        rid = request_id or uuid.uuid4().hex
        if op == 'session.create':
            scenario = args.pop('scenario', None)
            if scenario is None:
                scenario = os.getenv('PVZ_SCENARIO')
            if scenario is not None:
                if not isinstance(scenario, Scenario):
                    scenario = load_scenario(scenario)
                args['scenario'] = scenario.wire()
        msg = dict(protocol=VERSION, op=op, request_id=rid, params=args)
        if session is not None:
            msg['session_id'] = session
        if at is not None:
            if isinstance(at,dict):
                if at['session_id'] != session or at['phase'] not in ('fight','lost','round_complete'):
                    raise ValueError('boundary scope mismatch')
                at = f"{at['generation']}:{at['tick']}:{at['state_version']}"
            msg['at'] = at
        if lease is not None:
            msg['lease'] = lease
        try:
            if self.sock is None:
                self.sock = socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
                self.sock.settimeout(self.timeout)
                self.sock.connect(self.path)
            send(self.sock,msg)
            response = receive(self.sock)
            if response.get('request_id')!=rid or response.get('protocol')!=VERSION:
                raise ValueError('unexpected response envelope')
        except (OSError, EOFError, ValueError) as exc:
            self.disconnect()
            raise ControlError(dict(protocol=VERSION,request_id=rid,ok=False,error='transport_unknown',
                                    detail=str(exc))) from exc
        if not response['ok']:
            raise ControlError(response)
        return response

    def create(self, seed, *, scenario=None, **kw):
        """Start from a client-side manifest path or Scenario. Seed can be 'random'."""
        return self.request('session.create',seed=seed,scenario=scenario,**kw)

    def observe(self, session, **kw):
        return self.request('observe',session=session,**kw)

    def advance(self, session, ticks, *, at, lease, **kw):
        return self.request('advance',session=session,ticks=ticks,at=at,lease=lease,**kw)

    def plant(self, session, slot, row, col, *, at, lease, **kw):
        return self.request('commit.plant',session=session,slot=slot,row=row,col=col,at=at,lease=lease,**kw)

    def shovel_shell(self, session, row, col, *, at, lease, **kw):
        return self.request('commit.shovel-shell',session=session,row=row,col=col,at=at,lease=lease,**kw)

    def capture(self, session, *, at, lease, **kw):
        return self.request('checkpoint.capture',session=session,at=at,lease=lease,**kw)

    def checkout(self, session, checkpoint, *, at, lease, **kw):
        return self.request('checkout',session=session,checkpoint=checkpoint,at=at,lease=lease,
                            fork_strategy='native_restore',fallback_policy='deny',**kw)

    def release(self, session, checkpoint, *, at, lease, **kw):
        return self.request('checkpoint.release',session=session,checkpoint=checkpoint,at=at,lease=lease,**kw)

    def close(self, session, *, at, lease, **kw):
        return self.request('session.close',session=session,at=at,lease=lease,**kw)

    def query(self, rid):
        return self.request('request.show',id=rid)

    def compare(self, session, plan, *, at, lease, target=0):
        from .tactics import compare
        return compare(self,session,plan,at=at,lease=lease,target=target)

    def run_policy(self, session, plan, *, at, lease, arm='A', steps=None, resume=None):
        from .tactics import run_policy
        return run_policy(self,session,plan,at=at,lease=lease,arm=arm,steps=steps,resume=resume)
