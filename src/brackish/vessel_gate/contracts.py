from dataclasses import dataclass
from ..cartridge_message.contracts import finite, instant, InputProblem


# Pressure headroom (rated - governing pressure) below this is treated as narrow:
# it cannot be signed off unless a live peak-pressure observation covers it.
PEAK_MARGIN_KPA = 40.0

# Attribute spellings accepted for an upstream peak-pressure observation.
PEAK_FIELDS = ('peak_kpa', 'peak_pressure_kpa', 'pressure_peak_kpa')

# Refusal reasons that are withheld for re-verification rather than discarded.
REVIEW_REASONS = frozenset({'pending_peak_verification'})


@dataclass(frozen=True, slots=True)
class Finding:
    candidate: object
    eligible: bool
    reason: str
    operational: float | None = None
    source: str | None = None
    facts: dict | None = None


@dataclass(frozen=True, slots=True)
class PeakObservation:
    kpa: float | None
    status: str            # 'observed' | 'expired' | 'missing'
    source: str | None


def number(attributes, field, *, minimum=0, maximum=1e6):
    result = finite(attributes.get(field))
    if result is None or not minimum <= result <= maximum:
        return None
    return result


def clean_time(raw, field):
    try:
        return instant(raw, field)
    except InputProblem:
        return None


def supports(attributes, required, field):
    values = attributes.get(field)
    if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
        return False
    if isinstance(required, str):
        return required in values
    return set(required).issubset(values)


def inside(minimum, maximum, measure):
    return minimum is not None and maximum is not None and minimum <= measure < maximum


def coverage(expected, proposed):
    if not expected:
        return True
    if not isinstance(proposed, (list, tuple)):
        return False
    return set(expected).issubset(item for item in proposed if isinstance(item, str))


def private_groups(row):
    return frozenset(row.get('groups', ()))


def relevant_rows(records, request, *, kind, target=None):
    for row in records:
        if (row['kind'] == kind and row['scope'] in (request.scope, 'global') and
                (target is None or row.get('target') == target)):
            yield row


def peak_value(row):
    """Read the observed startup peak from an upstream `signal` body."""
    attributes = row.get('attributes') or {}
    if not isinstance(attributes, dict):
        return None
    for field in PEAK_FIELDS:
        value = finite(attributes.get(field))
        if value is not None and 0 < value <= 5000:
            return value
    return None


def observe_peak(records, scope, target, at):
    """Resolve the worst live startup-pressure peak for one cartridge.

    A `signal` row counts only while its half-open validity window covers
    ``at``; a row whose window has already closed is *expired* and caps
    nothing. Signals address a cartridge directly or the whole pump room
    (``target`` equal to the scope). The highest live peak wins, so any known
    surge constrains signability. When no row is live the status says whether
    a stale observation existed (``expired``) or none at all (``missing``) so
    the caller can explain the refusal.
    """
    when = at.isoformat()
    live = []
    stale = []
    for row in records:
        if row.get('kind') != 'signal':
            continue
        if row.get('target') not in (target, scope):
            continue
        if row.get('scope') not in (scope, 'global'):
            continue
        value = peak_value(row)
        if value is None:
            continue
        start = row.get('valid_from', '')
        end = row.get('valid_until', '9999')
        if start <= when < end:
            live.append((value, row.get('id')))
        elif end <= when:
            stale.append((value, row.get('id')))
    if live:
        value, origin = max(live, key=lambda pair: (pair[0], pair[1] or ''))
        return PeakObservation(value, 'observed', origin)
    if stale:
        return PeakObservation(None, 'expired', max(stale)[1])
    return PeakObservation(None, 'missing', None)


def pressure_facts(evidence, catalog, request_facts, observation):
    """Operational pressure evidence shared by signable and review findings."""
    facts = dict(evidence or {})
    operating = request_facts['pressure_kpa']
    rated = number(catalog, 'rated_kpa', minimum=1, maximum=5000)
    peak = observation.kpa
    governing = peak if peak is not None else operating
    facts.update(rated_kpa=rated, operating_pressure_kpa=operating,
                 pressure_headroom_kpa=None if rated is None else rated - governing,
                 peak_kpa=peak, peak_status=observation.status, peak_source=observation.source,
                 available_units=number(catalog, 'available_units', maximum=10000))
    return facts


def signoff_problem(evidence, observation):
    """Re-check signability of a stored choice against the live peak reading.

    Mirrors the decision-time surge gate so a choice frozen onto a slip cannot be
    signed once a later observation contradicts it. A rated pressure at or below
    a live peak fails outright; a narrow headroom with no live peak is withheld
    for re-verification; an over-spec aperture is refused.
    """
    if not isinstance(evidence, dict):
        return 'nameplate_incomplete'
    rated = evidence.get('rated_kpa')
    operating = evidence.get('operating_pressure_kpa')
    if rated is None or operating is None:
        return 'nameplate_incomplete'
    peak = observation.kpa
    if peak is not None and rated <= peak:
        return 'insufficient_pressure_rating'
    if peak is None and rated - operating < PEAK_MARGIN_KPA:
        return 'pending_peak_verification'
    microns = evidence.get('microns')
    limit = evidence.get('max_microns')
    if microns is not None and limit is not None and microns > limit:
        return 'filtration_spec_mismatch'
    return None

