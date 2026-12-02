from collections import defaultdict
from dataclasses import dataclass
from heapq import heappop, heappush

from ..schema import key
from ..schema import number
from .contracts import applicable


# 交接风险折算系数：每多一次中转交接（多搬一次）等价于增加的运距（km）。
# 路程（cost 合计）与交接风险（中转次数）共同决定候选箱的路线打分与排序。
HANDOVER_PENALTY = 4.0
ROUTE_SCORE_DENOMINATOR = 1.0


@dataclass(frozen=True, slots=True)
class RouteChoice:
    """一条从取件库点到箱所在库点的确定交接路线。

    distance 为路段 cost 合计（本单运距）；edge_refs 为按顺序经过的通道规则
    引用（即打分与签发推荐单共用的那条路线）；nodes 为沿途库点序列。
    """

    origin: str
    depot: str
    distance: float
    edge_refs: tuple[str, ...]
    nodes: tuple[str, ...]

    @property
    def hops(self) -> int:
        """经过的路段数。"""
        return len(self.edge_refs)

    @property
    def handovers(self) -> int:
        """中转交接次数：直达（含箱就在取件库点）为 0，每多一段路多一次交接。"""
        return max(0, len(self.edge_refs) - 1)

    def risk_cost(self, penalty: float = HANDOVER_PENALTY) -> float:
        """兼顾运距与交接风险的广义路程（越小越优）。"""
        return float(self.distance) + penalty * self.handovers

    def signal(self, penalty: float = HANDOVER_PENALTY) -> float:
        """候选箱路线信用信号：路程越短、交接越少得分越高。"""
        return 1.0 / (ROUTE_SCORE_DENOMINATOR + self.risk_cost(penalty))

    def to_dict(self) -> dict:
        return {
            'origin': self.origin,
            'depot': self.depot,
            'distance': self.distance,
            'edge_refs': list(self.edge_refs),
            'nodes': list(self.nodes),
            'hops': self.hops,
            'handovers': self.handovers,
        }


def shortest(origin, arcs, maximum):
    connections = defaultdict(list)
    for edge in arcs:
        fields = edge.values
        connections[fields['origin']].append((fields['target'], fields['cost'], edge.ref))
    settled = {}
    pending = [(0, (), origin)]
    while pending:
        distance, hops, position = heappop(pending)
        if position in settled:
            continue
        settled[position] = (distance, hops)
        for neighbor, increment, edge in connections[position]:
            cost = distance + increment
            if neighbor not in settled and cost <= maximum:
                heappush(pending, (cost, (*hops, edge), neighbor))
    return settled


def route_budget(frame, edges):
    """本单运距预算以请求 facts.haul_distance_cap 为准；

    调用方未给预算（如模块级单测）时，沿用通道规则自身 cap 的最紧约束，
    保持既有路径搜索行为。
    """
    requested = frame.demand.packing_details.get('haul_distance_cap')
    if requested is not None:
        return float(requested)
    caps = [edge.values['cap'] for edge in edges]
    return min(caps) if caps else None


def resolve_origin(frame, edges):
    return key(frame.demand.packing_details.get('pickup_depot', edges[0].values['origin']),
               'pickup_depot')


def plan_routes(origin, edges, budget):
    """在运距预算内为每个可达库点确定唯一最短合法路线。

    环路上的回边不会无限展开（shortest 的 settled 去重，TRAP-20）；等距时
    按 (距离, 路段引用序列) 确定，保证同一查询内召回排序、候选打分与签发
    推荐单使用同一条路线。
    """
    if budget is None:
        return {}
    reachable = shortest(origin, edges, budget)
    edges_by_ref = {edge.ref: edge for edge in edges}
    choices = {}
    for depot, (distance, edge_refs) in reachable.items():
        nodes = [origin]
        for ref in edge_refs:
            edge = edges_by_ref.get(ref)
            nodes.append(edge.values['target'] if edge is not None else nodes[-1])
        choices[depot] = RouteChoice(origin=origin, depot=depot, distance=float(distance),
                                     edge_refs=tuple(edge_refs), nodes=tuple(nodes))
    return choices


