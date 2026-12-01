from datetime import datetime, timedelta

import pytest

from brackish.desk import Desk
from brackish.replacement_order.contracts import Principal
from brackish.cartridge_message.contracts import InputProblem

CLOCK = datetime.fromisoformat('2030-06-05T14:00:00+00:00')
SCOPE = 'delta-intake'
SUBJECT = 'duty-operator'


def _cartridge(identity, microns, rated, stock=12):
    return {'id': identity, 'kind': 'cartridge', 'op': 'put', 'body': {
        'label': f'FX-120 cartridge {identity}', 'text': 'CX10 diffuse inlet',
        'scope': SCOPE, 'attributes': {
            'connector': 'cx10', 'approved_media': ['brackish', 'utility-water'],
            'rated_kpa': rated, 'available_units': stock, 'microns': microns}}}


def _peak(identity, kpa, *, start='2030-06-05T00:00:00Z', end='2030-06-06T00:00:00Z'):
    body = {'scope': SCOPE, 'target': SCOPE, 'attributes': {'peak_kpa': kpa}}
    if start is not None:
        body['valid_from'] = start
    if end is not None:
        body['valid_until'] = end
    return {'id': identity, 'kind': 'signal', 'op': 'put', 'body': body}


def _build(desk, changes):
    desk.publish({'publication': 'opening', 'expected_cursor': 0, 'changes': changes})
    return desk


def _ask(desk, principal, *, pressure=420, max_microns=60, request_id='round', limit=5):
    return desk.query({
        'text': 'FX-120', 'subject': principal.subject, 'plant': SCOPE, 'at': CLOCK.isoformat(),
        'facts': {'connector': 'cx10', 'medium': 'brackish', 'pressure_kpa': pressure,
                  'units': 2, 'max_microns': max_microns},
        'limit': limit, 'request_id': request_id}, principal)


def _principal():
    return Principal(SUBJECT, frozenset(('cartridge-desk',)), True)


def test_narrow_margin_without_live_peak_is_withheld_not_issued(tmp_path):
    desk = _build(Desk(tmp_path / 's.sqlite'),
                  [_cartridge('fine', 10, 440), _cartridge('coarse', 40, 700)])
    principal = _principal()
    receipt = _ask(desk, principal)
    assert receipt['action'] == 'issue-cartridge-pick'
    assert [row['id'] for row in receipt['pickable_cartridges']] == ['coarse']
    withheld = {row['id']: row for row in receipt['review_required']}
    assert withheld['fine']['reason'] == 'pending_peak_verification'
    assert withheld['fine']['review_by'] == receipt['decision_window']['review_by_choice']['fine']
    assert receipt['handover']['primary'] == 'coarse'


def test_live_peak_within_rating_makes_narrow_fine_filter_signable_and_first(tmp_path):
    desk = Desk(tmp_path / 's.sqlite')
    _build(desk, [_cartridge('fine', 10, 440), _cartridge('coarse', 40, 700), _peak('pump', 430)])
    receipt = _ask(desk, _principal())
    assert receipt['action'] == 'issue-cartridge-pick'
    lead = receipt['pickable_cartridges'][0]
    assert lead['id'] == 'fine'
    assert lead['evidence']['pressure_headroom_kpa'] == 10
    assert lead['evidence']['peak_kpa'] == 430
    assert lead['evidence']['peak_status'] == 'observed'
    assert receipt['review_required'] == []


def test_rating_below_known_peak_is_refused(tmp_path):
    desk = Desk(tmp_path / 's.sqlite')
    _build(desk, [_cartridge('fine', 10, 440), _cartridge('coarse', 40, 700), _peak('pump', 470)])
    receipt = _ask(desk, _principal())
    assert 'fine' not in {row['id'] for row in receipt['pickable_cartridges']}
    assert 'fine' not in {row['id'] for row in receipt['review_required']}
    assert receipt['reasons'].get('insufficient_pressure_rating') == 1
    assert 'fine' not in str(receipt['reasons'])


def test_expired_peak_is_treated_as_missing_for_narrow_candidates(tmp_path):
    desk = Desk(tmp_path / 's.sqlite')
    _build(desk, [_cartridge('fine', 10, 440), _cartridge('coarse', 40, 700),
                  _peak('pump', 430, end='2030-06-05T13:00:00Z')])
    receipt = _ask(desk, _principal())
    withheld = {row['id']: row for row in receipt['review_required']}
    assert withheld['fine']['reason'] == 'pending_peak_verification'
    assert withheld['fine']['evidence']['peak_status'] == 'expired'
    assert 'coarse' in {row['id'] for row in receipt['pickable_cartridges']}


