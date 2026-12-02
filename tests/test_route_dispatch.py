"""布展调度：租配入口的跨仓防震箱交接路线召回与签发一致性回归。

覆盖任务描述的五条业务规则：
1. fit-crate 推荐单携带交接路线；
2. 箱型排序兼顾运距与交接风险（近路多一次交接 vs 直达多占运距）；
3. 通道规则更新停用路段后路线失效，仍有路可走的箱即使不命中查词也能从仓点召回；
4. 本单运距预算内找不到路线的箱直接淘汰；
5. 签发推荐单的交接路线与候选打分使用的路线完全一致。
"""

import json
import tempfile
from pathlib import Path
from unittest import TestCase

from cratefit.desk import CrateDesk
from cratefit.depot_routes import service as route_service
from cratefit.depot_routes import transitions as engine
from cratefit.depot_routes.contracts import CrateTransfer
from cratefit.schema import CrateRequest, LoadReview, PackingOption

DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'vibration_crates.json').read_text(encoding='utf-8'))
SAMPLE_ROUTES = DATA['seed']['operations']['depot_routes']
CLOCK = DATA['demand']['at']


def release(command, expected, operations):
    return {'command': command, 'expected': expected, 'reason': 'route-dispatch-regression',
            'operations': operations}


def stock_row(ref, depot, *, label='跨仓防震箱', field='搬运台账备注', keywords=('aux-routing',),
               group='south', quality=0.9, inside=(60.0, 60.0, 60.0), available=3.0,
               depot_distance=20.0):
    row = {
        'ref': ref, 'label': label, 'group': group, 'field': field, 'keywords': list(keywords),
        'location_code': 'loc-' + ref, 'starts': 0, 'ends': None, 'quality': quality,
        'depot': depot, 'inside_cm': list(inside), 'handling': ['upright'],
        'available_crates': available, 'rack_width': 70.0, 'depot_fee': 30.0,
        'dock_height': 80.0, 'dock_access': 120.0, 'stack_movements': 3.0, 'deflection': 2.0,
        'payload_kg': 80.0, 'wall_density': 40.0, 'internal_anchor': 4.0, 'tilt_margin': 12.0,
        'forklift_opening': 60.0, 'crew_required': 2.0, 'lift_rating': 60.0, 'check_cycle': 12.0,
        'damping_index': 6.0, 'repair_wait': 3.0, 'shock_count': 0.0,
    }
    if depot_distance is not None:
        row['depot_distance'] = depot_distance
    return row


def route_row(ref, origin, target, cost, cap=100, *, starts=0, ends=None):
    return {'ref': ref, 'starts': starts, 'ends': ends, 'origin': origin, 'target': target,
            'cost': cost, 'cap': cap}


def request(at=1000, **facts_overrides):
    facts = {'pickup_depot': 'O', 'sculpture_cm': [50.0, 50.0, 50.0],
             'handling_mode': 'upright', 'required_crates': 1.0,
             'haul_distance_cap': 100.0, 'sculpture_weight': 50.0}
    facts.update(facts_overrides)
    return {'query': '石雕 防震箱 竖放', 'at': at, 'actor': 'operator', 'scope': 'desk',
            'limit': 5, 'facts': facts}


