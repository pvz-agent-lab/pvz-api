"""LLM-facing comparison composed exclusively of ordinary SDK calls."""
import copy
import json
import time

from .client import ControlError
from .brief import brief
from .policies import Decision, resolve
from .protocol import VERSION, digest, encode


def validate(plan, *, standalone=False):
    if not isinstance(plan,dict) or set(plan)-{'base_slots'}!={'version','horizon','base','intervention'}:
        raise ValueError('expected version, horizon, base, intervention and optional base_slots')
    slots=plan.get('base_slots',[])
    if (not isinstance(slots,list) or any(type(s) is not int or not 1<=s<=10 for s in slots)
            or len(slots)!=len(set(slots))):
        raise ValueError('base_slots must be a list of distinct slots 1..10')
    if not isinstance(plan['version'],str) or not 0<len(plan['version'])<=80:
        raise ValueError('a version is required')
    if type(plan['horizon']) is not int or not 1<=plan['horizon']<=5000:
        raise ValueError('horizon must be 1..5000')
    for key in ('base','intervention'):
        actions=plan[key]
        if key=='base' and not isinstance(actions,list):
            resolve(actions)
            continue
        if not isinstance(actions,list) or len(actions)>64 or (key=='intervention' and not actions and not standalone):
            raise ValueError('invalid action list')
        for a in actions:
            if not isinstance(a,dict) or a.get('op') not in ('plant','shovel-shell'):
                raise ValueError('unsupported operation')
            limits={'at':(0,plan['horizon']-1),'row':(1,6),'col':(1,9)}
            if a['op']=='plant':
                limits['slot']=(1,10)
            if set(a)!=set(limits)|{'op'}:
                raise ValueError('unexpected or missing action field')
            for field,(lo,hi) in limits.items():
                if type(a[field]) is not int or not lo<=a[field]<=hi:
                    raise ValueError('invalid action '+field)
            if key=='base' and (a['op']!='plant' or ('base_slots' in plan and a['slot'] not in slots)):
                raise ValueError('place extra actions in intervention, not base')


def normalized(plan, *, standalone=False):
    validate(plan,standalone=standalone)
    program=None if isinstance(plan['base'],list) else resolve(plan['base'])
    spec={**plan, 'base':program.spec() if program else plan['base']}
    return program,json.loads(encode(spec))


def check_point(observed,cursor):
    if observed['at']!=cursor['at'] or observed['state_hash']!=cursor['state_hash']:
        raise ControlError(dict(ok=False,error='stale_observation',protocol=VERSION))


