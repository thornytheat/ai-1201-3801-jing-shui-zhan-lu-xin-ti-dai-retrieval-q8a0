from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace

import pytest

from brackish.desk import Desk
from brackish.cartridge_editions.contracts import ShiftConflict
from brackish.cartridge_message.contracts import InputProblem


def test_same_request_replays_receipt_after_restart(desk, payload, principal):
    original = desk.query(payload, principal)
    reopened = Desk(desk.editions.path)
    later = reopened.query(deepcopy(payload), principal)
    assert later == original
    restored = reopened.receipt(later['receipt'], payload['plant'], principal)
    assert restored['pickable_cartridges'] == original['pickable_cartridges']


def test_ticket_cannot_cross_audience_or_subject(desk, payload, principal):
    ticket = desk.query(payload, principal)['receipt']
    guest = replace(principal, groups=frozenset())
    outsider = replace(principal, subject='shift-visitor')
    for person in (guest, outsider):
        with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
            desk.receipt(ticket, payload['plant'], person)
    assert desk.activity(payload['plant'], outsider)['counts'] == {}


def test_changed_generation_invalidates_materialized_receipt(desk, payload, principal, incident):
    decision = desk.query(payload, principal)
    desk.publish(incident)
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.receipt(decision['receipt'], payload['plant'], principal)
    revised = desk.query(payload, principal)
    assert revised['receipt'] != decision['receipt']
    assert revised['cursor'] == 2
    assert revised['generation'] == 2


def test_idempotency_key_rejects_different_query_in_same_generation(desk, payload, principal):
    desk.query(payload, principal)
    with pytest.raises(ShiftConflict, match='request_id_reused'):
        desk.query(dict(payload, text='another time'), principal)
    assert sum(desk.activity(payload['plant'], principal)['counts'].values()) == 1


def test_concurrent_receipt_retries_produce_one_business_action(desk, payload, principal):
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: desk.query(payload, principal), range(8)))
    tickets = {entry['receipt'] for entry in results}
    assert len(tickets) == 1
    assert sum(desk.activity(payload['plant'], principal)['counts'].values()) == 1


def test_independent_queries_do_not_share_operational_candidates(desk, payload, principal):
    single = desk.query(payload, principal)
    other = dict(payload, request_id='another-realm', **{'plant':'separate-branch'})
    outside = desk.query(other, principal)
    replay = desk.query(payload, principal)
    assert 'cartridge-001' not in {row['id'] for row in outside['pickable_cartridges']}
    assert replay == single
    assert outside['receipt'] != single['receipt']
