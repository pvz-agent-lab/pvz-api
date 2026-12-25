"""Branch views over the verified history. No game, server or policy is loaded."""
from copy import deepcopy
from dataclasses import replace
from itertools import zip_longest

from .model import Comparison, Difference, Frame, FrameRef
from .storage import read_index


def _frame(tr, index, row):
    return Frame(replace(tr.after, boundary_index=index), tr.branch_id, row['tick'],
                 row.get('phase', 'fight'), tr.op, tr.params.copy(), row['state'],
                 tuple(row.get('events', ())), tuple(row.get('missing_events', ())))


class Branch:
    def __init__(self, index, name):
        self._index = index
        self.branch_id = name
        branch = index.branches[name]
        self.parent, self.tip = branch.parent, branch.tip
        self.evidence = deepcopy(branch.evidence)

    def _path(self):
        path = []
        ref = self.tip
        while ref:
            segment = self._index.resolve(ref)
            path.append((segment, ref))
            ref = segment.transition.before
        return reversed(path)

    def transitions(self):
        """Clipped segments retain the original plan, digest and receipt."""
        for segment, end in self._path():
            tr = deepcopy(segment.transition)
            if end != tr.after:
                tr = replace(tr, after=end, outcome='prefix', executed_ticks=end.boundary_index)
            yield tr

    def frames(self, *, start=None):
        """Iterate in execution order, starting at the given boundary inclusively."""
        for segment, end in self._path():
            first = 1
            if start is not None:
                if (not isinstance(start, FrameRef) or start.record_id != end.record_id
                        or start.segment_id != end.segment_id or start.boundary_index > end.boundary_index):
                    continue
                first = start.boundary_index
                start = None
            for i, row in enumerate(segment.rows(), 1):
                if first <= i <= end.boundary_index:
                    yield _frame(segment.transition, i, row)
        if start is not None:
            raise ValueError(f'boundary outside branch {self.branch_id}: {start}')

    def actions(self):
        return (f for f in self.frames() if f.op.startswith('commit.'))

    def events(self):
        """Pairs of original frame references and directly recorded native events."""
        for frame in self.frames():
            for event in frame.events:
                yield frame.ref, event

    def coverage(self):
        """Declared channels. An omitted state field or missing_events marks a gap."""
        return deepcopy(self._index.header['coverage'])


class Recording:
    def __init__(self, index):
        self._index = index
        self.header = deepcopy(index.header)
        self.record_id = self.header['record_id']
        self.branch_ids = tuple(index.branches)

    @classmethod
    def open(cls, path):
        return cls(read_index(path))

    def branch(self, name):
        return Branch(self._index, name)

    def frame(self, ref):
        segment = self._index.resolve(ref)
        return _frame(segment.transition, ref.boundary_index, segment.rows()[ref.boundary_index - 1])

    def diff(self, left, right):
        """Compare ordered updates/commits and sampled states independently."""
        a, b = self.branch(left), self.branch(right)
        required = set(a.coverage()['state'])
        action = state = None
        for x, y in zip_longest(a.frames(), b.frames()):
            if x is None or y is None:
                end = Difference(x and x.ref, y and y.ref, 'end')
                return Comparison(action or end, state or end)
            if x.ref == y.ref:
                continue
            if action is None and (x.op != y.op or x.op.startswith('commit.') and x.params != y.params):
                action = Difference(x.ref, y.ref, 'different')
            if state is None:
                if not required.issubset(x.state) or not required.issubset(y.state):
                    state = Difference(x.ref, y.ref, 'gap')
                elif (x.tick, x.phase, x.state) != (y.tick, y.phase, y.state):
                    state = Difference(x.ref, y.ref, 'different')
            if action and state:
                break
        return Comparison(action, state)