def execute(program,plan,arm,parent,observe,apply,*,steps=None,resume=None):
    """Schedule decision boundaries and explicit interventions independently.

    Base acts first at ties. An intervening move never shifts the policy clock.
    A resumed wait continues to its original due tick, not the CLI call time.
    """
    # SDK programs may have non-JSON configuration, but mutable runtime state
    # belongs exclusively in the branch memory returned by decide().
    program=copy.deepcopy(program)
    identity=digest({'plan':plan,'arm':arm})
    scheduled=sorted(plan['intervention'] if arm=='B' else [],key=lambda a:a['at'])
    if resume is None:
        elapsed=due=0
        memory=program.initial()
    else:
        if (not isinstance(resume,dict) or resume.get('identity')!=identity
                or resume.get('session')!=parent['session_id']
                or resume.get('state_hash')!=parent['state_hash']
                or resume.get('tick')!=parent['boundary']['tick']):
            raise ValueError('continuation does not match policy, arm, session or board')
        if not all(type(resume.get(k)) is int for k in ('elapsed','due')) or not (
                0<=resume['elapsed']<=resume['due'] and resume['elapsed']<plan['horizon']):
            raise ValueError('bad or exhausted continuation')
        elapsed,due=resume['elapsed'],resume['due']
        memory=copy.deepcopy(resume.get('memory'))
        if not isinstance(memory,dict):
            raise ValueError('bad policy memory')
    if steps is not None and (type(steps) is not int or steps<=0):
        raise ValueError('steps must be positive')
    end=min(plan['horizon'],elapsed+(steps or plan['horizon']))
    scheduled=[a for a in scheduled if elapsed<=a['at']<end]
    decisions=[]
    same_tick=0
    while elapsed<end:
        if elapsed==due:
            observed=observe()
            decision=program.decide(copy.deepcopy(observed['observation']),elapsed,copy.deepcopy(memory))
            if (not isinstance(decision,Decision) or not isinstance(decision.memory,dict)
                    or type(decision.wait) is not int or decision.wait<0
                    or (decision.action is None)!=(decision.wait>0)):
                raise ValueError('policy must propose one base action or a positive wait')
            next_memory=json.loads(encode(decision.memory))
            entry=dict(elapsed=elapsed,tick=observed['boundary']['tick'],reason=decision.reason,
                       evidence=decision.evidence,action=decision.action,wait=decision.wait,
                       memory_before=memory,memory_after=next_memory)
            encode(entry)
            if decision.action is not None:
                same_tick+=1
                if same_tick>10 or not isinstance(decision.action,dict) or 'at' in decision.action:
                    raise ValueError('invalid policy action or no progress')
                action={**decision.action,'at':elapsed}
                validate({**plan,'base':[action]},standalone=True)
                apply('base',action)
            decisions.append(entry)
            memory=next_memory
            due=elapsed+decision.wait
            if due==elapsed:
                continue
        while scheduled and scheduled[0]['at']==elapsed:
            apply('intervention',scheduled.pop(0))
        stop=min(end,due,scheduled[0]['at'] if scheduled else end)
        apply('advance',{'ticks':stop-elapsed})
        elapsed=stop
        same_tick=0
    final=observe()
    return dict(policy=program.spec(),policy_hash=program.identity(),decisions=decisions,
                continuation=dict(session=parent['session_id'],identity=identity,
                                  state_hash=final['state_hash'],tick=final['boundary']['tick'],
                                  memory=memory,elapsed=elapsed,due=due))


def run_policy(client,session,plan,*,at,lease,arm='A',steps=None,resume=None):
    class RoundComplete(Exception):
        pass

    program,spec=normalized(plan,standalone=True)
    if not program or arm not in ('A','B'):
        raise ValueError('policy run requires an executable base and arm A or B')
    parent=cursor=client.observe(session)
    if at!=parent['at'] and at!=parent['boundary']:
        raise ControlError(dict(ok=False,error='stale_observation',protocol=VERSION))
    events=[]
    renew=time.monotonic()
    def observe():
        current=client.observe(session)
        check_point(current,cursor)
        return current
    def apply(source,action):
        nonlocal cursor,renew
        if time.monotonic()-renew>10:
            client.request('lease.renew',session=session,at=cursor['at'],lease=lease)
            renew=time.monotonic()
        op='advance' if source=='advance' else 'commit.'+action['op']
        params={k:v for k,v in action.items() if k not in ('op','at')}
        cursor=client.request(op,session=session,at=cursor['at'],lease=lease,**params)
        events.append(dict(source=source,op=op,params=params,at=cursor['at'],
                           request_id=cursor['request_id'],trace_sha256=cursor['receipt']['trace_sha256']))
        if cursor['boundary']['phase']=='round_complete':
            raise RoundComplete
    try:
        runtime=execute(program,spec,arm,parent,observe,apply,steps=steps,resume=resume)
    except RoundComplete:
        return dict(cursor,events=events,arm=arm,continuation=None)
    except ControlError as exc:
        raise ControlError(dict(exc.reply,confirmed_events=events,last_confirmed=cursor['at'])) from exc
    except Exception as exc:
        raise ControlError(dict(ok=False,protocol=VERSION,error='policy_error',detail=str(exc),
                                confirmed_events=events,last_confirmed=cursor['at'])) from exc
    return dict(protocol=VERSION,ok=True,session_id=session,arm=arm,at=cursor['at'],
                state_hash=cursor['state_hash'],events=events,**runtime)


def giant(obs,target):
    return next((z for z in obs['zombies'] if z['id']==target and z['type'] in (23,32)),None)


