import json
from secrets import token_hex
from .contracts import (audience_signature, input_signature, same_edition, same_material,
                        same_principal, ticket_id)
from ..cartridge_message.contracts import InputProblem
from ..cartridge_editions.contracts import ShiftConflict, serialize
from ..vessel_gate.contracts import observe_peak, signoff_problem


LOG_DDL = """
CREATE TABLE IF NOT EXISTS cartridge_receipts (
    ticket TEXT PRIMARY KEY, subject TEXT NOT NULL, scope TEXT NOT NULL,
    audience TEXT NOT NULL, generation INTEGER NOT NULL, cursor INTEGER NOT NULL,
    safety_epoch INTEGER NOT NULL, request_hash TEXT NOT NULL, created TEXT NOT NULL,
    result TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cartridge_subject_receipts ON cartridge_receipts(scope, subject, cursor, created);
"""


def setup(con):
    con.executescript(LOG_DDL)
    con.executescript(OPERATIONS_DDL)
    con.executescript(FOLLOWUP_DDL)



def look_up(con, ticket):
    return con.execute('SELECT * FROM cartridge_receipts WHERE ticket=?', (ticket,)).fetchone()


def check_replay(con, request, principal, view, payload):
    identity = ticket_id(request, principal, view) if request.request_id is not None else token_hex(14)
    existing = look_up(con, identity)
    if existing is None:
        return identity, None
    if not same_principal(existing, principal):
        raise ShiftConflict('receipt_identity_conflict', head=view.cursor)
    recorded = json.loads(existing['result'])
    if existing['request_hash'] != input_signature(payload):
        raise ShiftConflict('request_id_reused', head=view.cursor)
    if not same_edition(existing, view) and not same_material(recorded, view):
        raise ShiftConflict('receipt_identity_conflict', head=view.cursor)
    if safety_changed(recorded, view) or potential_expiry(recorded, request.at):
        raise ShiftConflict('request_receipt_expired', head=view.cursor)
    return identity, recorded


def file_receipt(con, evidence, request, principal, view, payload, ticket):
    result = dict(evidence, receipt=ticket)
    con.execute('INSERT INTO cartridge_receipts VALUES (?,?,?,?,?,?,?,?,?,?)',
                (ticket, principal.subject, request.scope, audience_signature(principal.groups),
                 view.generation, view.cursor, view.safety_epoch, input_signature(payload),
                 request.at.isoformat(), serialize(result)))
    store_duty_projection(con, ticket, result)
    return result


def open_receipt(con, ticket, principal, view):
    stored = look_up(con, ticket)
    if stored is not None and same_principal(stored, principal):
        saved = json.loads(stored['result'])
        if (same_edition(stored, view) or same_material(saved, view)) and not safety_changed(saved, view):
            return saved
    return None


def summarize(con, principal, scope, view):
    counters = {}
    for row in con.execute('SELECT result FROM cartridge_receipts WHERE scope=? AND subject=? AND audience=? AND cursor=? LIMIT 500',
                           (scope, principal.subject, audience_signature(principal.groups), view.cursor)):
        action = json.loads(row['result'])['action']
        counters[action] = counters.get(action, 0) + 1
    return {'counts': counters, 'cursor': view.cursor, 'generation': view.generation,
            'duty_readings': duty_readings(con, scope, principal, view.cursor),
            'recent_handovers': handover_history(con, principal, scope, view.cursor)}


OPERATIONS_DDL = """
CREATE TABLE IF NOT EXISTS cartridge_duty_projection (
    receipt TEXT NOT NULL REFERENCES cartridge_receipts(ticket) ON DELETE CASCADE,
    choice_id TEXT NOT NULL, choice_position INTEGER NOT NULL,
    label TEXT NOT NULL, source TEXT, operational_value REAL,
    connector_family TEXT,
    units_requested REAL,
    filtration_um REAL,
    PRIMARY KEY(receipt, choice_id)
);
"""


def operational_evidence(item):
    source = item['evidence']
    connector_family = source.get('connector')
    units_requested = source.get('pick_quantity')
    filtration_um = source.get('microns')
    return (
        connector_family,
        units_requested,
        filtration_um,
    )


def store_duty_projection(con, ticket, outcome):
    for position, choice in enumerate(outcome['pickable_cartridges'], start=1):
        detail = operational_evidence(choice)
        con.execute(
            'INSERT INTO cartridge_duty_projection VALUES (?,?,?,?,?,?,?,?,?)',
            (ticket, choice['id'], position, choice['label'], choice['source'], choice['value'], *detail),
        )


def duty_readings(con, scope, principal, cursor):
    return dict(con.execute("""
        SELECT COUNT(*) AS offered_choices,
            COUNT(DISTINCT connector_family) AS distinct_connector_family,
            SUM(units_requested) AS units_requested,
            MIN(filtration_um) AS filtration_um
        FROM cartridge_duty_projection offer
        JOIN cartridge_receipts review ON review.ticket=offer.receipt
        WHERE review.scope=? AND review.subject=? AND review.audience=? AND review.cursor=?
        """, (scope, principal.subject, audience_signature(principal.groups), cursor)).fetchone())


from ..cartridge_message.contracts import key


