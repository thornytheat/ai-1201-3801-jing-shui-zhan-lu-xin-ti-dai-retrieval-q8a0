from dataclasses import dataclass
from ..cartridge_editions.contracts import fingerprint


@dataclass(frozen=True, slots=True)
class Proof:
    ticket: str
    subject: str
    scope: str
    generation: int
    cursor: int
    safety_epoch: int
    auth_key: str
    request_hash: str


def audience_signature(groups):
    return fingerprint(sorted(groups))


def input_signature(payload):
    safe = dict(payload)
    return fingerprint(safe)


def ticket_id(request, principal, view):
    seed = (request.scope, principal.subject, view.cursor, request.request_id)
    return fingerprint(seed)[:28]


def same_edition(row, view):
    return row['generation'] == view.generation and row['cursor'] == view.cursor and row['safety_epoch'] == view.safety_epoch


def same_material(row, view):
    """The slip still rests on the same catalog, authorization, and hold state.

    Upstream-only `signal` changes (a late pressure peak) advance the edition
    but not the material digest, so the original slip stays signable. Any block
    or catalog mutation moves the safety epoch or the material digest and
    invalidates the slip as before.
    """
    material = view.material_digest
    return (material is not None and row['material_digest'] == material
            and row['safety_epoch'] == view.safety_epoch)


def same_principal(row, principal):
    return row['subject'] == principal.subject and row['audience'] == audience_signature(principal.groups)
