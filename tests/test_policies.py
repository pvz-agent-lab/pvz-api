"""Test program semantics, not game behavior. Real receipts are in live.py."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pvz_control import BasePolicy,Decision,PepperWatch
from pvz_control.brief import card_name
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
        for spec in (dict(p.spec(),version=3),dict(p.spec(),version=True),
                     dict(p.spec(),params={'maintenance':True}),dict(p.spec(),policy='full')):
            with self.assertRaises(ValueError):
                resolve(spec)

    def test_versioned_policy_uses_actual_card(self):
        policy=resolve(dict(policy='pepper-watch',version=2,params=dict(lanes=[3])))
        obs=dict(plants=[],wave=1,sun=300,cards=[dict(slot=9,type=20,usable=True,cooldown=0)],
                 zombies=[giant(2,350,3)])
        self.assertEqual(policy.decide(obs,0,policy.initial()).action['slot'],9)
        self.assertEqual(resolve(policy.spec()).identity(),policy.identity())
        with self.assertRaises(ValueError):
            PepperWatch().decide(obs,0,{})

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
                validate(dict(version='v1',horizon=1,base_slots=[1,2,3,4,5],
                              base=[dict(op='plant',at=0,row=1,col=1,slot=slot)],
                              intervention=[]),standalone=True)

    def test_task_declares_base_slots(self):
        action=dict(op='plant',slot=9,at=0,row=1,col=1)
        plan=dict(version='v1',horizon=5,base=[action],intervention=[])
        validate(plan,standalone=True)
        validate(dict(plan,base_slots=[9]),standalone=True)
        for slots in ([],[1,2],[9,9],[True],[11],None):
            with self.assertRaises(ValueError):
                validate(dict(plan,base_slots=slots),standalone=True)

    def test_general_plant_observations(self):
        self.assertEqual(card_name(dict(type=48,imitator=8)), '模仿小喷')
        self.assertEqual(card_name(dict(type=48,imitator=0)), '模仿豌豆')
        self.assertEqual(card_name(dict(type=48,imitator=14)), '模仿冰')
        obs=dict(plants=[dict(id=7,type=0,row=1,col=2,hp=300,crushed=False),
                         dict(id=8,type=2,row=2,col=3,hp=300,crushed=False)],zombies=[])
        rows=[([1,None,[[7,289],[8,300]],0],None),([2,None,[[7,300]],0],None)]
        changes=findings(obs,rows,0,0)['plant_changes']
        self.assertEqual([(p['id'],p['max_observed_hp_drop'],p['missing_tick']) for p in changes],
                         [(7,11,None),(8,0,2)])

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