def test_aperture_over_max_microns_is_refused_even_with_surge(tmp_path):
    desk = Desk(tmp_path / 's.sqlite')
    _build(desk, [_cartridge('fine', 10, 520), _peak('pump', 500)])
    receipt = _ask(desk, _principal(), max_microns=5)
    assert receipt['action'] == 'request-vessel-confirmation'
    assert receipt['reasons'].get('filtration_spec_mismatch') == 1


def test_late_peak_overturns_primary_but_original_slip_still_signs_compliant_spare(tmp_path):
    desk = Desk(tmp_path / 's.sqlite')
    _build(desk, [_cartridge('fine', 10, 520), _cartridge('coarse', 40, 700), _peak('pump', 500)])
    principal = _principal()
    receipt = _ask(desk, principal, request_id='before')
    assert receipt['pickable_cartridges'][0]['id'] == 'fine'
    slip = receipt['receipt']

    desk.publish({'publication': 'late-peak', 'expected_cursor': 1, 'changes': [_peak('pump-2', 540)]})
    revised = _ask(desk, principal, request_id='after')
    assert revised['pickable_cartridges'][0]['id'] == 'coarse'
    assert revised['reasons'].get('insufficient_pressure_rating') == 1

    signed = desk.handover(slip, SCOPE, {'choice': 'coarse'}, principal,
                           clock=CLOCK + timedelta(minutes=30))
    assert signed['changed']
    with pytest.raises(InputProblem, match='insufficient_pressure_rating'):
        desk.handover(slip, SCOPE, {'choice': 'fine'}, principal, clock=CLOCK + timedelta(minutes=30))


def test_late_peak_rescues_withheld_fine_filter_on_original_slip(tmp_path):
    desk = Desk(tmp_path / 's.sqlite')
    _build(desk, [_cartridge('fine', 10, 440), _cartridge('coarse', 40, 700)])
    principal = _principal()
    receipt = _ask(desk, principal, request_id='before')
    assert receipt['pickable_cartridges'][0]['id'] == 'coarse'
    assert receipt['review_required'][0]['id'] == 'fine'
    slip = receipt['receipt']

    desk.publish({'publication': 'late-peak', 'expected_cursor': 1, 'changes': [_peak('pump', 425)]})
    signed = desk.handover(slip, SCOPE, {'choice': 'fine'}, principal, clock=CLOCK + timedelta(minutes=30))
    assert signed['changed']
    assert signed['stock_after_pick'] == 10


def test_withheld_rescue_still_refused_when_late_peak_exceeds_rating(tmp_path):
    desk = Desk(tmp_path / 's.sqlite')
    _build(desk, [_cartridge('fine', 10, 440), _cartridge('coarse', 40, 700)])
    principal = _principal()
    slip = _ask(desk, principal, request_id='before')['receipt']
    desk.publish({'publication': 'late-peak', 'expected_cursor': 1, 'changes': [_peak('pump', 460)]})
    with pytest.raises(InputProblem, match='insufficient_pressure_rating'):
        desk.handover(slip, SCOPE, {'choice': 'fine'}, principal, clock=CLOCK + timedelta(minutes=30))


def test_catalog_change_still_invalidates_slip(tmp_path):
    desk = Desk(tmp_path / 's.sqlite')
    _build(desk, [_cartridge('coarse', 40, 700)])
    principal = _principal()
    slip = _ask(desk, principal, request_id='before')['receipt']
    desk.publish({'publication': 'reprice', 'expected_cursor': 1,
                  'changes': [_cartridge('coarse', 40, 650)]})
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.handover(slip, SCOPE, {'choice': 'coarse'}, principal, clock=CLOCK + timedelta(minutes=30))


def test_handover_states_primary_basis_and_each_review_deadline(tmp_path):
    desk = Desk(tmp_path / 's.sqlite')
    _build(desk, [_cartridge('fine', 10, 440), _cartridge('coarse', 40, 700), _peak('pump', 430)])
    receipt = _ask(desk, _principal())
    basis = receipt['handover']['primary_basis']
    primary = receipt['pickable_cartridges'][0]['id']
    assert basis['order'][0] == 'micron_rating_closest_to_spec'
    assert basis['order'][1] == 'pressure_margin_after_startup_peak'
    assert basis['review_by'] == receipt['decision_window']['valid_by_choice'][primary]
    assert receipt['decision_window']['review_by_choice'] == {
        row['id']: row['review_by'] for row in receipt['review_required']}
