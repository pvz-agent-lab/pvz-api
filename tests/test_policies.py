"""Test program semantics, not game behavior. Real receipts are in live.py."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pvz_control import BasePolicy,Decision,PepperWatch
from pvz_control.policies import resolve
from pvz_control.tactics import execute,findings,normalized,validate


class Example(BasePolicy):
    name='ice-once'
    version=1

    def parameters(self):
        return {}

    def initial(self):
        return {'used':False}

    def decide(self,obs,elapsed,memory):
        if not memory['used'] and obs['wave']==2:
            return Decision('first wave 2 sample',{'used':True},
                            action=dict(op='plant',slot=1,row=1,col=3))
        return Decision('waiting',memory,wait=40)


def giant(i,x,lane,freeze=0):
    return dict(id=i,x=x,lane=lane,freeze=freeze,hp=3000,state=0,type=23)


class Policies(unittest.TestCase):
    def test_canonical_version(self):
        p=PepperWatch(lanes=(6,1))
        self.assertEqual(p.identity(),resolve(p.spec()).identity())
        self.assertEqual(p.identity(),PepperWatch(lanes=(1,6)).identity())
        self.assertNotEqual(p.identity(),PepperWatch(lanes=(6,1),x=600).identity())
        for spec in (dict(p.spec(),version=2),dict(p.spec(),version=True),
                     dict(p.spec(),params={'maintenance':True}),dict(p.spec(),policy='full')):
            with self.assertRaises(ValueError):
                resolve(spec)

    def test_live_observation_changes_decision(self):
        p=PepperWatch()
        obs=dict(plants=[],wave=1,sun=300,cards=[dict(slot=5,type=20,usable=True,cooldown=0)],
                 zombies=[giant(2,350,1,10),giant(5,420,5)])
        a=p.decide(obs,0,p.initial())
        self.assertEqual(a.action['row'],5)
        obs['zombies'][0]['freeze']=0
        self.assertEqual(p.decide(obs,0,p.initial()).action['row'],1)
        self.assertIsNone(p.decide(obs,1,a.memory).action)
        obs['wave']=2
        self.assertIsNotNone(p.decide(obs,1,a.memory).action)

    def test_stateful_python_and_wait_resume(self):
        plan=dict(version='v1',horizon=130,base=Example(),
                  intervention=[dict(at=45,op='shovel-shell',row=5,col=2)])
        program,spec=normalized(plan)
        now=[0]
        commits=[]

        def observe():
            return dict(session_id='s',boundary={'tick':now[0]},state_hash=str(now[0]),
                        observation={'wave':1 if now[0]<40 else 2})

        def apply(src,op):
            if src=='advance':
                now[0]+=op['ticks']
            else:
                commits.append((now[0],src))

        x=execute(program,spec,'B',observe(),observe,apply,steps=45)
        self.assertEqual(x['continuation']['due'],80)
        self.assertEqual(commits,[(40,'base')])
        with self.assertRaises(ValueError):
            execute(program,spec,'A',observe(),observe,apply,resume=x['continuation'])
        with self.assertRaises(ValueError):
            execute(program,spec,'B',dict(observe(),state_hash='other'),observe,apply,resume=x['continuation'])
        y=execute(program,spec,'B',observe(),observe,apply,resume=x['continuation'])
        self.assertEqual(commits,[(40,'base'),(45,'intervention')])
        self.assertEqual([d['elapsed'] for d in y['decisions']],[80,120])
        self.assertEqual(now[0],130)

    def test_maintenance_is_never_implicit(self):
        for slot in (6,7,8,9,10):
            with self.assertRaises(ValueError):
                validate(dict(version='v1',horizon=1,
                              base=[dict(op='plant',at=0,row=1,col=1,slot=slot)],
                              intervention=[]),standalone=True)

    def test_hammer_and_deliberate_removal(self):
        obs=dict(plants=[dict(id=5,type=30,row=2,col=2,hp=3460,crushed=False)],
                 zombies=[dict(giant(42,215,2),state=70)])
        rows=[([5307,[2,23,20,70],[[5,3436]],3],None),
              ([5307,[2,23,20,70],[],3],(2,2)),([5331,[2,23,0,1],[],3],None)]
        result=findings(obs,rows,42,5306)
        self.assertEqual(result['core_and_shell_damage'][0]['max_hp_drop'],24)
        self.assertEqual(result['explicit_shell_removals'][0]['hp_before'],3436)
        self.assertTrue(result['target']['hammer_at_parent'])
        self.assertEqual(result['target']['first_hammer_tick'],5306)
        self.assertEqual(result['target']['first_death_state_tick'],5331)


if __name__=='__main__':
    unittest.main(verbosity=2)
