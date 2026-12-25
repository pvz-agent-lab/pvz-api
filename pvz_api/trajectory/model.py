"""Public facts. A boundary is identified by its place in history, not its clock."""
from dataclasses import asdict, dataclass


class RecordingError(ValueError):
    """Machine-readable failure reason plus a human-readable location."""

    def __init__(self, code, detail):
        self.code = code
        super().__init__(f'{code}: {detail}')


def require(condition, detail):
    if not condition:
        raise RecordingError('corrupt', detail)


def identifier(value):
    return isinstance(value, str) and bool(value.strip())


@dataclass(frozen=True)
class FrameRef:
    record_id: str
    segment_id: str
    boundary_index: int

    def __post_init__(self):
        require(identifier(self.record_id) and identifier(self.segment_id)
                and type(self.boundary_index) is int and self.boundary_index > 0,
                'invalid frame reference')

    def as_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class Frame:
    ref: FrameRef
    branch_id: str
    tick: int
    phase: str
    op: str
    params: dict
    state: dict
    events: tuple
    missing_events: tuple = ()


@dataclass(frozen=True)
class Transition:
    segment_id: str
    branch_id: str
    before: FrameRef | None
    after: FrameRef
    op: str
    params: dict
    executed_ticks: int
    outcome: str
    receipt: dict
    sha256: str


@dataclass(frozen=True)
class Difference:
    left: FrameRef | None
    right: FrameRef | None
    reason: str


@dataclass(frozen=True)
class Comparison:
    action: Difference | None
    state: Difference | None