def prepare_plan(frame, candidates):
    """租配入口在词语召回前调用：按当前生效通道规则与本单预算规划唯一路线。"""
    edges = applicable(frame, candidates)
    frame.internal['route_edges'] = edges
    if not edges:
        frame.internal['route_origin'] = None
        frame.internal['route_budget'] = None
        frame.internal['route_choices'] = {}
        frame.internal['route_distance'] = {}
        frame.loading_trace['route_dispatch'] = {'origin': None, 'budget': None, 'channels': 0,
                                                'routes': {}}
        return {}
    origin = resolve_origin(frame, edges)
    budget = route_budget(frame, edges)
    choices = plan_routes(origin, edges, budget)
    frame.internal['route_origin'] = origin
    frame.internal['route_budget'] = budget
    frame.internal['route_choices'] = choices
    # 保留 shortest 的 (distance, edge_refs) 形状，供仓点独立召回通道使用。
    frame.internal['route_distance'] = {
        depot: (choice.distance, choice.edge_refs) for depot, choice in choices.items()}
    frame.loading_trace['route_dispatch'] = {
        'origin': origin,
        'budget': budget,
        'channels': len(edges),
        'routes': {depot: choice.to_dict() for depot, choice in sorted(choices.items())},
    }
    return choices


def evaluate_transfers(frame, edges):
    edges = applicable(frame, edges)
    if not edges:
        for ref in tuple(frame.rentable_bins):
            frame.reject(ref, 'depot_out_of_range')
        frame.internal.setdefault('route_choices', {})
        frame.internal.setdefault('route_distance', {})
        return
    origin = resolve_origin(frame, edges)
    budget = route_budget(frame, edges)
    choices = frame.internal.get('route_choices')
    if not isinstance(choices, dict) or frame.internal.get('route_origin') != origin \
            or frame.internal.get('route_budget') != budget:
        # 模块级直接 evaluate（未经 prepare_plan）时就地规划，仍保证单一事实来源。
        choices = plan_routes(origin, edges, budget)
        frame.internal['route_choices'] = choices
        frame.internal['route_distance'] = {
            depot: (choice.distance, choice.edge_refs) for depot, choice in choices.items()}
    for reference, option in list(frame.rentable_bins.items()):
        depot = option.packing_details.get('depot')
        choice = choices.get(depot) if depot is not None else None
        if choice is None:
            # 通道停用或本单运距预算内找不到合法交接路线：该箱直接淘汰。
            frame.reject(reference, 'depot_out_of_range')
            continue
        frame.rentable_bins[reference] = option.vote(
            'warehouse_transfer', choice.signal(),
            transfer_cost=choice.distance,
            transfer_path=list(choice.edge_refs),
            transfer_hops=choice.hops,
            transfer_handovers=choice.handovers,
            handover_route=choice.to_dict())


def check_depot_distance(record, maximum):
    measured = record.packing_details.get('depot_distance')
    if measured is None:
        return None
    maximum = number(maximum, 'haul_distance_cap', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (16.0 + clearance)
    return 0.31 * ratio, {'units': 'km', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_dock_height(record, target):
    measured = record.packing_details.get('dock_height')
    if measured is None:
        return None
    target = number(target, 'vehicle_dock_height', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 18.0:
        return None
    ratio = 1 - gap / 18.0
    return 0.37 * ratio, {'units': 'cm', 'observed': measured,
                               'request': target, 'constraint': 'near'}



def check_dock_access(record, minimum):
    measured = record.packing_details.get('dock_access')
    if measured is None:
        return None
    minimum = number(minimum, 'min_dock_width', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (32.0 + clearance)
    return 0.27 * ratio, {'units': 'cm', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_stack_movements(record, maximum):
    measured = record.packing_details.get('stack_movements')
    if measured is None:
        return None
    maximum = number(maximum, 'max_stack_moves', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (3.0 + clearance)
    return 0.24 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('haul_distance_cap', check_depot_distance, 'depot_distance'),
        ('vehicle_dock_height', check_dock_height, 'dock_height'),
        ('min_dock_width', check_dock_access, 'dock_access'),
        ('max_stack_moves', check_stack_movements, 'stack_movements'),
    )
    filtered = [(field, evaluator, metric, frame.demand.packing_details[field]) for field, evaluator, metric in checks
                if field in frame.demand.packing_details]
    if not filtered:
        return
    for ref, entry in list(frame.rentable_bins.items()):
        explanations = dict(entry.packing_details.get('criteria', {}))
        credibility = []
        for field, verify, metric, value in filtered:
            admissible = verify(entry, value)
            if admissible is None:
                frame.reject(ref, metric + '_constraint')
                break
            weight, proof = admissible
            explanations[field] = proof | {'field': metric, 'stage': 'depot_routes'}
            credibility.append(weight)
        else:
            frame.rentable_bins[ref] = entry.vote('depot_routes_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_transfers(frame, policies)
