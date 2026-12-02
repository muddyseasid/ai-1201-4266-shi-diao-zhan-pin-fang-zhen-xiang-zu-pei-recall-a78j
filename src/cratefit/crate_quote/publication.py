from collections import Counter, defaultdict
from heapq import heappop, heappush
from .contracts import outlet
from ..depot_routes.transitions import HANDOVER_PENALTY

def select_representatives(frame, versions):
    proof = outlet(frame, versions)
    cap = Counter()
    results = []
    ready = sorted(frame.rentable_bins.values(),key=lambda row: operational_priority(row,frame))
    preferred = proof.fields.get('mandatory_group')
    if preferred:
        ready.sort(key=lambda row:row.group!=preferred)
    for candidate in ready:
        if len(results)>=frame.demand.limit:
            break
        if candidate.score < proof.min_score:
            frame.reject(candidate.ref,'below_evidence_floor')
        elif cap[candidate.group]>=proof.group_cap:
            frame.reject(candidate.ref,'publication_group_limit')
        else:
            proposal = result_record(candidate,frame)
            if not validate_proof(proposal,frame):
                frame.reject(candidate.ref,'publication_evidence_missing')
                continue
            cap[candidate.group] += 1
            results.append(proposal)
    if len(results)<proof.fields.get('minimum_choices',0) or (preferred and not cap[preferred]):
        frame.load_rejections['coverage_below_publication_minimum'] += 1
    return finalize(frame, proof, results)


def operational_priority(option, frame):
    at = frame.demand.at
    request = frame.demand.packing_details
    details = option.packing_details
    clearance = min(details.get('packing', {}).get('clearance_cm', [0]))
    # 箱型排序兼顾运距与交接风险：与候选打分使用同一条交接路线的
    # distance + HANDOVER_PENALTY * handovers 广义路程。
    distance = details.get('transfer_cost', 10**5)
    handovers = details.get('transfer_handovers', 0) or 0
    route_risk = float(distance) + HANDOVER_PENALTY * int(handovers)
    return (-clearance, route_risk, -option.score, option.ref)


def finalize(frame, proof, delivered):
    frame.crate_quotes = delivered
    frame.loading_trace['decision'] = 'fit-crate_ready' if delivered else 'fit-crate_no_action'
    frame.loading_trace['publication'] = proof.ref
    attach_bundle(frame)
    publication_record(frame)


RESULT_KEYS = ('depot', 'packing', 'eligibility', 'warehouse_transfer', 'recall', 'criteria', 'source_trace',
               'transfer_cost', 'transfer_path', 'transfer_hops', 'transfer_handovers', 'handover_route')


def result_record(entry, frame):
    record = entry.deliver(RESULT_KEYS)
    route = entry.packing_details.get('handover_route')
    if route is not None:
        # handover_route 为规范字段；handoff_route 与 rentable_crate.handoff_depot
        # 的既有命名保持同一对象，便于租配入口按交接路线消费。
        record['handoff_route'] = route
    record['rentable_crate'] = {'bin': entry.ref, 'handoff_depot': entry.packing_details.get('depot'),
                                 'packing': entry.packing_details.get('packing'),
                                 'handover_route': route, 'handoff_route': route}
    return record


KNOWN_CRITERIA = ('required_crates', 'target_rack_width', 'rental_ceiling', 'haul_distance_cap', 'vehicle_dock_height', 'min_dock_width', 'max_stack_moves', 'allowed_deflection', 'sculpture_weight', 'shipping_density', 'min_anchor_count', 'minimum_tilt_margin', 'min_forklift_opening', 'max_available_crew', 'min_lift_rating', 'max_crate_check_cycle', 'minimum_damping', 'max_repair_wait', 'largest_shock_count')

def attach_bundle(frame):
    status = {'missing': [], 'applied': {}, 'active_release_profiles': len(frame.crate_revisions)}
    requested = [field for field in KNOWN_CRITERIA if field in frame.demand.packing_details]
    for field in requested:
        values = [item['criteria'][field] for item in frame.crate_quotes if field in item.get('criteria', {})]
        if not values:
            status['missing'].append(field)
            continue
        readings = [proof['observed'] for proof in values]
        status['applied'][field] = {'stage': values[0]['stage'], 'min': min(readings), 'max': max(readings),
                                    'coverage': len(values), 'units': values[0]['units']}
    if requested:
        frame.loading_trace['evidence'] = status


def validate_proof(packet, frame):
    crate = packet['rentable_crate']
    bedding = crate.get('packing')
    if bedding:
        clearance = bedding['clearance_cm']
        if any(edge < 0 for edge in clearance):
            return False
        piece = bedding['orientation']
        packet['loading_instructions'] = {'narrowest_margin_cm': min(clearance), 'orientation_cm': list(piece),
                                          'requires_second_measurement': min(clearance) < 4}
    return True


from ..schema import checksum


def publication_record(frame):
    if not frame.crate_quotes:
        return
    proof = [value['loading_instructions'] for value in frame.crate_quotes if 'loading_instructions' in value]
    origin = {name: frame.crate_revisions[name] for name in ('packing_dictionary', 'crate_stock', 'crate_hold', 'crate_quote') if name in frame.crate_revisions}
    packet = {'records': proof, 'catalogue': origin, 'scope': frame.demand.scope, 'time': frame.demand.at}
    if proof:
        frame.loading_trace['crate_quote_receipt'] = {'count': len(proof), 'digest': checksum(packet),
                                                         'versions': {key: value['version'] for key, value in origin.items()}}
