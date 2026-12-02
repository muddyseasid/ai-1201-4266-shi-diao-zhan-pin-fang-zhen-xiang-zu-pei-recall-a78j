import json
from pathlib import Path
from unittest import TestCase

from cratefit.schema import CrateRequest, PackingOption, LoadReview
from cratefit.crate_hold import service
from cratefit.crate_hold import decisions as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'vibration_crates.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['crate_hold']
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


    def test_deny_beats_newer_or_local_allow(self):
        closed = dict(ROWS[0], ref='ban', target='option', starts=CLOCK-2, ends=None)
        active = dict(closed, ref='clear', mode='allow', lane='desk', starts=CLOCK-1)
        frame = ready({})
        service.evaluate(frame, [active, closed])
        self.assertEqual(frame.load_rejections['crate_quarantined'], 1)

    def test_expired_notice_has_no_effect(self):
        expired = dict(ROWS[0], target='option', ends=CLOCK)
        frame = ready({})
        service.evaluate(frame, [expired])
        self.assertIn('option', frame.rentable_bins)

    def test_group_wide_hold(self):
        notice = dict(ROWS[0], target='group:north', ends=None)
        frame = ready({})
        service.evaluate(frame, [notice])
        self.assertEqual(frame.loading_trace['operational_reasons'], [notice['why']])
