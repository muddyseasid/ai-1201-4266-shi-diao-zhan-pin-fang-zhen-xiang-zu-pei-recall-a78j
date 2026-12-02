from collections import defaultdict
from dataclasses import dataclass
from math import log1p

from ..schema import ContractError, amount, extract_measurements, instant, integer, key, number, phrase, strings, temporal, terms, text


@dataclass(frozen=True, slots=True)
class DepotCrate:
    ref: str
    label: str
    group: str
    field: str
    keywords: tuple[str, ...]
    starts: int
    ends: int | None
    quality: float
    packing_details: dict

    @classmethod
    def parse(cls, row):
        row = append_supplier_record(row)
        unexpected = row.keys() - {'ref', 'label', 'group', 'field', 'keywords', 'starts', 'ends', 'quality'} - ROW_FIELDS.keys()
        if unexpected:
            raise ContractError('unknown_listing_field', min(unexpected))
        starts, ends = temporal(row)
        label = text(row.get('label'), 'label', 160)
        field = text(row.get('field', label), 'field', 700)
        keywords = strings(row.get('keywords', []), 'keywords', lambda v, n: phrase(text(v, n)))
        packing_details = {name: check(row[name], name) for name, check in ROW_FIELDS.items() if name in row}
        packing_details.update(extract_measurements(row))
        missing = REQUIRED - packing_details.keys()
        if missing:
            raise ContractError('missing_listing_field', min(missing))
        return cls(key(row.get('ref'), 'ref'), label, key(row.get('group'), 'group'), field, keywords,
                   starts, ends, number(row.get('quality', .5), 'quality', 0, 1), packing_details)

    def dump(self):
        return dict(ref=self.ref, label=self.label, group=self.group, field=self.field, keywords=list(self.keywords),
                    starts=self.starts, ends=self.ends, quality=self.quality, **self.packing_details)

    def token_weights(self):
        exact = terms(self.label)
        alias = {token for field in self.keywords for token in terms(field)}
        notes = set(terms(self.field))
        weighted = {token: .35 for token in notes}
        weighted.update({token: 1.15 for token in alias})
        weighted.update({token: 2.0 for token in exact})
        return weighted


def string_tags(value, name):
    return strings(value, name, lambda part, field: phrase(text(part, field, 72)))

def dimensions(value, name):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ContractError('invalid_dimensions', name)
    return tuple(number(edge, name, .1, 2000) for edge in value)

ROW_FIELDS = {
    'source_trace': lambda value, name: validate_supplier_trace(value, name),
    'search_hint': string_tags,
    'location_code': key,
    'display_note': key,
    'queue_depth': lambda value, name: integer(value, name, 0, 86_400),
    'available_units': lambda value, name: integer(value, name, 0, 86_400),
    'received_at': instant,
    'source_marker': key,
    'secondary_aliases': string_tags,
    'depot': key,
    'inside_cm': dimensions,
    'handling': string_tags,
    'available_crates': lambda value, name: number(value, name, 0, 1_000_000),
    'rack_width': lambda value, name: number(value, name, 0, 1_000_000),
    'depot_fee': lambda value, name: number(value, name, 0, 1_000_000),
    'depot_distance': lambda value, name: number(value, name, 0, 1_000_000),
    'dock_height': lambda value, name: number(value, name, 0, 1_000_000),
    'dock_access': lambda value, name: number(value, name, 0, 1_000_000),
    'stack_movements': lambda value, name: number(value, name, 0, 1_000_000),
    'deflection': lambda value, name: number(value, name, 0, 1_000_000),
    'payload_kg': lambda value, name: number(value, name, 0, 1_000_000),
    'wall_density': lambda value, name: number(value, name, 0, 1_000_000),
    'internal_anchor': lambda value, name: number(value, name, 0, 1_000_000),
    'tilt_margin': lambda value, name: number(value, name, 0, 1_000_000),
    'forklift_opening': lambda value, name: number(value, name, 0, 1_000_000),
    'crew_required': lambda value, name: number(value, name, 0, 1_000_000),
    'lift_rating': lambda value, name: number(value, name, 0, 1_000_000),
    'check_cycle': lambda value, name: number(value, name, 0, 1_000_000),
    'damping_index': lambda value, name: number(value, name, 0, 1_000_000),
    'repair_wait': lambda value, name: number(value, name, 0, 1_000_000),
    'shock_count': lambda value, name: number(value, name, 0, 1_000_000),
}


