from collections import defaultdict
from heapq import heappop, heappush

from ..schema import key
from ..schema import number
from .contracts import applicable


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


def evaluate_transfers(frame, edges):
    edges = applicable(frame, edges)
    if not edges:
        for ref in tuple(frame.rentable_bins):
            frame.reject(ref, 'depot_out_of_range')
        return
    origin = key(frame.demand.packing_details.get('pickup_depot', edges[0].values['origin']), 'pickup_depot')
    reachable = shortest(origin, edges, min(edge.values['cap'] for edge in edges))
    for reference, option in list(frame.rentable_bins.items()):
        path = reachable.get(option.packing_details.get('depot'))
        if path is None:
            frame.reject(reference, 'depot_out_of_range')
            continue
        distance, edges = path
        frame.rentable_bins[reference] = option.vote('warehouse_transfer', 1 / (1 + distance),
                                                transfer_cost=distance, transfer_path=list(edges))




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
