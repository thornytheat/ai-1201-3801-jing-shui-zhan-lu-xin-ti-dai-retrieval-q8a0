from dataclasses import replace
from .contracts import clean_time


def handover_facts(finding, request):
    catalog = finding.candidate.row['attributes']

    identity = finding.candidate.identity
    required = request.facts['units'] if 'units' in request.facts else 1
    pressure_limit = catalog['rated_kpa']
    margin = pressure_limit - request.facts['pressure_kpa']
    remaining = catalog['available_units'] - required
    tolerance = request.facts.get('max_microns', 200) - catalog['microns']
    if remaining == 0:
        note = 'last-bin-balance'
    elif margin < 40:
        note = 'check-peak-operating-pressure'
    else:
        note = 'shelf-release'
    return dict(finding.facts, part_number=identity, stock_after_pick=remaining,
                pressure_headroom_kpa=margin, micron_headroom=tolerance, handover=note)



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


from datetime import timedelta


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
    if not finding.eligible:
        return finding
    closes, explanation = proof_end(finding.candidate.row, request)
    if closes is None:
        return replace(finding, eligible=False, reason=explanation, facts=None)
    payload = dict(finding.facts or {}, proof_expires=closes.isoformat(), proof_boundary=explanation)
    return replace(finding, facts=payload)
