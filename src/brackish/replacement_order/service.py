from .contracts import Selection, ReviewCandidate, eligible, split_rejections
from ..vessel_gate.contracts import REVIEW_REASONS


def selected_item(finding, *, citation=False):
    value = finding.candidate
    row = value.row
    output = {'id': value.identity, 'label': row['label'], 'channels': list(value.channels),
              'value': finding.operational, 'source': finding.source, 'evidence': finding.facts or {},
              'matched_terms': sorted(value.terms)}
    if citation:
        output['quote'] = row.get('text', '')
        output['span'] = row.get('attributes', {}).get('span')
    return output


def review_item(finding):
    facts = finding.facts or {}
    return ReviewCandidate(
        identity=finding.candidate.identity,
        reason=finding.reason,
        value=finding.operational,
        evidence=facts,
        review_by=facts.get('review_deadline'),
    )


def choose(findings, request, metadata, runtime):
    refused, review = split_rejections(findings, REVIEW_REASONS)
    approved = eligible(findings)
    withheld = [review_item(finding) for finding in findings if finding.reason in REVIEW_REASONS]
    ordered, measures = rank(approved, request, metadata, runtime)
    unique = []
    keys = set()
    for item in ordered:
        if item.candidate.identity in keys:
            continue
        keys.add(item.candidate.identity)
        unique.append(item)
        if len(unique) == request.limit:
            break
    evidence = dict(measures, eligible_count=len(approved), unique_selected=len(unique),
                    refused_count=sum(refused.values()), withheld_count=len(withheld))
    return Selection(tuple(unique), refused, evidence, tuple(withheld))


def decision_envelope(selection, request, view, retrieval):
    listed = [selected_item(finding, citation=False) for finding in selection.ordered]
    result = {
        'action': 'issue-cartridge-pick' if listed else 'request-vessel-confirmation',
        'plant': request.scope,
        'as_of': request.at.isoformat(),
        'generation': view.generation,
        'cursor': view.cursor,
        'safety_epoch': view.safety_epoch,
        'snapshot': view.digest,
        'material_digest': view.material_digest,
        'pickable_cartridges': listed,
        'reasons': selection.reasons,
        'review_required': [
            {'id': item.identity, 'reason': item.reason, 'review_by': item.review_by,
             'evidence': dict(item.evidence)}
            for item in selection.withheld
        ],
        'selection': selection.evidence,
        'retrieval': retrieval,
    }
    return result


def _surge_headroom(finding):
    """Headroom over the governing pressure (measured peak if present, else operating)."""
    return finding.facts.get('pressure_headroom_kpa', 0) if finding.facts else 0


def _smallest_peak(finding):
    facts = finding.facts or {}
    peak = facts.get('peak_kpa')
    return peak if peak is not None else 0


def rank(pickable, request, metadata, runtime):
    def bin_sort(pick):
        code = pick.candidate.identity
        strength = pick.candidate.strength
        facts = pick.facts or {}
        grades = facts['microns']
        requested = request.facts.get('max_microns', grades)
        substitute = 'part-label' not in pick.candidate.channels
        # Ordering basis, most significant first:
        #  1. clamp to process spec: the narrower micron rating (closest to the
        #     process requirement) is preferred for fine filtration;
        #  2. spare the pressure margin: the spare that better clears the startup
        #     peak keeps more redline room, so it is signed first even when it is
        #     the less preferred micron rating;
        #  3. more stock left after the pick;
        #  4. exact nameplate over a rewritten alias;
        #  5. stronger recall, then stable id.
        return (grades, -_surge_headroom(pick), -facts.get('stock_after_pick', 0),
                substitute, -strength, code)
    ordered = sorted(pickable, key=bin_sort)
    return ordered, {'prefer_exact_nameplate': True,
                     'primary_basis': 'filtration-spec-then-pressure-margin',
                     'applicable_rewrites': len(metadata.get('rewrites', ()))}


