from .journal import RentalRegister
from .schema import ContractError, CrateRequest, LoadReview, boolean, checksum, encode, instant, integer, key, text

from .packing_dictionary import service as packing_dictionary
from .crate_stock import service as crate_stock
from .depot_routes import service as depot_routes
from .cavity_fit import service as cavity_fit
from .handling_flags import service as handling_flags
from .crate_hold import service as crate_hold
from .crate_quote import service as crate_quote

ORDER = (packing_dictionary, crate_stock, depot_routes, cavity_fit, handling_flags, crate_hold, crate_quote)
OPERATORS = {module.STAGE: module for module in ORDER}
LEXICON, INVENTORY, *RULES, DELIVERY = ORDER
PROTECTED = ('crate_hold',)


def parse_operations(raw):
    commands = raw.get('operations', {})
    if not isinstance(commands, dict) or set(commands) - OPERATORS.keys():
        raise ContractError('unknown_stage', 'operation keys must identify known stages')
    for stage, items in commands.items():
        if not isinstance(items, list) or len(items) > 1000:
            raise ContractError('invalid_patch', stage)
    return commands


def parse_blocks(raw):
    items = raw.get('withdrawals', {})
    if not isinstance(items, dict) or len(items) > 1000:
        raise ContractError('invalid_withdrawals', 'withdrawals must be keyed by reference')
    return {key(ref, 'reference'): boolean(block, ref) for ref, block in items.items()}


def parse_release(raw):
    unexpected = raw.keys() - {'command', 'expected', 'reason', 'operations', 'withdrawals', 'restore'}
    if unexpected:
        raise ContractError('unknown_release_field', min(unexpected))
    identifier = key(raw.get('command'), 'command')
    expected = integer(raw.get('expected'), 'expected', 0, 2**63 - 1)
    restore = raw.get('restore')
    if restore is not None:
        restore = integer(restore, 'restore', 0, 2**63 - 1)
    return identifier, expected, text(raw.get('reason'), 'reason'), restore


class CrateDesk:
    def __init__(self, filename):
        self.journal = RentalRegister(filename)

    def publish(self, request):
        command_id, expected_head, reason, restore_to = parse_release(request)
        edits, withdrawn = parse_operations(request), parse_blocks(request)
        if restore_to is not None and (edits or withdrawn):
            raise ContractError('mixed_restore', 'restore and editable records require separate releases')
        stamp = checksum(request)
        with self.journal.transaction(change=True) as db:
            earlier = self.journal.load_replay(db, command_id, stamp)
            if earlier:
                return dict(earlier, replayed=True)
            latest = self.journal.head(db)
            if latest != expected_head:
                raise ContractError('revision_conflict', f'{expected_head} != {latest}')
            snapshot = self.journal.read_profiles(db, latest)
            if restore_to is not None:
                target = self.restoration(db, restore_to, snapshot)
            else:
                target = snapshot.copy()
            update = self.apply_edits(db, edits, snapshot, target, latest + 1)
            audited, failures, pointers = update
            proposed = audited or withdrawn or restore_to is not None
            if proposed:
                destination = latest + 1
                self.journal.commit_release(db,destination,latest,restore_to,reason,pointers,withdrawn)
            else:
                destination = latest
            answer = {'parent':latest,'revision':destination,'restored_from':restore_to,'profiles':pointers,
                      'changes':audited,'rejected':failures,'withdrawal_changes':len(withdrawn),'replayed':False}
            db.execute('INSERT INTO commands(command_id,digest,receipt) VALUES (?,?,?)', (command_id,stamp,encode(answer)))
            return answer

    def restoration(self, db, revision, live):
        known = db.execute('SELECT EXISTS(SELECT 1 FROM releases WHERE revision=?)',[revision]).fetchone()[0]
        if not known:
            raise ContractError('unknown_release', str(revision))
        original = self.journal.read_profiles(db,revision)
        for stage in set(live).intersection(PROTECTED):
            original[stage] = live[stage]
        return original

    def apply_edits(self, db, commands, established, target, new_version):
        accepted, rejections = {}, {}
        pointers = {label:value[0] for label,value in target.items()}
        for label, actions in sorted(commands.items()):
            handler = OPERATORS[label]
            profile, proof, original = established.get(label, (0, '', []))
            replacement, rejected = handler.apply_patch(original, actions, new_version)
            if rejected:
                rejections[label] = rejected
            if original == replacement:
                continue
            rows_to_index = INVENTORY.index_rows if handler is INVENTORY else None
            self.journal.build_profile(db,label,new_version,(profile,original),replacement,rows_to_index)
            pointers[label] = new_version
            accepted[label] = dict(before=len(original),after=len(replacement))
        return accepted, rejections, pointers

    def lookup(self, raw, actor=None):
        demand = CrateRequest.parse(raw, actor)
        with self.journal.transaction(change=True) as db:
            revision = self.journal.head(db)
            source = self.journal.read_profiles(db, revision)
            frame = LoadReview(demand, historic_booking=self.journal.remembered(db, demand),
                          withdrawn=self.journal.withdrawal_refs(db))

            for module in ORDER:
                profile, digest, rows = source.get(module.STAGE, (0, '', []))
                frame.crate_revisions[module.STAGE] = {'version': profile, 'digest': digest[:16]}
                if module is INVENTORY:
                    depot_routes.prepare(frame, source.get(depot_routes.STAGE, (0, '', []))[2])
                    frame.indexed = self.journal.find_refs(db, module.STAGE, profile, frame.packing_terms)
                module.evaluate(frame, rows)
            exposure = self.journal.record_lookup(db, demand, revision, frame.loading_trace.get('remember'),
                                                  len(frame.crate_quotes), frame.loading_trace.pop('allocation', None))
        for private_field in ('remember',):
            frame.loading_trace.pop(private_field, None)
        return {'revision': revision, 'request': exposure, 'profiles': frame.crate_revisions, 'result': frame.crate_quotes,
                'context': frame.loading_trace, 'reasons': dict(sorted(frame.load_rejections.items()))}

    def feedback(self, raw, actor=None):
        raise ContractError('unsupported_feedback', 'this workflow does not allocate exposures')

    def status(self):
        with self.journal.transaction() as db:
            parent = self.journal.head(db)
            current = self.journal.read_profiles(db, parent)
            history = [dict(row) for row in db.execute('SELECT * FROM releases ORDER BY revision DESC LIMIT 15')]
            return {'revision': parent, 'history': history,
                    'withdrawn': sorted(self.journal.withdrawal_refs(db)),
                    'profiles': {stage: {'version': ver, 'rows': len(rows), 'digest': digest[:16]}
                                 for stage, (ver, digest, rows) in current.items()}}
