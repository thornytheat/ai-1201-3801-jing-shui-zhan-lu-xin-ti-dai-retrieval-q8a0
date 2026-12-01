from dataclasses import dataclass
from hashlib import sha256
from math import isfinite


@dataclass(frozen=True, slots=True)
class Selection:
    ordered: tuple
    reasons: dict
    evidence: dict
    withheld: tuple = ()

    @property
    def review(self):
        return self.withheld


@dataclass(frozen=True, slots=True)
class ReviewCandidate:
    identity: str
    reason: str
    value: float | None
    evidence: dict
    review_by: str | None


@dataclass(frozen=True, slots=True)
class Principal:
    subject: str
    groups: frozenset[str]
    operator: bool = False


def safe_scalar(raw, default=0):
    if type(raw) not in (int, float):
        return default
    try:
        return raw if isfinite(raw) and abs(raw) <= 1e9 else default
    except OverflowError:
        return default


def assignment_key(*atoms):
    material = bytearray()
    for atom in atoms:
        part = str(atom).encode('utf-8')
        material.extend(len(part).to_bytes(4, 'big'))
        material.extend(part)
    return sha256(material).hexdigest()


def list_rejections(findings):
    result = {}
    for finding in findings:
        if not finding.eligible:
            code = finding.reason
            result[code] = result.get(code, 0) + 1
    return result


def split_rejections(findings, review_reasons):
    """Separate hard refusals from candidates withheld for re-verification.

    Withheld candidates still block automatic issue (the action stays a
    confirmation request) but are reported under ``review`` with their
    recheck deadline rather than summarised as ordinary refusals.
    """
    refused = {}
    review = {}
    for finding in findings:
        if finding.eligible:
            continue
        if finding.reason in review_reasons:
            review[finding.reason] = review.get(finding.reason, 0) + 1
        else:
            refused[finding.reason] = refused.get(finding.reason, 0) + 1
    return refused, review


def eligible(findings):
    return [finding for finding in findings if finding.eligible]


def triplet(row):
    return (row.candidate.identity, row.candidate.strength, row.operational or 0)


def category(finding, name):
    value = finding.candidate.row.get('attributes', {}).get(name)
    return value if isinstance(value, str) and value else 'unclassified'
