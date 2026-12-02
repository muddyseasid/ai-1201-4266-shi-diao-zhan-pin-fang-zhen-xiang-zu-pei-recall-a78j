import json
from pathlib import Path
from unittest import TestCase

from cratefit.schema import CrateRequest, PackingOption, LoadReview
from cratefit.cavity_fit import service
from cratefit.cavity_fit import decisions as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'vibration_crates.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['cavity_fit']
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


    def test_rotation_available_when_permitted(self):
        state = ready({'inside_cm': [34,61,54]}, **{'sculpture_cm':[49,24,44]})
        service.evaluate(state, ROWS)
        self.assertEqual(state.rentable_bins['option'].packing_details['packing']['orientation'], (24.,49.,44.))

    def test_upright_cargo_not_permuted(self):
        state = ready({'inside_cm':[34,61,54]}, **{'sculpture_cm':[49,24,44], 'fixed_upright':True})
        service.evaluate(state, ROWS)
        self.assertEqual(state.load_rejections['packing_collision'], 1)

    def test_duplicate_dimensions_only_count_once(self):
        result = list(engine.packing_positions((10,10,15), (35,35,35), 3, True))
        self.assertEqual(len(result), 3)
