from .handover import attach_handover, validity_evidence
from .contracts import (PEAK_MARGIN_KPA, Finding, number, observe_peak,
                        pressure_facts, private_groups, supports)
from ..membrane_postings.contracts import reachable


def admit(candidate, view, request, groups):
    row = candidate.row
    if candidate.identity in view.masked:
        return Finding(candidate, False, 'operational_hold')
    if not reachable(row, request):
        return Finding(candidate, False, 'outside_effective_scope')
    required = private_groups(row)
    if required and required.isdisjoint(groups):
        return Finding(candidate, False, 'restricted_material')
    attributes = row.get('attributes', {})
    reason, value, evidence = check(attributes, request.facts, request.at)
    if reason:
        return Finding(candidate, False, reason)
    observation = observe_peak(view.records, request.scope, candidate.identity, request.at)
    reason, evidence = surge_gate(attributes, request.facts, evidence, observation)
    facts = pressure_facts(evidence, attributes, request.facts, observation)
    if reason:
        facts['review_reason'] = reason
        return Finding(candidate, False, reason, facts=facts)
    value = facts['pressure_headroom_kpa']
    return attach_handover(Finding(candidate, True, 'admissible', value, 'catalog', facts), request)


def surge_gate(catalog, facts, evidence, observation):
    """Apply startup-peak signability on top of the catalog pressure rating.

    A spare whose rated pressure does not clear a known live peak is never
    signable. A spare with a narrow headroom cannot be signed while the peak
    observation is missing or expired, and is held for re-verification.
    """
    rated = number(catalog, 'rated_kpa', minimum=1, maximum=5000)
    operating = facts['pressure_kpa']
    peak = observation.kpa
    if peak is not None and rated is not None and rated <= peak:
        return 'insufficient_pressure_rating', evidence
    governing = max(operating, peak) if peak is not None else operating
    if peak is None and rated is not None and rated - governing < PEAK_MARGIN_KPA:
        return 'pending_peak_verification', evidence
    return None, evidence


def evaluate(candidates, view, request, groups):
    return [validity_evidence(admit(candidate, view, request, groups), request) for candidate in candidates]


def check(catalog, facts, at):
    interface = facts.get('connector')
    process = facts.get('medium')
    pressure = facts.get('pressure_kpa')
    if not interface or not process or pressure is None:
        return 'nameplate_incomplete', None, None
    if catalog.get('connector') != interface:
        return 'housing_interface_mismatch', None, None
    if not supports(catalog, process, 'approved_media'):
        return 'medium_not_certified', None, None
    cap = number(catalog, 'rated_kpa', minimum=1, maximum=5000)
    if cap is None or not 0 < pressure <= cap:
        return 'insufficient_pressure_rating', None, None
    stock = number(catalog, 'available_units', maximum=10000)
    required = facts.get('units', 1)
    if stock is None or int(required) != required or not 1 <= required <= stock:
        return 'insufficient_pickable_stock', None, None
    micron = number(catalog, 'microns', minimum=.01, maximum=1000)
    limit = facts.get('max_microns', 200)
    if micron is None or micron > limit:
        return 'filtration_spec_mismatch', None, None
    return None, cap - pressure, {'connector': interface, 'pick_quantity': int(required),
                                 'microns': micron, 'max_microns': limit}



def duty_review(findings, request):
    count = {}
    for finding in findings:
        if not finding.eligible:
            count[finding.reason] = count.get(finding.reason, 0) + 1
    result = {'observed':len(findings), 'admissible':len(findings)-sum(count.values())}
    if result['admissible']:
        return result
    missing = []
    intake = request.facts
    if 'connector' not in intake:
        missing.append('connector')
    if 'medium' not in intake:
        missing.append('medium')
    if 'pressure_kpa' not in intake:
        missing.append('pressure_kpa')
    highest = min(count, key=lambda reason: (-count[reason], reason), default='no_live_candidate')
    result.update(top_blocker=highest, unresolved_fields=missing, operator_action='请拍下滤筒接口和压力牌，附原介质标签')
    return result
