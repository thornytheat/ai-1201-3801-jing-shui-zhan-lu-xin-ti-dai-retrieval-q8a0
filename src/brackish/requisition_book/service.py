import json
from secrets import token_hex
from .contracts import audience_signature, input_signature, same_edition, same_principal, ticket_id
from ..cartridge_message.contracts import InputProblem
from ..cartridge_editions.contracts import ShiftConflict, serialize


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
    if not same_principal(existing, principal) or not same_edition(existing, view):
        raise ShiftConflict('receipt_identity_conflict', head=view.cursor)
    if existing['request_hash'] != input_signature(payload):
        raise ShiftConflict('request_id_reused', head=view.cursor)
    recorded = json.loads(existing['result'])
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
    if stored is not None and same_principal(stored, principal) and same_edition(stored, view):
        saved = json.loads(stored['result'])
        if not safety_changed(saved, view):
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
    limit = source['decision_window']['valid_by_choice'].get(choice)
    if limit is not None and not source['as_of'] <= moment.isoformat() < limit:
        raise InputProblem('handover_outside_current_proof_window', 'choice')
    if choice in view.masked:
        raise ShiftConflict('cartridge_choice_on_operational_hold', head=view.cursor)
    candidates = [entry for entry in source['pickable_cartridges'] if entry['id'] == choice]
    if len(candidates) != 1:
        raise InputProblem('not_on_cartridge_decision', 'choice')
    evidence = candidates[0]['evidence']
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