def findings(current, changes, target, start_tick):
    # Collect facts for every original plant. Only the caller knows which are core.
    protected={p['id']:p for p in current['plants'] if not p['crushed']}
    minimum={k:p['hp'] for k,p in protected.items()}
    disappeared={}
    hammer=death=missing=None
    first=giant(current,target)
    last_hp=first['hp'] if first else None
    hammer_at_parent=bool(first and first['state']==70)
    if hammer_at_parent:
        hammer=start_tick
    if first and first['state'] in (1,2,3):
        death=start_tick
    removals=[]
    previous=minimum.copy()
    released=set()
    for (tick,item,plants,wave),shovel in changes:
        alive=dict(plants)
        for k,p in protected.items():
            if k in released:
                continue
            if (shovel and p['type']==30 and k in previous and k not in alive
                    and (p['row'],p['col'])==shovel):
                released.add(k)
                removals.append(dict(tick=tick,id=k,row=p['row'],col=p['col'],hp_before=previous[k]))
                continue
            if k in alive:
                minimum[k]=min(minimum[k],alive[k])
            else:
                disappeared.setdefault(k,tick)
        previous=alive
        if not target:
            continue
        if item is None:
            if missing is None:
                missing=tick
            continue
        lane,kind,hp,status=item
        if missing is not None or kind!=first['type']:
            raise ValueError('ambiguous target after disappearance')
        last_hp=hp
        if status==70 and hammer is None:
            hammer=tick
        if status in (1,2,3) and death is None:
            death=tick
    # A consumed plant, transformation or disappearance does not prove damage.
    changes_by_id=[dict(id=k,row=p['row'],col=p['col'],type=p['type'],
                        max_observed_hp_drop=p['hp']-minimum[k],missing_tick=disappeared.get(k))
                   for k,p in protected.items() if minimum[k]<p['hp'] or k in disappeared]
    # Preserve the legacy metric (missing = 0 HP) for existing consumers.
    damage=[dict(row=p['row'],col=p['col'],type=p['type'],
                 max_hp_drop=p['hp'] if k in disappeared else p['hp']-minimum[k])
            for k,p in protected.items() if minimum[k]<p['hp'] or k in disappeared]
    outcome=('death_state_observed' if death is not None else
             'disappeared_unknown' if missing is not None else
             'alive_at_horizon' if last_hp is not None and last_hp>0 else 'unknown')
    return dict(plant_changes=changes_by_id,core_and_shell_damage=damage,explicit_shell_removals=removals,
                target=None if not target else dict(id=target,last_hp=last_hp,outcome=outcome,
                    hammer_at_parent=hammer_at_parent,first_hammer_tick=hammer,
                    first_death_state_tick=death,first_missing_tick=missing,
                    damage_source=None,gloom_shot_events=None))