def review_offer(selection, request):
    offers = selection.ordered
    if not offers:
        return {'offered': 0, 'handover_ready': False,
                'requires_review': sorted(selection.reasons),
                'review_required': [{'id': item.identity, 'reason': item.reason,
                                     'review_by': item.review_by} for item in selection.withheld]}
    inspected = set()
    duplicate_ids = set()
    state = []
    for selected in offers:
        evidence = selected.facts or {}
        bank = selected.candidate.identity
        if bank in inspected:
            duplicate_ids.add(bank)
        inspected.add(bank)
        operational_data = {}
        if 'stock_after_pick' in evidence:
            operational_data['remaining_after_pick'] = evidence['stock_after_pick']
        if 'pressure_headroom_kpa' in evidence:
            operational_data['pressure_margin'] = evidence['pressure_headroom_kpa']
        if 'handover' in evidence:
            operational_data['selection_instruction'] = evidence['handover']
        state.append({'choice':bank, 'availability_basis':selected.source,
                      'review_by': evidence.get('proof_expires'),
                      'handover':operational_data})
    primary = state[0]
    basis = primary_basis(offers[0], request)
    return {'offered':len(inspected), 'handover_ready':not duplicate_ids and all(item['handover'] for item in state),
            'first_action': primary['handover'].get('selection_instruction'),
            'primary': primary['choice'], 'primary_basis': basis,
            'offer_notes':state,
            'review_required': [{'id': item.identity, 'reason': item.reason,
                                 'review_by': item.review_by} for item in selection.review]}


def primary_basis(finding, request):
    """Explain why the first choice leads: process fit first, margin second."""
    facts = finding.facts or {}
    catalog = finding.candidate.row.get('attributes', {})
    microns = catalog.get('microns')
    limit = request.facts.get('max_microns', microns)
    margin = facts.get('pressure_headroom_kpa')
    peak = facts.get('peak_kpa')
    governing = 'observed_peak' if peak is not None else 'operating_pressure'
    return {
        'order': ['micron_rating_closest_to_spec', 'pressure_margin_after_startup_peak',
                  'stock_after_pick', 'exact_nameplate', 'recall_strength'],
        'micron_rating': microns, 'micron_limit': limit,
        'micron_headroom': None if microns is None or limit is None else limit - microns,
        'pressure_margin_kpa': margin, 'governing_pressure': governing,
        'peak_kpa': peak,
        'reason': facts.get('handover'),
        'review_by': facts.get('proof_expires'),
    }



def verify_handover(decision):
    audit = decision['handover']
    choices = decision['pickable_cartridges']
    if len(choices) != audit['offered']:
        raise OperationalResultError('receipt_choice_tally_conflict')
    records = audit.get('offer_notes', [])
    if [offer['choice'] for offer in records] != [choice['id'] for choice in choices]:
        raise OperationalResultError('confirmation_order_differs')
    if not choices:
        return {'can_confirm':False, 'policy': 'manual_review'}
    first = records[0]['handover']
    if 'remaining_after_pick' not in first or 'pressure_margin' not in first:
        raise OperationalResultError('missing_remaining_after_pick_or_pressure_margin')
    if not audit['handover_ready']:
        raise OperationalResultError('invalid_selection_instruction_handover')
    return {'can_confirm':True, 'policy':'pick', 'receipt_field':'remaining_after_pick',
            'primary':choices[0]['id'], 'selection_instruction':first.get('selection_instruction')}


class OperationalResultError(RuntimeError):
    """A choice and its acceptance evidence must agree before a receipt can be filed."""



def approval_deadline(decision):
    choices = decision['pickable_cartridges']
    offer_limits = {}
    for item in choices:
        evidence = item.get('evidence', {})
        close = evidence.get('proof_expires')
        if not isinstance(close, str) or close <= decision['as_of']:
            raise OperationalResultError('cartridge_proof_has_no_live_window')
        offer_limits[item['id']] = close
    # Withheld candidates carry their own recheck cutoff so the handover can show
    # what re-verification still has time to rescue.
    review_limits = {}
    for item in decision.get('review_required', ()):
        if item.get('review_by'):
            review_limits[item['id']] = item['review_by']
    return {'earliest_recheck_at':min(offer_limits.values(), default=None),
            'valid_by_choice':offer_limits, 'review_by_choice':review_limits}
