from itertools import permutations

from ..schema import ContractError, boolean, number
from ..schema import number
from .contracts import applicable


def read_dimensions(value, label):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ContractError('invalid_dimensions', label)
    return tuple(number(item, label, .1, 2000) for item in value)


def packing_positions(piece, cavity, padding, rotates):
    options = sorted(set(permutations(piece))) if rotates else [piece]
    for placement in options:
        clearances = tuple(inside - edge - 2 * padding for inside, edge in zip(cavity, placement))
        yield placement, clearances


def evaluate_cavity(frame, policies):
    crate_quotes = applicable(frame, policies)
    if not crate_quotes:
        return
    spec = crate_quotes[0]
    cargo = read_dimensions(frame.demand.packing_details.get('sculpture_cm'), 'sculpture_cm')
    upright = boolean(frame.demand.packing_details.get('fixed_upright', False), 'fixed_upright')
    rotates = spec.values['rotates'] and not upright
    for ref, crate in list(frame.rentable_bins.items()):
        inner = crate.packing_details.get('inside_cm')
        if inner is None:
            frame.reject(ref, 'crate_dimensions_missing')
            continue
        arrangements = list(packing_positions(cargo, inner, spec.values['padding'], rotates))
        arrangement, slack = max(arrangements, key=lambda pair: (min(pair[1]), -sum(pair[1]), pair[0]))
        if min(slack) < spec.values['minimum']:
            frame.reject(ref, 'packing_collision')
            continue
        empty = sum(slack) / sum(inner)
        frame.rentable_bins[ref] = crate.vote('cavity_slack', spec.weight * (1 - empty),
                                         packing={'orientation': arrangement, 'clearance_cm': slack})




def check_deflection(record, maximum):
    measured = record.packing_details.get('deflection')
    if measured is None:
        return None
    maximum = number(maximum, 'allowed_deflection', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (3.0 + clearance)
    return 0.31 * ratio, {'units': 'mm', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_payload_kg(record, minimum):
    measured = record.packing_details.get('payload_kg')
    if measured is None:
        return None
    minimum = number(minimum, 'sculpture_weight', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (35.0 + clearance)
    return 0.4 * ratio, {'units': 'kg', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_wall_density(record, target):
    measured = record.packing_details.get('wall_density')
    if measured is None:
        return None
    target = number(target, 'shipping_density', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 15.0:
        return None
    ratio = 1 - gap / 15.0
    return 0.25 * ratio, {'units': 'kg/m3', 'observed': measured,
                               'request': target, 'constraint': 'near'}



def check_internal_anchor(record, minimum):
    measured = record.packing_details.get('internal_anchor')
    if measured is None:
        return None
    minimum = number(minimum, 'min_anchor_count', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (3.0 + clearance)
    return 0.26 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}


def operational_constraints(frame):
    checks = (
        ('allowed_deflection', check_deflection, 'deflection'),
        ('sculpture_weight', check_payload_kg, 'payload_kg'),
        ('shipping_density', check_wall_density, 'wall_density'),
        ('min_anchor_count', check_internal_anchor, 'internal_anchor'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'cavity_fit'}
            credibility.append(weight)
        else:
            frame.rentable_bins[ref] = entry.vote('cavity_fit_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_cavity(frame, policies)