def compare(client,session,plan,*,at,lease,target=0):
    class BranchLost(Exception):
        """Known terminal receipt. Stop this arm and keep its evidence."""

    program,plan=normalized(plan)
    parent=client.observe(session)
    obs=parent['observation']
    if type(target) is not int or not 0<=target<2**32 or (target and not giant(obs,target)):
        raise ValueError('target must be a giant at the current parent')
    if at!=parent['at'] and at!=parent['boundary']:
        raise ControlError(dict(ok=False,error='stale_observation',protocol=VERSION,at=parent['at']))
    cursor=client.capture(session,at=at,lease=lease)
    cp=cursor['checkpoint']
    evidence=[]

    def checkout():
        nonlocal cursor
        cursor=client.checkout(session,cp,at=cursor['at'],lease=lease)
        if cursor['state_hash']!=parent['state_hash']:
            raise ControlError(dict(ok=False,error='parent_mismatch',protocol=VERSION))
        client.request('lease.renew',session=session,at=cursor['at'],lease=lease)

    def run(arm):
        nonlocal cursor
        checkout()
        changes=[]
        events=[]
        step=0
        renew=time.monotonic()

        def apply(op,**params):
            nonlocal cursor,renew
            if time.monotonic()-renew>10:
                client.request('lease.renew',session=session,at=cursor['at'],lease=lease)
                renew=time.monotonic()
            try:
                cursor=client.request(op,session=session,at=cursor['at'],lease=lease,**params)
            except ControlError as exc:
                loss=exc.reply
                if (op!='advance' or exc.code!='game_lost' or loss.get('unknown') is not False
                        or not loss.get('checkout_allowed') or loss.get('boundary',{}).get('phase')!='lost'):
                    raise
                cursor=loss
            rid=cursor['request_id']
            evidence.append(rid)
            if cursor['boundary']['phase']=='round_complete':
                # The new chooser owns the board. A forecast must never claim a
                # successful rollback or issue another action across this boundary.
                raise ControlError(dict(cursor,ok=False,error='comparison_reached_round_end',
                                        completed_arm=arm,returned_to_parent=False))
            projection=client.request('record.project',session=session,id=rid,target=target)
            shovel=(params['row'],params['col']) if op=='commit.shovel-shell' else None
            changes.extend((row,shovel) for row in projection['changes'])
            events.append(dict(op=op,params=params,at=cursor['at'],request_id=rid,
                               trace_sha256=projection['trace_sha256'],
                               executed_ticks=cursor['receipt']['executed_ticks']))
            if cursor['boundary']['phase']=='lost':
                raise BranchLost

        def observe():
            result=client.observe(session)
            check_point(result,cursor)
            return result
        def act(source,action):
            op='advance' if source=='advance' else 'commit.'+action['op']
            apply(op,**{k:v for k,v in action.items() if k not in ('op','at')})
            events[-1]['source']=source
        runtime={}
        try:
            if program:
                runtime=execute(program,plan,arm,parent,observe,act)
            else:
                actions=plan['base']+(plan['intervention'] if arm=='B' else [])
                for action in sorted(actions,key=lambda a:a['at']):
                    if action['at']>step:
                        apply('advance',ticks=action['at']-step)
                        step=action['at']
                    apply('commit.'+action['op'],**{k:v for k,v in action.items() if k not in ('op','at')})
                apply('advance',ticks=plan['horizon']-step)
        except BranchLost:
            runtime['terminal_receipt']=cursor['receipt']
        end=observe()
        facts=findings(obs,changes,target,parent['boundary']['tick'])
        last=brief(end)
        return dict(branch=cursor['branch'],events=events,end_tick=end['boundary']['tick'],
                    outcome='loss' if end['boundary']['phase']=='lost' else 'window_end',
                    executed_ticks=sum(e['executed_ticks'] for e in events),
                    end_lanes=last['lanes_nearest_x_count'],end_cd=last['cd'],
                    end_hash=end['state_hash'],end_wave=end['observation']['wave'],
                    end_sun=end['observation']['sun'],**facts,**runtime)

    result=None
    failure=None
    try:
        result={'A':run('A'),'B':run('B')}
    except ControlError as exc:
        failure=exc.reply
    except Exception as exc:
        # A user-supplied strategy can raise after earlier decisions were
        # acknowledged. Restore only against the last confirmed boundary.
        failure=dict(ok=False,error='policy_error' if program else 'ambiguous_observation',
                     detail=str(exc),protocol=VERSION)
    # Never send a second mutation after an unknown result. A known rejection
    # can be unwound only if the last acknowledged boundary still owns the board.
    if failure and (failure.get('unknown') or failure.get('blocked') or failure['error'] in
                    ('transport_unknown','execution_unknown','parent_mismatch',
                     'stale_generation','stale_observation','lease_expired','lease_required')):
        raise ControlError(dict(failure,checkpoint=cp,request_ids=evidence,returned_to_parent=False))
    try:
        checkout()
        cursor=client.release(session,cp,at=cursor['at'],lease=lease)
    except ControlError as exc:
        raise ControlError(dict(exc.reply,checkpoint=cp,request_ids=evidence,
                                returned_to_parent=False,comparison_error=failure)) from exc
    if failure:
        raise ControlError(dict(failure,at=cursor['at'],request_ids=evidence,returned_to_parent=True))
    current={k:obs[k] for k in ('wave','sun','refresh')}
    current.update(tick=parent['boundary']['tick'],flags=parent.get('flags'),
                   zombie_types=obs.get('zombie_types'),preview_only_types=obs.get('preview_only_types'),
                   giants=[z for z in obs['zombies'] if z['type'] in (23,32)])
    return dict(protocol=VERSION,ok=True,session_id=session,at=cursor['at'],returned_to_parent=True,
                observation_now=current,teacher_futures=dict(parent=parent['boundary'],
                    parent_hash=parent['state_hash'],plan=plan,plan_hash=digest(plan),**result),
                selected_action=None,rationale=None)
