from ..schema import phrase, strings, text
from ..schema import number
from .contracts import applicable


def evaluate_eligibility(frame, policies):
    settings = applicable(frame, policies)
    if not settings:
        return
    crate_quotes = settings[0]
    for reference, entry in list(frame.rentable_bins.items()):
        offered = set(crate_quotes.values['offers'])
        defaults = crate_quotes.values['requires']
        requested = frame.demand.packing_details.get('handling_mode', defaults)
        if isinstance(requested, str):
            requested = (requested,)
        needed = set(strings(requested, 'handling_mode', lambda value, name: phrase(text(value, name))))
        supported = set(entry.packing_details.get('handling', ())) & offered
        absent = sorted(needed - supported)
        if absent:
            if supported or not crate_quotes.values['unknown']:
                frame.reject(reference, 'unsafe_handling')
                continue
            frame.load_rejections['unverified_capability'] += 1
        points = len(needed & supported) / max(1, len(needed))
        frame.rentable_bins[reference] = entry.vote('handling_match', points * crate_quotes.weight,
                                              eligibility=sorted(needed & supported))




def check_tilt_margin(record, minimum):
    measured = record.packing_details.get('tilt_margin')
    if measured is None:
        return None
    minimum = number(minimum, 'minimum_tilt_margin', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (8.0 + clearance)
    return 0.32 * ratio, {'units': 'deg', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_forklift_opening(record, minimum):
    measured = record.packing_details.get('forklift_opening')
    if measured is None:
        return None
    minimum = number(minimum, 'min_forklift_opening', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (23.0 + clearance)
    return 0.32 * ratio, {'units': 'cm', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_crew_required(record, maximum):
    measured = record.packing_details.get('crew_required')
    if measured is None:
        return None
    maximum = number(maximum, 'max_available_crew', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (2.0 + clearance)
    return 0.28 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_lift_rating(record, minimum):
    measured = record.packing_details.get('lift_rating')
    if measured is None:
        return None
    minimum = number(minimum, 'min_lift_rating', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (35.0 + clearance)
    return 0.33 * ratio, {'units': 'kg', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}


def operational_constraints(frame):
    checks = (
        ('minimum_tilt_margin', check_tilt_margin, 'tilt_margin'),
        ('min_forklift_opening', check_forklift_opening, 'forklift_opening'),
        ('max_available_crew', check_crew_required, 'crew_required'),
        ('min_lift_rating', check_lift_rating, 'lift_rating'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'handling_flags'}
            credibility.append(weight)
        else:
            frame.rentable_bins[ref] = entry.vote('handling_flags_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_eligibility(frame, policies)
