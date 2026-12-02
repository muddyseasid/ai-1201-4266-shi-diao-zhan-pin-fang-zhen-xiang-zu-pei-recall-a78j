from ..schema import number
from .contracts import applicable


def evaluate_restrictions(frame, policies):
    effective = applicable(frame, policies)
    by_target = {}
    for notice in effective:
        by_target.setdefault(notice.values['target'], []).append(notice)
    for reference, candidate in list(frame.rentable_bins.items()):
        matches = [*by_target.get(reference, ()), *by_target.get('group:' + candidate.group, ())]
        if not matches:
            continue
        decision = min(matches, key=lambda p: (p.values['mode'] != 'deny', p.lane != frame.demand.scope,
                                                 -p.starts, p.ref))
        if decision.values['mode'] == 'deny':
            frame.reject(reference, 'crate_quarantined')
            frame.loading_trace.setdefault('operational_reasons', []).append(decision.values['why'])
        else:
            frame.rentable_bins[reference] = candidate.vote('stock_released', decision.weight, release_notice=decision.ref)
    if 'operational_reasons' in frame.loading_trace:
        frame.loading_trace['operational_reasons'] = sorted(set(frame.loading_trace['operational_reasons']))




def check_check_cycle(record, maximum):
    measured = record.packing_details.get('check_cycle')
    if measured is None:
        return None
    maximum = number(maximum, 'max_crate_check_cycle', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (12.0 + clearance)
    return 0.32 * ratio, {'units': 'days', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_damping_index(record, minimum):
    measured = record.packing_details.get('damping_index')
    if measured is None:
        return None
    minimum = number(minimum, 'minimum_damping', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (4.0 + clearance)
    return 0.33 * ratio, {'units': 'grade', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_repair_wait(record, maximum):
    measured = record.packing_details.get('repair_wait')
    if measured is None:
        return None
    maximum = number(maximum, 'max_repair_wait', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (4.0 + clearance)
    return 0.33 * ratio, {'units': 'days', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_shock_count(record, maximum):
    measured = record.packing_details.get('shock_count')
    if measured is None:
        return None
    maximum = number(maximum, 'largest_shock_count', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (2.0 + clearance)
    return 0.36 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('max_crate_check_cycle', check_check_cycle, 'check_cycle'),
        ('minimum_damping', check_damping_index, 'damping_index'),
        ('max_repair_wait', check_repair_wait, 'repair_wait'),
        ('largest_shock_count', check_shock_count, 'shock_count'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'crate_hold'}
            credibility.append(weight)
        else:
            frame.rentable_bins[ref] = entry.vote('crate_hold_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_restrictions(frame, policies)
