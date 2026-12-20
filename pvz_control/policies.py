"""Controller-side base programs. One decision consumes one actual observation.

Implementations are immutable. All per-branch state must live in JSON memory.
A policy is never sent to the game or loaded as code from a plan document.
"""
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import ClassVar

from .protocol import digest


@dataclass(frozen=True)
class Decision:
    reason: str
    memory: dict
    # Exactly one of an action at this boundary or a positive wait.
    action: dict | None = None
    wait: int = 0
    evidence: dict = field(default_factory=dict)


class BasePolicy(ABC):
    """Stable name/version identify the implementation. Bump version on change."""
    name: ClassVar[str]
    version: ClassVar[int]

    @abstractmethod
    def parameters(self) -> dict:
        """Return canonical JSON configuration, with defaults resolved."""

    @abstractmethod
    def initial(self) -> dict:
        """Fresh branch-local memory, never shared with another run."""

    @abstractmethod
    def decide(self, observation: dict, elapsed: int, memory: dict) -> Decision:
        """Pure function. Proposed memory commits only with a confirmed receipt."""

    def spec(self):
        return {'policy':self.name,'version':self.version,'params':self.parameters()}

    def identity(self):
        return digest(self.spec())


@dataclass(frozen=True)
class PepperWatch(BasePolicy):
    """An explicit pepper track. No maintenance or opportunistic other actions."""
    name: ClassVar[str] = 'pepper-watch'
    version: ClassVar[int] = 1
    allowed_lanes: ClassVar[tuple] = (1,2,5,6)
    every: int = 50
    x: int = 580
    min_hp: int = 400
    lanes: tuple = (1,2,5,6)
    column: int = 4

    def __post_init__(self):
        for key,lo,hi in [('every',1,500),('x',0,900),('min_hp',1,100000),('column',1,9)]:
            value=getattr(self,key)
            if type(value) is not int or not lo<=value<=hi:
                raise ValueError(f'bad pepper-watch parameter: {key}')
        if (not isinstance(self.lanes,(list,tuple)) or not self.lanes
                or any(type(r) is not int or r not in self.allowed_lanes for r in self.lanes)
                or len(set(self.lanes))!=len(self.lanes)):
            raise ValueError('invalid or duplicate policy lanes')
        object.__setattr__(self,'lanes',tuple(sorted(self.lanes)))

    def parameters(self):
        return {**asdict(self),'lanes':list(self.lanes)}

    def initial(self):
        return {'last_wave':None,'shots':0,'last_target':None}

    def _card(self, cards):
        # Keep the published v1 rule and identity for historical plans.
        card=next((c for c in cards if c['slot']==5),None)
        if not card or card['type']!=20:
            raise ValueError('pepper-watch requires jalapeno in slot 5')
        return card

    def decide(self, observation, elapsed, memory):
        wave=observation['wave']
        card=self._card(observation['cards'])
        threats=[z for z in observation['zombies'] if z['lane'] in self.lanes
                 and z['type'] in (23,32) and z['hp']>=self.min_hp
                 and z['state'] not in (1,2,3)]
        threats.sort(key=lambda z:(z['x'],-z['hp'],z['lane'],z['id']))
        danger=[z for z in threats if z['x']<=self.x]
        ready=[z for z in danger if not z['freeze']]
        occupied={(p['row'],p['col']) for p in observation['plants'] if not p['crushed']}
        choices=[z for z in ready if (z['lane'],self.column) not in occupied]
        facts={'wave':wave,'candidates':len(danger),'unfrozen':len(ready),
               'cooldown':card['cooldown'],'sun':observation['sun']}
        if threats:
            front=threats[0]
            facts.update(front_id=front['id'],front_x=front['x'],front_freeze=front['freeze'])
        if memory['last_wave']==wave:
            reason='already_fired_this_wave'
        elif not danger:
            reason='outside_window'
        elif not ready:
            reason='frozen'
        elif not card['usable'] or observation['sun']<125:
            reason='pepper_unavailable'
        elif not choices:
            reason='occupied'
        else:
            target=choices[0]
            facts.update(target_id=target['id'],hp=target['hp'],lane=target['lane'])
            return Decision('unfrozen_giant_in_range',
                            {'last_wave':wave,'shots':memory['shots']+1,'last_target':target['id']},
                            action=dict(op='plant',row=target['lane'],col=self.column,slot=card['slot']),
                            evidence=facts)
        return Decision(reason,memory,wait=self.every,evidence=facts)


class PepperWatchV2(PepperWatch):
    """Find the natural card from the observed deck. Lanes are chosen by the caller."""
    version = 2
    allowed_lanes = (1,2,3,4,5,6)

    def _card(self, cards):
        card=next((c for c in cards if c['type']==20),None)
        if not card:
            raise ValueError('pepper-watch requires a jalapeno card')
        return card


def resolve(base):
    """Accept a trusted Python object or a versioned, registered CLI spec."""
    if isinstance(base,BasePolicy):
        return base
    if not isinstance(base,dict) or set(base)!={'policy','version','params'}:
        raise ValueError('base must be a policy spec or legacy action list')
    if (base['policy']!=PepperWatch.name or type(base['version']) is not int
            or base['version'] not in (PepperWatch.version,PepperWatchV2.version)):
        raise ValueError('unrecognized policy or version')
    if not isinstance(base['params'],dict):
        raise ValueError('policy params must be an object')
    try:
        cls = PepperWatch if base['version']==PepperWatch.version else PepperWatchV2
        return cls(**base['params'])
    except TypeError as exc:
        raise ValueError('unknown pepper-watch parameter') from exc