class RouteDispatchEndToEnd(TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.desk = CrateDesk(Path(root.name) / 'route.sqlite3')

    def publish_scenario(self, stocks, routes, *, group_cap=10, min_score=-10):
        quote = [{'ref': 'quote-main', 'group_cap': group_cap, 'min_score': min_score, 'starts': 0}]
        self.desk.publish(release('seed-' + str(len(routes)), 0,
                                  {'crate_stock': stocks, 'depot_routes': routes, 'crate_quote': quote}))

    def test_recommendation_carries_the_same_route_used_for_scoring(self):
        routes = [route_row('direct-ox', 'O', 'X', 10)]
        self.publish_scenario([stock_row('box-x', 'X')], routes)
        out = self.desk.lookup(request())
        self.assertEqual([r['ref'] for r in out['result']], ['box-x'])
        result = out['result'][0]
        dispatch = out['context']['route_dispatch']['routes']
        # 推荐单携带结构化交接路线与扁平路段引用。
        self.assertEqual(result['transfer_path'], ['direct-ox'])
        self.assertEqual(result['transfer_cost'], 10.0)
        self.assertEqual(result['transfer_handovers'], 0)
        self.assertEqual(result['handover_route'], dispatch['X'])
        self.assertEqual(result['rentable_crate']['handover_route'], dispatch['X'])
        # 签发路线必须与仓点计划（召回/打分共用）逐条一致。
        self.assertEqual(result['handover_route']['edge_refs'], ['direct-ox'])
        self.assertAlmostEqual(result['signals']['warehouse_transfer'],
                               engine.RouteChoice('O', 'X', 10.0, ('direct-ox',), ('O', 'X')).signal())

    def test_closed_segment_invalidates_route_but_alternative_recalls_unmatched_crate(self):
        routes_v1 = [
            route_row('direct-ox', 'O', 'X', 10),
            route_row('via-om', 'O', 'M', 6),
            route_row('via-mx', 'M', 'X', 6),
            route_row('only-oy', 'O', 'Y', 8),
        ]
        # box-x / box-y 的文本均不命中查询词，只能走仓点独立召回。
        stocks = [stock_row('box-x', 'X', label='路由辅助周转箱', field='auxiliary routing note'),
                  stock_row('box-y', 'Y', label='码头待运木箱', field='dock scheduling note')]
        self.publish_scenario(stocks, routes_v1)

        first = self.desk.lookup(request())
        first_by_ref = {r['ref']: r for r in first['result']}
        self.assertEqual(set(first_by_ref), {'box-x', 'box-y'})
        self.assertEqual(first_by_ref['box-x']['transfer_path'], ['direct-ox'])
        self.assertEqual(first['context']['recall']['depot_routes'], 2)
        self.assertEqual(first['context']['recall']['terms'], 0)

        # 通道规则更新：direct-ox 所在路段窗口关闭，经它的路线失效。
        closed = [route_row('direct-ox', 'O', 'X', 10, starts=0, ends=500)]
        self.desk.publish(release('close-direct', 1, {'depot_routes': closed}))
        second = self.desk.lookup(request())
        second_by_ref = {r['ref']: r for r in second['result']}
        self.assertEqual(set(second_by_ref), {'box-x', 'box-y'})
        # box-x 改走仍有效的近路（多一次中转交接），且仍因仓点召回而出单。
        self.assertEqual(second_by_ref['box-x']['transfer_path'], ['via-om', 'via-mx'])
        self.assertEqual(second_by_ref['box-x']['transfer_handovers'], 1)
        self.assertEqual(second_by_ref['box-x']['transfer_cost'], 12.0)
        self.assertEqual(second_by_ref['box-x']['handover_route'],
                         second['context']['route_dispatch']['routes']['X'])
        # box-y 的唯一通道未受影响。
        self.assertEqual(second_by_ref['box-y']['transfer_path'], ['only-oy'])
        # 停用路段与已不可达库点不再进入路线计划。
        self.assertNotIn('direct-ox', [e for route in second['context']['route_dispatch']['routes'].values()
                                       for e in route['edge_refs']])

        # 再停用 box-y 的唯一路段：文本不命中的箱直接不再被召回/出单。
        self.desk.publish(release('close-only-y', 2,
                                   {'depot_routes': [{'ref': 'only-oy', 'delete': True}]}))
        third = self.desk.lookup(request())
        self.assertEqual([r['ref'] for r in third['result']], ['box-x'])
        self.assertEqual(third['context']['recall']['depot_routes'], 1)

    def test_budget_without_route_eliminates_crate(self):
        routes = [route_row('long-ox', 'O', 'X', 30, cap=100)]
        # 标题/原文命中查询词，保证候选先经词语通道进入候选集。
        stocks = [stock_row('lex-x', 'X', label='石雕防震箱竖放',
                            field='石雕 防震箱 竖放。', keywords=['石雕', '防震箱', '竖放'])]
        self.publish_scenario(stocks, routes)

        within = self.desk.lookup(request(haul_distance_cap=30.0))
        self.assertEqual([r['ref'] for r in within['result']], ['lex-x'])
        self.assertEqual(within['result'][0]['transfer_cost'], 30.0)

        over = self.desk.lookup(request(haul_distance_cap=20.0))
        self.assertEqual(over['result'], [])
        self.assertEqual(over['reasons']['depot_out_of_range'], 1)
        self.assertNotIn('X', over['context']['route_dispatch']['routes'])

    def test_ranking_balances_distance_and_handover_risk(self):
        # 同一组、group_cap=1：近路 d=12 但多一次交接（广义路程 16）；
        # 直达 d=15 无交接（广义路程 15），排序应优先直达箱。
        routes = [route_row('via-om', 'O', 'M', 6), route_row('via-ma', 'M', 'A', 6),
                  route_row('direct-ob', 'O', 'B', 15)]
        stocks = [stock_row('box-transfer', 'A', group='south'),
                  stock_row('box-direct', 'B', group='south')]
        # 两个箱同组，quote 每版只放行 1 个。
        self.publish_scenario(stocks, routes, group_cap=1)
        out = self.desk.lookup(request())
        self.assertEqual([r['ref'] for r in out['result']], ['box-direct'])
        self.assertEqual(out['reasons']['publication_group_limit'], 1)

        # 放宽组限额后两条路线都签发，且各自携带打分所用路线。
        self.desk.publish(release('widen-cap', 1,
                                  {'crate_quote': [{'ref': 'quote-main', 'group_cap': 10,
                                                    'min_score': -10, 'starts': 0}]}))
        both = self.desk.lookup(request())
        by_ref = {r['ref']: r for r in both['result']}
        self.assertEqual(by_ref['box-transfer']['transfer_path'], ['via-om', 'via-ma'])
        self.assertEqual(by_ref['box-transfer']['transfer_handovers'], 1)
        self.assertEqual(by_ref['box-direct']['transfer_path'], ['direct-ob'])


class SampleScenarioRegression(TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.desk = CrateDesk(Path(root.name) / 'sample.sqlite3')
        self.desk.publish(DATA['seed'])

    def test_seed_demand_recalls_unmatched_crate_via_depot_and_attaches_routes(self):
        out = self.desk.lookup(DATA['demand'])
        by_ref = {r['ref']: r for r in out['result']}
        # replacement-b 的标题/关键词不命中查词，仅靠仓点路线召回。
        self.assertIn('replacement-b', by_ref)
        self.assertEqual(by_ref['replacement-b']['recall'], ('depot_routes',))
        self.assertEqual(by_ref['replacement-b']['transfer_path'], ['desk-policy'])
        self.assertEqual(by_ref['replacement-b']['handover_route'],
                         out['context']['route_dispatch']['routes']['depot-b'])
        # replacement-a 就在取件库点 gallery-east：零路段交接路线。
        self.assertEqual(by_ref['replacement-a']['transfer_path'], [])
        self.assertEqual(by_ref['replacement-a']['handover_route']['distance'], 0.0)
        # 到期停用的 obsolete-turn（[starts, ends)，at=20000 已失效）不参与规划。
        self.assertNotIn('depot-b-retired', out['context']['route_dispatch']['routes'])
        branch = out['context']['route_dispatch']['routes']['depot-b-branch']
        self.assertEqual(branch['edge_refs'], ['desk-policy', 'branch-via'])
        self.assertEqual(branch['handovers'], 1)
        # 所有签发单的路线都与计划一致。
        for result in out['result']:
            depot = result['rentable_crate']['handoff_depot']
            self.assertEqual(result['handover_route'], out['context']['route_dispatch']['routes'][depot])

    def test_incremental_release_keeps_route_recall_for_still_reachable_crate(self):
        self.desk.publish(DATA['change'])
        degraded = self.desk.lookup(DATA['degraded'])
        self.assertEqual([r['ref'] for r in degraded['result']], ['replacement-b'])
        self.assertEqual(degraded['result'][0]['transfer_path'], ['desk-policy'])
        self.assertEqual(degraded['context']['decision'], 'fit-crate_ready')


class RouteEngineUnit(TestCase):
    def test_request_budget_overrides_edge_caps_and_boundary_is_inclusive(self):
        frame = LoadReview(CrateRequest.parse(request(at=CLOCK, pickup_depot='gallery-east', haul_distance_cap=12.0)))
        rows = [CrateTransfer.parse(row) for row in SAMPLE_ROUTES]
        frame.rentable_bins['option'] = PackingOption('option', 'candidate', 'north',
                                                      {'depot': 'depot-b'})
        engine.evaluate_transfers(frame, rows)
        choice = frame.rentable_bins['option'].packing_details
        self.assertEqual(choice['transfer_cost'], 12.0)
        self.assertEqual(choice['transfer_path'], ['desk-policy'])

        tight = LoadReview(CrateRequest.parse(request(at=CLOCK, pickup_depot='gallery-east', haul_distance_cap=11.0)))
        tight.rentable_bins['option'] = PackingOption('option', 'candidate', 'north',
                                                       {'depot': 'depot-b'})
        engine.evaluate_transfers(tight, [CrateTransfer.parse(row) for row in SAMPLE_ROUTES])
        self.assertEqual(tight.load_rejections['depot_out_of_range'], 1)
        self.assertNotIn('option', tight.rentable_bins)

    def test_service_evaluate_rejects_when_route_exceeds_request_budget(self):
        # 选项带一个可通过静态运距测量的 depot_distance，隔离路线预算闸门。
        frame = LoadReview(CrateRequest.parse(request(at=CLOCK, pickup_depot='gallery-east', haul_distance_cap=5.0)))
        frame.rentable_bins['option'] = PackingOption('option', 'candidate', 'north',
                                                      {'depot': 'depot-b', 'depot_distance': 0.0})
        route_service.evaluate(frame, SAMPLE_ROUTES)
        self.assertEqual(frame.load_rejections['depot_out_of_range'], 1)
        self.assertNotIn('option', frame.rentable_bins)

    def test_route_choice_balances_distance_and_handovers(self):
        direct = engine.RouteChoice('O', 'B', 15.0, ('direct-ob',), ('O', 'B'))
        via = engine.RouteChoice('O', 'A', 12.0, ('via-om', 'via-ma'), ('O', 'M', 'A'))
        self.assertEqual(direct.handovers, 0)
        self.assertEqual(via.handovers, 1)
        self.assertLess(direct.risk_cost(), via.risk_cost())  # 15 < 12 + 4
        self.assertGreater(direct.signal(), via.signal())
