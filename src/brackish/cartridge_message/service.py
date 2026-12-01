import re
from datetime import datetime, timezone
from dataclasses import replace
from .contracts import InputProblem, Request, checked_facts, instant, key, tokenize


def parse(payload, fields, *, clock=None):
    if not isinstance(payload, dict):
        raise InputProblem('expected_object', 'request')
    allowed = {'text', 'subject', 'plant', 'at', 'facts', 'limit', 'conversation', 'request_id'}
    if extra := sorted(payload.keys() - allowed):
        raise InputProblem('unknown_request_field', extra[0])
    text = payload.get('text', '')
    if not isinstance(text, str) or len(text) > 1000:
        raise InputProblem('invalid_query_length', 'text')
    scope = key(payload.get('plant'), 'plant')
    subject = key(payload.get('subject'), 'subject')
    at = instant(payload['at']) if 'at' in payload else (clock or datetime.now(timezone.utc))
    limit = payload.get('limit', 5)
    if type(limit) is not int or not 1 <= limit <= 30:
        raise InputProblem('limit_out_of_range', 'limit')
    conversation = payload.get('conversation')
    request_id = payload.get('request_id')
    if conversation is not None:
        key(conversation, 'conversation')
    if request_id is not None:
        key(request_id, 'request_id')
    facts = checked_facts(payload.get('facts', {}), fields)
    apply_operational_fact_limits(facts, at)
    return Request(
        text, subject, scope, at, tokenize(text),
        facts,
        limit, conversation, request_id,
    )


def with_context(current, earlier_text):
    inherited = tuple(term for term in tokenize(earlier_text) if not term.excluded)
    return replace(current, terms=(*inherited, *current.terms))


def eligible_terms(request):
    forbidden = {term.value for term in request.terms if term.excluded}
    included = tuple(dict.fromkeys(term.value for term in request.terms if not term.excluded))
    return tuple(part for part in included if part not in forbidden), forbidden


def apply_operational_fact_limits(facts, moment):
    pressure_kpa = facts.get('pressure_kpa')
    if pressure_kpa is not None and not 1 <= pressure_kpa <= 5000:
        raise InputProblem('outside_pressure_kpa_range', 'pressure_kpa')
    units = facts.get('units')
    if units is not None and not 1 <= units <= 10000:
        raise InputProblem('outside_units_range', 'units')
    max_microns = facts.get('max_microns')
    if max_microns is not None and not 0.01 <= max_microns <= 1000:
        raise InputProblem('outside_max_microns_range', 'max_microns')
    if 'connector' in facts and not re.fullmatch(r'[a-z]{2}\d{1,3}', facts['connector']):
        raise InputProblem('housing_connector_notation', 'connector')
    if 'units' in facts and not facts['units'].is_integer():
        raise InputProblem('requires_whole_pieces', 'units')


def classified_intent(request):
    return 'serial' if any(part.value.startswith('fx-') for part in request.terms) else 'description'
