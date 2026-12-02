import json
from pathlib import Path
from unittest import TestCase

from cratefit.schema import CrateRequest, PackingOption, LoadReview
from cratefit.depot_routes import service
from cratefit.depot_routes import transitions as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'vibration_crates.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['depot_routes']
BASE_FACTS = ('pickup_depot', 'sculpture_cm', 'handling_mode')
CLOCK = DATA['demand']['at']


def incoming(at=CLOCK, **packing_details):
    request = DATA['demand'] | {'at': at, 'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                                    if name in BASE_FACTS} | packing_details}
    return LoadReview(CrateRequest.parse(request))



def ready(values, **request):
    frame = incoming(**request)
    frame.rentable_bins['option'] = PackingOption('option','candidate','north',values)
    return frame


class TestBusinessRules(TestCase):
    def test_reject_duplicate_references(self):
        # TRAP-14: same sheet has two competing updates for a single business key.
        updates = [ROWS[0], ROWS[0]]
        stored, denied = service.apply_patch([], updates, 1)
        self.assertEqual(stored, [])
        self.assertEqual([row['code'] for row in denied], ['duplicate_patch_key'] * 2)

    def test_all_supplied_rows_round_trip(self):
        stored, denied = service.apply_patch([], ROWS, 1)
        self.assertEqual(denied, [])
        self.assertEqual(len(stored), len(ROWS))
        actual = [type(row['ref']) for row in stored]
        self.assertEqual(actual, [str] * len(ROWS))

    def test_tombstone_writes_one_record(self):
        stored, _ = service.apply_patch([], ROWS, 1)
        after, denied = service.apply_patch(stored, [{'ref': ROWS[0]['ref'], 'delete': True}], 2)
        self.assertEqual(denied, [])
        self.assertEqual(len(after), len(stored) - 1)
        self.assertNotIn(ROWS[0]['ref'], {row['ref'] for row in after})


    def test_prefers_shorter_pipeline(self):
        row = ROWS[0]
        current = ready({'depot': row['target']}, **{'pickup_depot': row['origin']})
        service.evaluate(current, ROWS)
        self.assertEqual(current.rentable_bins['option'].packing_details['transfer_cost'], row['cost'])
        self.assertEqual(current.rentable_bins['option'].packing_details['transfer_path'], [row['ref']])

    def test_rejects_disconnected_destination(self):
        other = ready({'depot': 'some-other-node'})
        service.evaluate(other, ROWS)
        self.assertEqual(other.load_rejections['depot_out_of_range'], 1)

    def test_transfer_cycle(self):
        # TRAP-20: a reachable back edge cannot endlessly expand the route.
        from cratefit.depot_routes.contracts import CrateTransfer
        row = ROWS[0]
        back = dict(row, ref='reverse-corridor', origin=row['target'], target=row['origin'])
        known = engine.shortest(row['origin'], [CrateTransfer.parse(row), CrateTransfer.parse(back)], row['cap'])
        self.assertEqual(known[row['origin']], (0, ()))
        self.assertEqual(known[row['target']][0], row['cost'])
