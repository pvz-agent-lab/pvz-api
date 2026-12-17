import argparse
import json
import os
from pathlib import Path

from .client import Client,ControlError
from .protocol import VERSION, default_socket


class Arguments(argparse.ArgumentParser):
    def error(self,message):
        print(json.dumps(dict(protocol=VERSION,ok=False,error='invalid_arguments',detail=message)))
        self.exit(2)


def parser():
    cli=Arguments(prog='pvz',description='Local EN 1051 control and recorded branch comparisons')
    cli.add_argument('--socket',default=default_socket())
    commands=cli.add_subparsers(dest='command',required=True)
    daemon=commands.add_parser('daemon')
    daemon.add_argument('--game',type=Path,required=True)
    daemon.add_argument('--state',type=Path,required=True)
    daemon.add_argument('--avz',type=Path,default=Path(__file__).resolve().parents[2]/'avz')
    daemon.add_argument('--image',default='liangyi:local')
    groups={}

    def method(name,session=True,write=False):
        if '.' in name:
            group,leaf=name.split('.')
            if group not in groups:
                groups[group]=commands.add_parser(group).add_subparsers(required=True)
            p=groups[group].add_parser(leaf)
        else:
            p=commands.add_parser(name)
        p.set_defaults(op=name)
        p.add_argument('--request-id')
        if session:
            p.add_argument('-s','--session',default=os.getenv('PVZ_SESSION'),required=not os.getenv('PVZ_SESSION'))
        if write:
            p.add_argument('--at',required=True,help='generation:tick:state_version from the last receipt')
            if name!='lease.acquire':
                p.add_argument('--lease',default=os.getenv('PVZ_LEASE'),required=not os.getenv('PVZ_LEASE'))
        return p

    method('session.create',False).add_argument('--seed',required=True,type=int)
    method('session.list',False)
    method('session.show')
    method('session.close',write=True)
    method('request.show',False).add_argument('id')
    project=method('record.project')
    project.add_argument('id')
    project.add_argument('--target',type=int,default=0)
    compare=commands.add_parser('compare',help='fork two branches, compare, return to the parent')
    compare.add_argument('--plan',required=True,type=Path)
    compare.add_argument('--target',type=int,default=0)
    compare.add_argument('-s','--session',default=os.getenv('PVZ_SESSION'),required=not os.getenv('PVZ_SESSION'))
    compare.add_argument('--at',required=True)
    compare.add_argument('--lease',default=os.getenv('PVZ_LEASE'),required=not os.getenv('PVZ_LEASE'))
    policy=commands.add_parser('policy').add_subparsers(dest='policy_cmd',required=True)
    run=policy.add_parser('run',help='execute a versioned base policy on the current branch')
    run.add_argument('--plan',required=True,type=Path)
    run.add_argument('--arm',choices=['A','B'],default='A')
    run.add_argument('--steps',type=int)
    run.add_argument('--resume',type=Path,help='prior run result or continuation JSON')
    run.add_argument('-s','--session',default=os.getenv('PVZ_SESSION'),required=not os.getenv('PVZ_SESSION'))
    run.add_argument('--at',required=True)
    run.add_argument('--lease',default=os.getenv('PVZ_LEASE'),required=not os.getenv('PVZ_LEASE'))
    for name in ('lease.acquire','lease.renew','lease.release'):
        method(name,write=True)
    method('observe').add_argument('--brief',action='store_true',
                                   help='per-lane threats, giant IDs, card cooldowns and formation HP')
    method('branch.list')
    method('checkpoint.list')
    method('checkpoint.capture',write=True)
    method('checkpoint.release',write=True).add_argument('checkpoint')
    method('advance',write=True).add_argument('ticks',type=int)
    for kind in ('plant','shovel-shell'):
        action=method('commit.'+kind,write=True)
        if kind=='plant':
            action.add_argument('--slot',type=int,required=True,help='1-based seed slot')
        action.add_argument('--row',type=int,required=True)
        action.add_argument('--col',type=int,required=True)
    checkout=method('checkout',write=True)
    checkout.add_argument('checkpoint')
    checkout.add_argument('--fork-strategy',default='native_restore',choices=['native_restore'])
    checkout.add_argument('--fallback-policy',default='deny',choices=['deny'])
    return cli


def main():
    cmd=vars(parser().parse_args())
    path=cmd.pop('socket')
    command=cmd.pop('command')
    if command=='daemon':
        from .daemon import serve
        serve(path,cmd['state'],cmd['game'],cmd['avz'],cmd['image'])
        return 0
    try:
        with Client(path) as client:
            if command=='policy':
                cmd.pop('policy_cmd')
                cmd['plan']=json.loads(cmd['plan'].read_text(encoding='utf-8'))
                if cmd['resume']:
                    data=json.loads(cmd['resume'].read_text(encoding='utf-8'))
                    if not isinstance(data,dict):
                        raise ValueError('invalid continuation')
                    cmd['resume']=data.get('continuation',data)
                reply=client.run_policy(**cmd)
            elif command=='compare':
                cmd['plan']=json.loads(cmd['plan'].read_text(encoding='utf-8'))
                reply=client.compare(**cmd)
            else:
                compact=cmd.pop('brief',False)
                reply=client.request(**cmd)
                if compact:
                    from .brief import brief
                    reply=brief(reply)
    except ControlError as exc:
        reply=exc.reply
    except (OSError,ValueError) as exc:
        reply=dict(protocol=VERSION,ok=False,error='invalid_input',detail=str(exc))
    print(json.dumps(reply,ensure_ascii=False,allow_nan=False,separators=(',',':')))
    return 0 if reply['ok'] else 2