FOLLOWUP_DDL = """
CREATE TABLE IF NOT EXISTS cartridge_duty_acceptance (
    origin TEXT NOT NULL REFERENCES cartridge_receipts(ticket),
    cartridge_choice TEXT NOT NULL, operator_subject TEXT NOT NULL,
    checked_at TEXT NOT NULL, stock_after_pick TEXT NOT NULL,
    PRIMARY KEY(origin, cartridge_choice)
);
CREATE INDEX IF NOT EXISTS cartridge_handover_clock ON cartridge_duty_acceptance(checked_at);
"""


def register_handover(con, receipt, choice, scope, view, principal, moment):
    key(choice, 'cartridge_choice')
    source = open_receipt(con, receipt, principal, view)
    if source is None or source['plant'] != scope:
        raise InputProblem('unknown_or_invalidated_receipt', 'receipt')
    if choice in view.masked:
        raise ShiftConflict('cartridge_choice_on_operational_hold', head=view.cursor)
    candidates = [entry for entry in source['pickable_cartridges'] if entry['id'] == choice]
    evidence = candidates[0]['evidence'] if len(candidates) == 1 else None
    if evidence is None:
        # A late peak record may have frozen the original primary onto the slip.
        # The slip (and its material catalog) is unchanged, so a spare recorded
        # as withheld for re-verification can still be signed if the fresh peak
        # now clears it — but never a spare that fails the live peak or aperture.
        evidence = current_choice_evidence(source, choice, view, moment)
        if evidence is None:
            raise InputProblem('not_on_cartridge_decision', 'choice')
    observation = observe_peak(view.records, scope, choice, moment)
    problem = signoff_problem(evidence, observation)
    if problem is not None:
        raise InputProblem(problem, 'choice')
    limit = source['decision_window']['valid_by_choice'].get(choice)
    if limit is None:
        limit = source['decision_window'].get('review_by_choice', {}).get(choice)
    if limit is not None and not source['as_of'] <= moment.isoformat() < limit:
        raise InputProblem('handover_outside_current_proof_window', 'choice')
    if 'stock_after_pick' not in evidence:
        raise InputProblem('missing_stock_after_pick', 'evidence')
    marker = serialize(evidence['stock_after_pick'])
    sql = ('INSERT OR IGNORE INTO cartridge_duty_acceptance '
           '(origin,cartridge_choice,operator_subject,checked_at,stock_after_pick) VALUES (?,?,?,?,?)')
    status = con.execute(sql, (receipt, choice, principal.subject, moment.isoformat(), marker))
    recorded = con.execute('SELECT * FROM cartridge_duty_acceptance WHERE origin=? AND cartridge_choice=?',
                           (receipt, choice)).fetchone()
    return {'receipt': receipt, 'cartridge_choice': choice, 'action': 'reconcile-pick', 'label': '领料凭条核对',
             'first_checked_at': recorded['checked_at'], 'changed':status.rowcount == 1,
             'stock_after_pick':json.loads(recorded['stock_after_pick']), 'cursor':view.cursor}


def current_choice_evidence(source, choice, view, moment):
    """Re-materialise a withheld spare still listed on the slip for signing.

    Only candidates the slip explicitly withheld for re-verification qualify,
    and only while their recheck cutoff is still open. The stock figure is
    re-derived from the material catalog so the signature does not rest on a
    stale bin balance.
    """
    withheld = {entry['id']: entry for entry in source.get('review_required', ())}
    entry = withheld.get(choice)
    if entry is None:
        return None
    review_by = entry.get('review_by')
    if not isinstance(review_by, str) or not source['as_of'] <= moment.isoformat() < review_by:
        raise InputProblem('handover_outside_current_proof_window', 'choice')
    attributes = material_attributes(view, choice)
    if attributes is None:
        return None
    available = attributes.get('available_units')
    required = entry['evidence'].get('pick_quantity', 1)
    if not isinstance(available, (int, float)) or available < required:
        raise InputProblem('insufficient_pickable_stock', 'choice')
    rebuilt = dict(entry['evidence'], stock_after_pick=available - required,
                   rated_kpa=attributes.get('rated_kpa'),
                   microns=attributes.get('microns'))
    return rebuilt


def material_attributes(view, choice):
    for row in view.records:
        if row.get('kind') == 'cartridge' and row.get('id') == choice:
            return row.get('attributes', {})
    return None



def handover_history(con, principal, scope, cursor):
    query = """SELECT h.cartridge_choice, h.checked_at, h.stock_after_pick
        FROM cartridge_duty_acceptance h JOIN cartridge_receipts r ON r.ticket=h.origin
        WHERE r.scope=? AND r.subject=? AND r.audience=? AND r.cursor=?
        ORDER BY h.checked_at DESC, h.cartridge_choice LIMIT 40"""
    values = con.execute(query, (scope, principal.subject, audience_signature(principal.groups), cursor))
    return [dict(row) | {'stock_after_pick':json.loads(row['stock_after_pick'])} for row in values]



def safety_changed(result, view):
    return any(choice['id'] in view.masked for choice in result.get('pickable_cartridges', ()))


def potential_expiry(result, at):
    deadline = result.get('decision_window', {}).get('earliest_recheck_at')
    return deadline is not None and at.isoformat() >= deadline
