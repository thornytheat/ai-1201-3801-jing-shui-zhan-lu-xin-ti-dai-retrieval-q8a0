from .contracts import Selection, eligible, list_rejections, triplet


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


def choose(findings, request, metadata, runtime):
    rejections = list_rejections(findings)
    approved = eligible(findings)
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
    evidence = dict(measures, eligible_count=len(approved), unique_selected=len(unique))
    return Selection(tuple(unique), rejections, evidence)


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
        'pickable_cartridges': listed,
        'reasons': selection.reasons,
        'selection': selection.evidence,
        'retrieval': retrieval,
    }
    return result


def rank(pickable, request, metadata, runtime):
    def bin_sort(pick):
        code, strength, surplus = triplet(pick)
        grades = pick.facts['microns']
        requested = request.facts.get('max_microns', grades)
        substitute = 'part-label' not in pick.candidate.channels
        return substitute, requested - grades, surplus, -strength, code
    ordered = sorted(pickable, key=bin_sort)
    return ordered, {'prefer_exact_nameplate': True, 'applicable_rewrites': len(metadata.get('rewrites', ())) }


def review_offer(selection, request):
    offers = selection.ordered
    if not offers:
        return {'offered': 0, 'handover_ready': False, 'requires_review': sorted(selection.reasons)}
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
        state.append({'choice':bank, 'availability_basis':selected.source, 'handover':operational_data})
    return {'offered':len(inspected), 'handover_ready':not duplicate_ids and all(item['handover'] for item in state),
            'first_action': state[0]['handover'].get('selection_instruction'), 'offer_notes':state}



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
    return {'earliest_recheck_at':min(offer_limits.values(), default=None), 'valid_by_choice':offer_limits}