def supplier_value(value, label):
    if not isinstance(value,dict) or value.keys() != {'quantity','unit'}:
        raise ContractError('invalid_supplier_observation', label)
    quantity = number(value['quantity'], label, 0, 1_000_000)
    unit = text(value['unit'], label, 24)
    return quantity, unit


def decode_available_crates(panel):
    available_crates_series = panel.get('CRT:available-crates')
    if available_crates_series is None:
        return ()
    reported_available_crates, declared_unit = supplier_value(available_crates_series, 'CRT:available-crates')
    if declared_unit == '件':
        converted = reported_available_crates
    elif declared_unit == '件':
        converted = round(reported_available_crates * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:available-crates')
    indexed_available_crates = amount(converted, 'available_crates', 0, 5000, 0)
    return ('available_crates', indexed_available_crates, '件')



def decode_rack_width(panel):
    rack_width_series = panel.get('CRT:rack-width')
    if rack_width_series is None:
        return ()
    reported_rack_width, declared_unit = supplier_value(rack_width_series, 'CRT:rack-width')
    if declared_unit == 'cm':
        converted = reported_rack_width
    elif declared_unit == 'mm':
        converted = round(reported_rack_width * 0.1, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:rack-width')
    indexed_rack_width = amount(converted, 'rack_width', 0, 5000, 2)
    return ('rack_width', indexed_rack_width, 'cm')



def decode_depot_fee(panel):
    depot_fee_series = panel.get('CRT:depot-fee')
    if depot_fee_series is None:
        return ()
    reported_depot_fee, declared_unit = supplier_value(depot_fee_series, 'CRT:depot-fee')
    if declared_unit == '元':
        converted = reported_depot_fee
    elif declared_unit == '分':
        converted = round(reported_depot_fee * 0.01, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:depot-fee')
    indexed_depot_fee = amount(converted, 'depot_fee', 0, 100000, 2)
    return ('depot_fee', indexed_depot_fee, '元')



def decode_depot_distance(panel):
    depot_distance_series = panel.get('CRT:depot-distance')
    if depot_distance_series is None:
        return ()
    reported_depot_distance, declared_unit = supplier_value(depot_distance_series, 'CRT:depot-distance')
    if declared_unit == 'km':
        converted = reported_depot_distance
    elif declared_unit == 'm':
        converted = round(reported_depot_distance * 0.001, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:depot-distance')
    indexed_depot_distance = amount(converted, 'depot_distance', 0, 25000, 3)
    return ('depot_distance', indexed_depot_distance, 'km')



def decode_dock_height(panel):
    dock_height_series = panel.get('CRT:dock-height')
    if dock_height_series is None:
        return ()
    reported_dock_height, declared_unit = supplier_value(dock_height_series, 'CRT:dock-height')
    if declared_unit == 'cm':
        converted = reported_dock_height
    elif declared_unit == 'mm':
        converted = round(reported_dock_height * 0.1, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:dock-height')
    indexed_dock_height = amount(converted, 'dock_height', 0, 5000, 2)
    return ('dock_height', indexed_dock_height, 'cm')



def decode_dock_access(panel):
    dock_access_series = panel.get('CRT:dock-access')
    if dock_access_series is None:
        return ()
    reported_dock_access, declared_unit = supplier_value(dock_access_series, 'CRT:dock-access')
    if declared_unit == 'cm':
        converted = reported_dock_access
    elif declared_unit == 'mm':
        converted = round(reported_dock_access * 0.1, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:dock-access')
    indexed_dock_access = amount(converted, 'dock_access', 0, 5000, 2)
    return ('dock_access', indexed_dock_access, 'cm')



def decode_stack_movements(panel):
    stack_movements_series = panel.get('CRT:stack-movements')
    if stack_movements_series is None:
        return ()
    reported_stack_movements, declared_unit = supplier_value(stack_movements_series, 'CRT:stack-movements')
    if declared_unit == 'count':
        converted = reported_stack_movements
    elif declared_unit == 'count':
        converted = round(reported_stack_movements * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:stack-movements')
    indexed_stack_movements = amount(converted, 'stack_movements', 0, 10000, 0)
    return ('stack_movements', indexed_stack_movements, 'count')



def decode_deflection(panel):
    deflection_series = panel.get('CRT:deflection')
    if deflection_series is None:
        return ()
    reported_deflection, declared_unit = supplier_value(deflection_series, 'CRT:deflection')
    if declared_unit == 'mm':
        converted = reported_deflection
    elif declared_unit == 'cm':
        converted = round(reported_deflection * 10, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:deflection')
    indexed_deflection = amount(converted, 'deflection', 0, 3000, 3)
    return ('deflection', indexed_deflection, 'mm')



def decode_payload_kg(panel):
    payload_kg_series = panel.get('CRT:payload-kg')
    if payload_kg_series is None:
        return ()
    reported_payload_kg, declared_unit = supplier_value(payload_kg_series, 'CRT:payload-kg')
    if declared_unit == 'kg':
        converted = reported_payload_kg
    elif declared_unit == 'g':
        converted = round(reported_payload_kg * 0.001, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:payload-kg')
    indexed_payload_kg = amount(converted, 'payload_kg', 0, 50000, 3)
    return ('payload_kg', indexed_payload_kg, 'kg')



def decode_wall_density(panel):
    wall_density_series = panel.get('CRT:wall-density')
    if wall_density_series is None:
        return ()
    reported_wall_density, declared_unit = supplier_value(wall_density_series, 'CRT:wall-density')
    if declared_unit == 'kg/m3':
        converted = reported_wall_density
    elif declared_unit == 'kg/m3':
        converted = round(reported_wall_density * 1, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:wall-density')
    indexed_wall_density = amount(converted, 'wall_density', 0, 20000, 3)
    return ('wall_density', indexed_wall_density, 'kg/m3')



def decode_internal_anchor(panel):
    internal_anchor_series = panel.get('CRT:internal-anchor')
    if internal_anchor_series is None:
        return ()
    reported_internal_anchor, declared_unit = supplier_value(internal_anchor_series, 'CRT:internal-anchor')
    if declared_unit == 'count':
        converted = reported_internal_anchor
    elif declared_unit == 'count':
        converted = round(reported_internal_anchor * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:internal-anchor')
    indexed_internal_anchor = amount(converted, 'internal_anchor', 0, 10000, 0)
    return ('internal_anchor', indexed_internal_anchor, 'count')



def decode_tilt_margin(panel):
    tilt_margin_series = panel.get('CRT:tilt-margin')
    if tilt_margin_series is None:
        return ()
    reported_tilt_margin, declared_unit = supplier_value(tilt_margin_series, 'CRT:tilt-margin')
    if declared_unit == 'deg':
        converted = reported_tilt_margin
    elif declared_unit == 'turns':
        converted = round(reported_tilt_margin * 360, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:tilt-margin')
    indexed_tilt_margin = amount(converted, 'tilt_margin', 0, 360, 3)
    return ('tilt_margin', indexed_tilt_margin, 'deg')



def decode_forklift_opening(panel):
    forklift_opening_series = panel.get('CRT:forklift-opening')
    if forklift_opening_series is None:
        return ()
    reported_forklift_opening, declared_unit = supplier_value(forklift_opening_series, 'CRT:forklift-opening')
    if declared_unit == 'cm':
        converted = reported_forklift_opening
    elif declared_unit == 'mm':
        converted = round(reported_forklift_opening * 0.1, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:forklift-opening')
    indexed_forklift_opening = amount(converted, 'forklift_opening', 0, 5000, 2)
    return ('forklift_opening', indexed_forklift_opening, 'cm')



def decode_crew_required(panel):
    crew_required_series = panel.get('CRT:crew-required')
    if crew_required_series is None:
        return ()
    reported_crew_required, declared_unit = supplier_value(crew_required_series, 'CRT:crew-required')
    if declared_unit == 'count':
        converted = reported_crew_required
    elif declared_unit == 'count':
        converted = round(reported_crew_required * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:crew-required')
    indexed_crew_required = amount(converted, 'crew_required', 0, 10000, 0)
    return ('crew_required', indexed_crew_required, 'count')



def decode_lift_rating(panel):
    lift_rating_series = panel.get('CRT:lift-rating')
    if lift_rating_series is None:
        return ()
    reported_lift_rating, declared_unit = supplier_value(lift_rating_series, 'CRT:lift-rating')
    if declared_unit == 'kg':
        converted = reported_lift_rating
    elif declared_unit == 'g':
        converted = round(reported_lift_rating * 0.001, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:lift-rating')
    indexed_lift_rating = amount(converted, 'lift_rating', 0, 50000, 3)
    return ('lift_rating', indexed_lift_rating, 'kg')



def decode_check_cycle(panel):
    check_cycle_series = panel.get('CRT:check-cycle')
    if check_cycle_series is None:
        return ()
    reported_check_cycle, declared_unit = supplier_value(check_cycle_series, 'CRT:check-cycle')
    if declared_unit == 'days':
        converted = reported_check_cycle
    elif declared_unit == 'weeks':
        converted = round(reported_check_cycle * 7, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:check-cycle')
    indexed_check_cycle = amount(converted, 'check_cycle', 0, 18250, 0)
    return ('check_cycle', indexed_check_cycle, 'days')



def decode_damping_index(panel):
    damping_index_series = panel.get('CRT:damping-index')
    if damping_index_series is None:
        return ()
    reported_damping_index, declared_unit = supplier_value(damping_index_series, 'CRT:damping-index')
    if declared_unit == 'grade':
        converted = reported_damping_index
    elif declared_unit == 'grade':
        converted = round(reported_damping_index * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:damping-index')
    indexed_damping_index = amount(converted, 'damping_index', 0, 10, 0)
    return ('damping_index', indexed_damping_index, 'grade')



def decode_repair_wait(panel):
    repair_wait_series = panel.get('CRT:repair-wait')
    if repair_wait_series is None:
        return ()
    reported_repair_wait, declared_unit = supplier_value(repair_wait_series, 'CRT:repair-wait')
    if declared_unit == 'days':
        converted = reported_repair_wait
    elif declared_unit == 'weeks':
        converted = round(reported_repair_wait * 7, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:repair-wait')
    indexed_repair_wait = amount(converted, 'repair_wait', 0, 18250, 0)
    return ('repair_wait', indexed_repair_wait, 'days')



def decode_shock_count(panel):
    shock_count_series = panel.get('CRT:shock-count')
    if shock_count_series is None:
        return ()
    reported_shock_count, declared_unit = supplier_value(shock_count_series, 'CRT:shock-count')
    if declared_unit == 'count':
        converted = reported_shock_count
    elif declared_unit == 'count':
        converted = round(reported_shock_count * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CRT:shock-count')
    indexed_shock_count = amount(converted, 'shock_count', 0, 10000, 0)
    return ('shock_count', indexed_shock_count, 'count')


WORKSHEET_NAME = 'packing_survey'


def append_supplier_record(row):
    shipment = row.get(WORKSHEET_NAME)
    if shipment is None:
        return row
    if not isinstance(shipment,dict) or shipment.keys() != {'bin_scan','signed_at','observations'}:
        raise ContractError('invalid_supplier_document', WORKSHEET_NAME)
    signer = key(shipment['bin_scan'], 'bin_scan')
    signed = instant(shipment['signed_at'], 'signed_at')
    panel = shipment['observations']
    if isinstance(panel,dict) is False or not panel:
        raise ContractError('empty_supplier_observations', WORKSHEET_NAME)
    previous_stamp = row.get('received_at', signed)
    if instant(previous_stamp, 'received_at') < signed:
        raise ContractError('future_supplier_document', signer)
    raw = {key: value for key, value in row.items() if key!=WORKSHEET_NAME}
    converters = (
        ('CRT:available-crates', decode_available_crates),
        ('CRT:rack-width', decode_rack_width),
        ('CRT:depot-fee', decode_depot_fee),
        ('CRT:depot-distance', decode_depot_distance),
        ('CRT:dock-height', decode_dock_height),
        ('CRT:dock-access', decode_dock_access),
        ('CRT:stack-movements', decode_stack_movements),
        ('CRT:deflection', decode_deflection),
        ('CRT:payload-kg', decode_payload_kg),
        ('CRT:wall-density', decode_wall_density),
        ('CRT:internal-anchor', decode_internal_anchor),
        ('CRT:tilt-margin', decode_tilt_margin),
        ('CRT:forklift-opening', decode_forklift_opening),
        ('CRT:crew-required', decode_crew_required),
        ('CRT:lift-rating', decode_lift_rating),
        ('CRT:check-cycle', decode_check_cycle),
        ('CRT:damping-index', decode_damping_index),
        ('CRT:repair-wait', decode_repair_wait),
        ('CRT:shock-count', decode_shock_count),
    )
    roster = {name for name,_ in converters}
    invalid = panel.keys() - roster
    if invalid:
        raise ContractError('unknown_supplier_metric', min(invalid))
    worksheet = {'batch':signer,'signed_at':signed,'unit_map':{},'kind':'packing_slot'}
    for header, decoder in converters:
        verified = decoder(panel)
        if not verified:
            continue
        measurement, net_value, unit = verified
        if measurement in raw and raw[measurement] != net_value:
            raise ContractError('supplier_value_disagrees', header)
        raw[measurement] = net_value
        worksheet['unit_map'][measurement] = unit
    raw['source_trace'] = worksheet
    raw['received_at'] = previous_stamp
    return raw


def validate_supplier_trace(published, name):
    if not isinstance(published,dict) or published.keys() != {'batch','signed_at','unit_map','kind'}:
        raise ContractError('invalid_supplier_trace',name)
    if published['kind'] != 'packing_slot':
        raise ContractError('unexpected_supplier_source',name)
    units = published['unit_map']
    unit_reference = {'available_crates': '件', 'rack_width': 'cm', 'depot_fee': '元', 'depot_distance': 'km', 'dock_height': 'cm', 'dock_access': 'cm', 'stack_movements': 'count', 'deflection': 'mm', 'payload_kg': 'kg', 'wall_density': 'kg/m3', 'internal_anchor': 'count', 'tilt_margin': 'deg', 'forklift_opening': 'cm', 'crew_required': 'count', 'lift_rating': 'kg', 'check_cycle': 'days', 'damping_index': 'grade', 'repair_wait': 'days', 'shock_count': 'count'}
    if not isinstance(units,dict) or not units or any(unit_reference.get(field) != unit for field,unit in units.items()):
        raise ContractError('unmapped_supplier_trace',name)
    return {'batch':key(published['batch']), 'signed_at':instant(published['signed_at'],name),
             'unit_map':units, 'kind':'packing_slot'}

REQUIRED = frozenset(('inside_cm',))


def verify(row, existing):
    for starts, stops in ():
        begin, end = row.packing_details.get(starts), row.packing_details.get(stops)
        if (begin is None) != (end is None) or (begin is not None and begin >= end):
            raise ContractError('invalid_listing_window', row.ref)
    if not row.token_weights():
        raise ContractError('empty_search_index', row.ref)
    earlier = existing.get(row.ref)
    observed = row.packing_details.get('received_at')
    if earlier and observed is not None and earlier.get('received_at', 0) > observed:
        raise ContractError('late_listing_update', row.ref)
