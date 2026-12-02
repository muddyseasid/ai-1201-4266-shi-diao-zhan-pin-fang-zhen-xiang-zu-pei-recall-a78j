from collections import Counter, defaultdict
from math import log1p
import re

from ..schema import PackingOption, active, instant, number, phrase, terms

class Shelf:
    def __init__(self, listings):
        self.listings = tuple(listings)

    def lexical(self, frame, eligible):
        wanted = tuple(dict.fromkeys(frame.packing_terms))
        keys = set(wanted)
        phrase_tokens = tuple(terms(frame.demand.query))
        for ref, listing in eligible.items():
            if frame.indexed is not None and ref not in frame.indexed:
                continue
            description = listing.token_weights()
            active = keys & description.keys()
            if not active:
                continue
            text_chain = tuple(terms(listing.label+' '+listing.field))
            passages = {pair for pair in zip(text_chain,text_chain[1:])}
            aligned = sum(pair in passages for pair in zip(phrase_tokens,phrase_tokens[1:]))
            weights = {word:description[word] / (1 + wanted.index(word)/9) for word in active}
            strength = sum(weights.values()) / (1 + max(0,len(wanted)-len(active))/4)
            tie_breaker = .15*listing.quality / (1 + len(text_chain)/55)
            yield listing, strength + min(1., aligned / 4) + tie_breaker, weights


def lexical_candidates(frame, rows):
    shelf = Shelf(rows)
    visible = {}
    for row in shelf.listings:
        if row.ref in frame.withdrawn or not active(row, frame.demand.at):
            continue
        if permitted(frame, row):
            visible[row.ref] = row
    scores = list(shelf.lexical(frame, visible))
    for row, weight, hits in scores:
        packing_details = row.packing_details | {'starts': row.starts, 'ends': row.ends, 'field': row.field,
                             'keywords': row.keywords, 'matched': sorted(hits)}
        frame.rentable_bins[row.ref] = PackingOption(row.ref, row.label, row.group, packing_details).vote('lexical', weight)
    augment(frame, visible)
    operational_constraints(frame)


def permitted(frame, row):
    return True
RRF_OFFSET = 12
LEXICAL_WEIGHT = 0.95
DOMAIN_WEIGHT = 0.9
DOMAIN_LABEL = 'depot_routes'

def domain_lane(frame, inventory):
    choices = frame.internal.get('route_choices') or {}
    paths = frame.internal.get('route_distance', {})
    offered = frame.demand.packing_details.get('sculpture_cm', [])
    # CrateRequest.parse 会把尺寸规范化为 tuple；这里同时接受 list/tuple。
    if not isinstance(offered, (list, tuple)) or len(offered) != 3 or \
            any(type(value) not in (int, float) or isinstance(value, bool) for value in offered):
        return ()
    fitted = []
    for row in inventory.values():
        depot = row.packing_details.get('depot')
        choice = choices.get(depot)
        if choice is not None:
            # 召回通道按运距排序；交接风险在 depot_routes 打分与签发排序中折算。
            distance = choice.distance
        elif depot in paths:
            distance = paths[depot][0]
        else:
            # 运距预算内没有合法路线（含停用路段导致不可达）的仓点不进独立召回。
            continue
        walls = row.packing_details.get('inside_cm', ())
        if not all(edge <= wall for edge, wall in zip(sorted(offered), sorted(walls))):
            continue
        fitted.append((1 / (1 + distance), row.ref))
    return ordered(fitted)


def ordered(scored):
    above_zero = (pair for pair in scored if pair[0] > 0)
    return tuple(ref for _, ref in sorted(above_zero, key=lambda pair: (-pair[0], pair[1]))[:120])


def reciprocal(lanes):
    sums = defaultdict(float)
    for weight, ranking in lanes:
        for position, ref in enumerate(dict.fromkeys(ranking), 1):
            sums[ref] += weight / (RRF_OFFSET + position)
    return dict(sums)


def augment(frame, visible):
    rank_based = tuple(item.ref for item in frame.ordered())
    policy_based = domain_lane(frame, visible)
    fused = reciprocal(((LEXICAL_WEIGHT, rank_based), (DOMAIN_WEIGHT, policy_based)))
    for ref, normal in fused.items():
        previous = frame.rentable_bins.get(ref)
        listing = visible[ref]
        if previous is None:
            packing_details = listing.packing_details | {'starts': listing.starts, 'ends': listing.ends, 'field': listing.field,
                                     'keywords': listing.keywords, 'matched': []}
        else:
            packing_details = previous.packing_details
        methods = tuple(method for method, ordering in (('term', rank_based), (DOMAIN_LABEL, policy_based)) if ref in ordering)
        frame.rentable_bins[ref] = PackingOption(ref, listing.label, listing.group, packing_details | {'recall': methods}).vote('rank_fusion', normal * RRF_OFFSET)
    frame.loading_trace['recall'] = {'terms': len(rank_based), DOMAIN_LABEL: len(policy_based)}


def check_available_crates(record, minimum):
    measured = record.packing_details.get('available_crates')
    if measured is None:
        return None
    minimum = number(minimum, 'required_crates', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (3.0 + clearance)
    return 0.31 * ratio, {'units': '件', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_rack_width(record, target):
    measured = record.packing_details.get('rack_width')
    if measured is None:
        return None
    target = number(target, 'target_rack_width', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 27.0:
        return None
    ratio = 1 - gap / 27.0
    return 0.33 * ratio, {'units': 'cm', 'observed': measured,
                               'request': target, 'constraint': 'near'}



def check_depot_fee(record, maximum):
    measured = record.packing_details.get('depot_fee')
    if measured is None:
        return None
    maximum = number(maximum, 'rental_ceiling', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (22.0 + clearance)
    return 0.34 * ratio, {'units': '元', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('required_crates', check_available_crates, 'available_crates'),
        ('target_rack_width', check_rack_width, 'rack_width'),
        ('rental_ceiling', check_depot_fee, 'depot_fee'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'crate_stock'}
            credibility.append(weight)
        else:
            frame.rentable_bins[ref] = entry.vote('crate_stock_measurements', sum(credibility), criteria=explanations)
