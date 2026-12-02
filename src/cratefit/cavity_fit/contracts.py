from dataclasses import dataclass

from ..schema import ContractError, active, boolean, choices, instant, integer, key, number, phrase, strings, temporal, text


@dataclass(frozen=True, slots=True)
class PackingClearance:
    ref: str
    lane: str
    weight: float
    starts: int
    ends: int | None
    values: dict

    @classmethod
    def parse(cls, row):
        unknown = row.keys() - {'ref', 'lane', 'weight', 'starts', 'ends'} - FIELDS.keys()
        if unknown:
            raise ContractError('unknown_policy_field', min(unknown))
        values = {field: check(row[field], field) for field, check in FIELDS.items() if field in row}
        for missing in sorted(REQUIRED - values.keys()):
            raise ContractError('missing_policy_field', missing)
        begin, end = temporal(row)
        return cls(key(row.get('ref'), 'ref'), key(row.get('lane', 'global'), 'lane'),
                   number(row.get('weight', 1), 'weight', -10, 10), begin, end, values)

    def dump(self):
        return dict(ref=self.ref, lane=self.lane, weight=self.weight, starts=self.starts, ends=self.ends, **self.values)


def applicable(frame, rows):
    lanes = {'global', frame.demand.scope}
    crate_quotes = [row for row in rows if active(row, frame.demand.at) and row.lane in lanes]
    return sorted(crate_quotes, key=lambda row: (row.lane != frame.demand.scope, -row.starts, row.ref))




FIELDS = {
    'padding': lambda value, name: number(value, name, 0, 1_000_000),
    'rotates': boolean,
    'minimum': lambda value, name: number(value, name, 0, 1_000_000),
}

REQUIRED = frozenset(('padding', 'rotates', 'minimum'))

def verify(row, existing):
    values = row.values
    for ref, historic_booking in existing.items():
        if ref == row.ref or historic_booking['lane'] != row.lane:
            continue
        past_end = historic_booking.get('ends')
        if (past_end is None or row.starts < past_end) and (row.ends is None or historic_booking['starts'] < row.ends):
            raise ContractError('overlapping_policy', ref)
