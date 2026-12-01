from dataclasses import replace
from datetime import timedelta
from .contracts import PEAK_MARGIN_KPA, clean_time


def handover_facts(finding, request):
    catalog = finding.candidate.row['attributes']

    identity = finding.candidate.identity
    required = request.facts['units'] if 'units' in request.facts else 1
    operating = request.facts['pressure_kpa']
    rated = catalog['rated_kpa']
    peak = finding.facts.get('peak_kpa')
    governing = peak if peak is not None else operating
    margin = rated - governing
    remaining = catalog['available_units'] - required
    tolerance = request.facts.get('max_microns', 200) - catalog['microns']
    if margin <= 0:
        note = 'insufficient-pressure-rating'
    elif remaining == 0:
        note = 'last-bin-balance'
    elif peak is not None and peak > operating:
        # A measured startup surge governs; the spare clears it but the margin is
        # tight. Freeze this choice at stock-on-hand so a smaller bin cannot be
        # signed on the strength of a peak recorded for a larger reserve.
        note = 'peak-surge-release'
    elif margin < PEAK_MARGIN_KPA:
        note = 'check-peak-operating-pressure'
    else:
        note = 'shelf-release'
    payload = dict(finding.facts or {}, part_number=identity, stock_after_pick=remaining,
                   pressure_headroom_kpa=margin, micron_headroom=tolerance, handover=note)
    return payload


def attach_handover(finding, request):
    if not finding.eligible:
        return finding
    facts = handover_facts(finding, request)
    return replace(finding, facts=facts)


def explain_limits(findings):
    descriptions = []
    for inspected in findings:
        if not inspected.eligible:
            descriptions.append(inspected.reason)
    return tuple(sorted(set(descriptions)))


def proof_end(row, request):
    anchor = request.at
    expires = anchor + timedelta(minutes=120)
    event = 'desk-recheck-period'
    that = row.get('attributes', {})
    stops = [('valid_until', row.get('valid_until'), 'published-effective-window')]
    stops.append(('bin_inspection_until', that.get('bin_inspection_until'), 'container-clearance-valid'))
    for field, raw, explanation in stops:
        if raw is None:
            continue
        time = clean_time(raw, field)
        if time is None:
            return None, 'invalid_proof_expiry'
        if time < expires:
            expires, event = time, explanation
    if expires <= anchor:
        return None, event
    return expires, event


def validity_evidence(finding, request):
    closes, explanation = proof_end(finding.candidate.row, request)
    if not finding.eligible:
        # Withheld candidates still record the recheck cutoff so the slip can
        # show how long re-verification has to rescue them.
        facts = dict(finding.facts or {}, review_deadline=None if closes is None else closes.isoformat(),
                     proof_boundary=explanation)
        return replace(finding, facts=facts)
    if closes is None:
        return replace(finding, eligible=False, reason=explanation, facts=None)
    payload = dict(finding.facts or {}, proof_expires=closes.isoformat(), proof_boundary=explanation)
    return replace(finding, facts=payload)


def review_deadline(finding):
    facts = finding.facts or {}
    return facts.get('review_deadline')
