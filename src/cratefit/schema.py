from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import hashlib
import json
import math
import re
import time
import unicodedata


class ContractError(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def checksum(value):
    return hashlib.sha256(encode(value).encode('utf-8')).hexdigest()


def phrase(value):
    normalized = unicodedata.normalize('NFKC', value).casefold()
    return ' '.join(normalized.split())


def terms(value):
    return tuple(dict.fromkeys(re.findall(r'[^\W_]+', phrase(value))))


def text(value, field, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ContractError('invalid_text', field)
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ContractError('invalid_text', field)
    return value.strip()


def key(value, name='key'):
    value = text(value, name, 96)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,95}', value):
        raise ContractError('invalid_key', name)
    return value


def integer(value, name, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ContractError('invalid_integer', name)
    return value


def number(value, name, lower, upper):
    if type(value) not in (float, int) or not lower <= value <= upper:
        raise ContractError('invalid_number', name)
    return float(value)


def choices(value, name, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise ContractError('invalid_choice', name)
    return value


def boolean(value, name):
    if type(value) is not bool:
        raise ContractError('invalid_boolean', name)
    return value


def strings(value, name, normalizer=text):
    if not isinstance(value, (list, tuple)) or len(value) > 32:
        raise ContractError('invalid_list', name)
    return tuple(dict.fromkeys(normalizer(item, name) for item in value))


def instant(value, name):
    return integer(value, name, 0, 32_503_680_000)


def temporal(row):
    begin = instant(row.get('starts', 0), 'starts')
    end = row.get('ends')
    if end is not None and instant(end, 'ends') <= begin:
        raise ContractError('invalid_window', 'ends must be strictly later than starts')
    return begin, end


@dataclass(frozen=True, slots=True)
class CrateRequest:
    query: str
    at: int
    actor: str
    scope: str
    limit: int
    packing_details: dict
    thread: str | None

    @classmethod
    def parse(cls, raw, actor=None):
        unknown = raw.keys() - {'query', 'at', 'actor', 'scope', 'limit', 'facts', 'thread'}
        if unknown:
            raise ContractError('unknown_request_field', min(unknown))
        packing_details = raw.get('facts', {})
        if not isinstance(packing_details, dict) or len(packing_details) > 24:
            raise ContractError('invalid_facts', 'facts must be an object with at most 24 fields')
        claimed_actor = raw.get('actor', actor or 'operator')
        if actor is not None and claimed_actor != actor:
            raise ContractError('actor_mismatch', 'the request actor is determined by the gateway')
        return cls(
            text(raw.get('query'), 'query', 480),
            instant(raw.get('at', int(time.time())), 'at'),
            key(claimed_actor, 'actor'),
            key(raw.get('scope', 'desk'), 'scope'),
            integer(raw.get('limit', 5), 'limit', 1, 20),
            validate_request_filters(packing_details),
            key(raw['thread'], 'thread') if raw.get('thread') is not None else None,
        )


@dataclass(frozen=True, slots=True)
class PackingOption:
    ref: str
    label: str
    group: str
    packing_details: dict
    votes: tuple[tuple[str, float], ...] = ()

    @property
    def score(self):
        return math.fsum(weight for _, weight in self.votes)

    def vote(self, name, amount, **updates):
        return replace(self, votes=(*self.votes, (name, amount)), packing_details=self.packing_details | updates)

    def deliver(self, fields):
        result = {'ref': self.ref, 'label': self.label, 'group': self.group, 'score': round(self.score, 8),
                  'signals': {key: round(weight, 8) for key, weight in self.votes}}
        result.update({name: self.packing_details[name] for name in fields if name in self.packing_details})
        return result


@dataclass(slots=True)
class LoadReview:
    demand: CrateRequest
    packing_terms: tuple[str, ...] = ()
    rentable_bins: dict[str, PackingOption] = field(default_factory=dict)
    load_rejections: Counter = field(default_factory=Counter)
    crate_revisions: dict = field(default_factory=dict)
    historic_booking: dict = field(default_factory=dict)
    feedback: dict = field(default_factory=dict)
    internal: dict = field(default_factory=dict)
    indexed: set[str] | None = None
    withdrawn: set[str] = field(default_factory=set)
    loading_trace: dict = field(default_factory=dict)
    crate_quotes: list[dict] = field(default_factory=list)

    def __post_init__(self):
        self.packing_terms = self.packing_terms or terms(self.demand.query)

    def reject(self, reference, reason):
        if self.rentable_bins.pop(reference, None) is not None:
            self.load_rejections[reason] += 1

    def ordered(self):
        return sorted(self.rentable_bins.values(), key=lambda entry: (-entry.score, entry.ref))


def active(row, at):
    return row.starts <= at and (row.ends is None or at < row.ends)



def amount(raw, label, minimum, maximum, precision):
    measurement = number(raw, label, minimum, maximum)
    quantized = round(measurement, precision)
    if abs(quantized - measurement) > 1e-9:
        raise ContractError('invalid_precision', label)
    return quantized


def measurements(raw, name):
    if not isinstance(raw, (list,tuple)) or len(raw) != 3:
        raise ContractError('invalid_dimensions', name)
    return tuple(amount(edge, name, .1, 2000, 2) for edge in raw)


def validate_request_filters(submitted):
    checked = {}
    if 'pickup_depot' in submitted:
        pickup_depot = submitted['pickup_depot']
        checked['pickup_depot'] = text(pickup_depot, 'pickup_depot', 120)
    if 'sculpture_cm' in submitted:
        sculpture_cm = submitted['sculpture_cm']
        checked['sculpture_cm'] = measurements(sculpture_cm, 'sculpture_cm')
    if 'handling_mode' in submitted:
        handling_mode = submitted['handling_mode']
        checked['handling_mode'] = (text(handling_mode, 'handling_mode', 96) if isinstance(handling_mode, str) else strings(handling_mode, 'handling_mode'))
    if 'fixed_upright' in submitted:
        fixed_upright = submitted['fixed_upright']
        checked['fixed_upright'] = boolean(fixed_upright, 'fixed_upright')
    if 'required_crates' in submitted:
        required_crates = submitted['required_crates']
        checked['required_crates'] = amount(required_crates, 'required_crates', 0, 5000, 0)
    if 'target_rack_width' in submitted:
        target_rack_width = submitted['target_rack_width']
        checked['target_rack_width'] = amount(target_rack_width, 'target_rack_width', 0, 5000, 2)
    if 'rental_ceiling' in submitted:
        rental_ceiling = submitted['rental_ceiling']
        checked['rental_ceiling'] = amount(rental_ceiling, 'rental_ceiling', 0, 100000, 2)
    if 'haul_distance_cap' in submitted:
        haul_distance_cap = submitted['haul_distance_cap']
        checked['haul_distance_cap'] = amount(haul_distance_cap, 'haul_distance_cap', 0, 25000, 3)
    if 'vehicle_dock_height' in submitted:
        vehicle_dock_height = submitted['vehicle_dock_height']
        checked['vehicle_dock_height'] = amount(vehicle_dock_height, 'vehicle_dock_height', 0, 5000, 2)
    if 'min_dock_width' in submitted:
        min_dock_width = submitted['min_dock_width']
        checked['min_dock_width'] = amount(min_dock_width, 'min_dock_width', 0, 5000, 2)
    if 'max_stack_moves' in submitted:
        max_stack_moves = submitted['max_stack_moves']
        checked['max_stack_moves'] = amount(max_stack_moves, 'max_stack_moves', 0, 10000, 0)
    if 'allowed_deflection' in submitted:
        allowed_deflection = submitted['allowed_deflection']
        checked['allowed_deflection'] = amount(allowed_deflection, 'allowed_deflection', 0, 3000, 3)
    if 'sculpture_weight' in submitted:
        sculpture_weight = submitted['sculpture_weight']
        checked['sculpture_weight'] = amount(sculpture_weight, 'sculpture_weight', 0, 50000, 3)
    if 'shipping_density' in submitted:
        shipping_density = submitted['shipping_density']
        checked['shipping_density'] = amount(shipping_density, 'shipping_density', 0, 20000, 3)
    if 'min_anchor_count' in submitted:
        min_anchor_count = submitted['min_anchor_count']
        checked['min_anchor_count'] = amount(min_anchor_count, 'min_anchor_count', 0, 10000, 0)
    if 'minimum_tilt_margin' in submitted:
        minimum_tilt_margin = submitted['minimum_tilt_margin']
        checked['minimum_tilt_margin'] = amount(minimum_tilt_margin, 'minimum_tilt_margin', 0, 360, 3)
    if 'min_forklift_opening' in submitted:
        min_forklift_opening = submitted['min_forklift_opening']
        checked['min_forklift_opening'] = amount(min_forklift_opening, 'min_forklift_opening', 0, 5000, 2)
    if 'max_available_crew' in submitted:
        max_available_crew = submitted['max_available_crew']
        checked['max_available_crew'] = amount(max_available_crew, 'max_available_crew', 0, 10000, 0)
    if 'min_lift_rating' in submitted:
        min_lift_rating = submitted['min_lift_rating']
        checked['min_lift_rating'] = amount(min_lift_rating, 'min_lift_rating', 0, 50000, 3)
    if 'max_crate_check_cycle' in submitted:
        max_crate_check_cycle = submitted['max_crate_check_cycle']
        checked['max_crate_check_cycle'] = amount(max_crate_check_cycle, 'max_crate_check_cycle', 0, 18250, 0)
    if 'minimum_damping' in submitted:
        minimum_damping = submitted['minimum_damping']
        checked['minimum_damping'] = amount(minimum_damping, 'minimum_damping', 0, 10, 0)
    if 'max_repair_wait' in submitted:
        max_repair_wait = submitted['max_repair_wait']
        checked['max_repair_wait'] = amount(max_repair_wait, 'max_repair_wait', 0, 18250, 0)
    if 'largest_shock_count' in submitted:
        largest_shock_count = submitted['largest_shock_count']
        checked['largest_shock_count'] = amount(largest_shock_count, 'largest_shock_count', 0, 10000, 0)
    extras = submitted.keys() - checked.keys()
    if extras:
        raise ContractError('unknown_business_field', min(extras))
    return checked

def extract_measurements(row):
    resolved = {}
    if 'available_crates' in row:
        available_crates = row['available_crates']
        resolved['available_crates'] = amount(available_crates, 'available_crates', 0, 5000, 0)
    if 'rack_width' in row:
        rack_width = row['rack_width']
        resolved['rack_width'] = amount(rack_width, 'rack_width', 0, 5000, 2)
    if 'depot_fee' in row:
        depot_fee = row['depot_fee']
        resolved['depot_fee'] = amount(depot_fee, 'depot_fee', 0, 100000, 2)
    if 'depot_distance' in row:
        depot_distance = row['depot_distance']
        resolved['depot_distance'] = amount(depot_distance, 'depot_distance', 0, 25000, 3)
    if 'dock_height' in row:
        dock_height = row['dock_height']
        resolved['dock_height'] = amount(dock_height, 'dock_height', 0, 5000, 2)
    if 'dock_access' in row:
        dock_access = row['dock_access']
        resolved['dock_access'] = amount(dock_access, 'dock_access', 0, 5000, 2)
    if 'stack_movements' in row:
        stack_movements = row['stack_movements']
        resolved['stack_movements'] = amount(stack_movements, 'stack_movements', 0, 10000, 0)
    if 'deflection' in row:
        deflection = row['deflection']
        resolved['deflection'] = amount(deflection, 'deflection', 0, 3000, 3)
    if 'payload_kg' in row:
        payload_kg = row['payload_kg']
        resolved['payload_kg'] = amount(payload_kg, 'payload_kg', 0, 50000, 3)
    if 'wall_density' in row:
        wall_density = row['wall_density']
        resolved['wall_density'] = amount(wall_density, 'wall_density', 0, 20000, 3)
    if 'internal_anchor' in row:
        internal_anchor = row['internal_anchor']
        resolved['internal_anchor'] = amount(internal_anchor, 'internal_anchor', 0, 10000, 0)
    if 'tilt_margin' in row:
        tilt_margin = row['tilt_margin']
        resolved['tilt_margin'] = amount(tilt_margin, 'tilt_margin', 0, 360, 3)
    if 'forklift_opening' in row:
        forklift_opening = row['forklift_opening']
        resolved['forklift_opening'] = amount(forklift_opening, 'forklift_opening', 0, 5000, 2)
    if 'crew_required' in row:
        crew_required = row['crew_required']
        resolved['crew_required'] = amount(crew_required, 'crew_required', 0, 10000, 0)
    if 'lift_rating' in row:
        lift_rating = row['lift_rating']
        resolved['lift_rating'] = amount(lift_rating, 'lift_rating', 0, 50000, 3)
    if 'check_cycle' in row:
        check_cycle = row['check_cycle']
        resolved['check_cycle'] = amount(check_cycle, 'check_cycle', 0, 18250, 0)
    if 'damping_index' in row:
        damping_index = row['damping_index']
        resolved['damping_index'] = amount(damping_index, 'damping_index', 0, 10, 0)
    if 'repair_wait' in row:
        repair_wait = row['repair_wait']
        resolved['repair_wait'] = amount(repair_wait, 'repair_wait', 0, 18250, 0)
    if 'shock_count' in row:
        shock_count = row['shock_count']
        resolved['shock_count'] = amount(shock_count, 'shock_count', 0, 10000, 0)
    return resolved
