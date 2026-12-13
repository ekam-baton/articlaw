"""Sensitivity classes and the routing policy gate (MS sections 5 and 6.4, T-005). R3 tier.

Rule of the module: FAIL CLOSED. Anything unknown, malformed, mismatched or unrecorded is denied.
``decide_route`` never raises for bad input; it returns a denied ``Decision``. ``PolicyGate``
refuses to hand out an allowed decision unless its audit event was written.

Decision table (``decide_route``):

==================  ========  =====================================================
sensitivity         locality  result
==================  ========  =====================================================
any                 LOCAL     allow (local processing is the default)
PUBLIC              REMOTE    allow
INTERNAL            REMOTE    allow only with a valid approval   (proposed D-033)
CLIENT_CONFIDENTIAL REMOTE    allow only with a valid approval
unknown / invalid   any       deny
any                 unknown   deny
==================  ========  =====================================================

An approval is valid only if it binds exactly to this job, this provider and the SHA-256 of the
exact redacted payload being sent. Change any of the three and it is void. This module does not
expire approvals (an open proposal, see the T-005 handoff).

Providers: ``register_provider`` refuses a LOCAL label on a non-loopback endpoint (D-013). It
never resolves DNS: only the literal host ``localhost`` and loopback IP literals count as
loopback. A name that merely resolves to 127.0.0.1 is not trusted, because DNS can change later.

No decision or audit event contains document content, the payload, or the provider's URL.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Final, TypeGuard
from urllib.parse import urlsplit

from core.audit import AuditEntry, AuditLog

__all__ = [
    "Approval",
    "Decision",
    "Locality",
    "PolicyAuditError",
    "PolicyDenied",
    "PolicyError",
    "PolicyGate",
    "ProviderRegistration",
    "Reason",
    "Sensitivity",
    "Verdict",
    "decide_route",
    "fallback_permitted",
    "is_loopback_endpoint",
    "register_provider",
]

_NAME_RE: Final = re.compile(r"[a-z][a-z0-9_.\-]{0,31}", re.ASCII)
_JOB_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,63}", re.ASCII)
_HASH_RE: Final = re.compile(r"[0-9a-f]{64}", re.ASCII)
_APPROVAL_DOMAIN: Final = b"articlaw-approval-v1\n"
_PROVIDER_DOMAIN: Final = b"articlaw-provider-v1\n"


class PolicyError(Exception):
    """Base class for policy failures. Messages never include payloads or endpoints."""


class PolicyDenied(PolicyError):  # noqa: N818  (name fixed by MS 6.6 error taxonomy)
    def __init__(self, decision: Decision) -> None:
        super().__init__(f"policy denied: {decision.reason.value}")
        self.decision = decision


class PolicyAuditError(PolicyError):
    """The decision could not be recorded in the audit log, so nothing is allowed."""


class Sensitivity(Enum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CLIENT_CONFIDENTIAL = "client_confidential"


class Locality(Enum):
    LOCAL = "local"
    REMOTE = "remote"


class Verdict(Enum):
    ALLOW = "allow"
    DENY = "deny"


class Reason(Enum):
    ALLOW_LOCAL = "allow_local"
    ALLOW_PUBLIC_REMOTE = "allow_public_remote"
    ALLOW_APPROVED_REMOTE = "allow_approved_remote"
    DENY_UNKNOWN_SENSITIVITY = "deny_unknown_sensitivity"
    DENY_UNKNOWN_LOCALITY = "deny_unknown_locality"
    DENY_INVALID_REQUEST = "deny_invalid_request"
    DENY_APPROVAL_REQUIRED = "deny_approval_required"
    DENY_APPROVAL_INVALID = "deny_approval_invalid"
    DENY_APPROVAL_JOB = "deny_approval_job"
    DENY_APPROVAL_PROVIDER = "deny_approval_provider"
    DENY_APPROVAL_PAYLOAD = "deny_approval_payload"


_ALLOW_REASONS: Final = frozenset(
    {Reason.ALLOW_LOCAL, Reason.ALLOW_PUBLIC_REMOTE, Reason.ALLOW_APPROVED_REMOTE}
)


@dataclass(frozen=True, slots=True)
class Approval:
    """Human approval of ONE exact redacted payload going to ONE provider for ONE job."""

    job_id: str
    provider: str
    payload_sha256: str
    approver: str
    approved_at: datetime

    def __post_init__(self) -> None:
        if not _is_job_id(self.job_id):
            raise ValueError("invalid job_id")
        if not _is_name(self.provider):
            raise ValueError("invalid provider name")
        if not _is_hash(self.payload_sha256):
            raise ValueError("invalid payload hash")
        if not _is_name(self.approver):
            raise ValueError("invalid approver")
        moment = self.approved_at
        if type(moment) is not datetime or moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError("approved_at must be a timezone-aware datetime")

    def fingerprint(self) -> str:
        """Hash identifying this approval (for the audit log). Contains no payload."""
        stamp = self.approved_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        material = "\n".join(
            (self.job_id, self.provider, self.payload_sha256, self.approver, stamp)
        )
        return hashlib.sha256(_APPROVAL_DOMAIN + material.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class Decision:
    verdict: Verdict
    reason: Reason
    sensitivity: Sensitivity | None = None
    locality: Locality | None = None
    job_id: str | None = None
    provider: str | None = None
    payload_sha256: str | None = None
    approval_fingerprint: str | None = None

    def __post_init__(self) -> None:
        if (self.verdict is Verdict.ALLOW) != (self.reason in _ALLOW_REASONS):
            raise ValueError("verdict and reason disagree")

    @property
    def allowed(self) -> bool:
        return self.verdict is Verdict.ALLOW and self.reason in _ALLOW_REASONS


def _is_job_id(value: object) -> TypeGuard[str]:
    return type(value) is str and _JOB_RE.fullmatch(value) is not None


def _is_name(value: object) -> TypeGuard[str]:
    return type(value) is str and _NAME_RE.fullmatch(value) is not None


def _is_hash(value: object) -> TypeGuard[str]:
    return type(value) is str and _HASH_RE.fullmatch(value) is not None


def decide_route(
    sensitivity: object,
    provider_locality: object,
    approval: object = None,
    *,
    job_id: object,
    provider: object,
    payload_sha256: object,
) -> Decision:
    """Decide whether this exact payload may go to this provider. Total: never raises, fails closed.

    ``payload_sha256`` is the hash of the exact (redacted) payload about to be sent.
    """
    if type(sensitivity) is not Sensitivity:
        return Decision(Verdict.DENY, Reason.DENY_UNKNOWN_SENSITIVITY)
    if type(provider_locality) is not Locality:
        return Decision(Verdict.DENY, Reason.DENY_UNKNOWN_LOCALITY, sensitivity=sensitivity)
    if not (_is_job_id(job_id) and _is_name(provider) and _is_hash(payload_sha256)):
        return Decision(
            Verdict.DENY,
            Reason.DENY_INVALID_REQUEST,
            sensitivity=sensitivity,
            locality=provider_locality,
        )

    def make(verdict: Verdict, reason: Reason, fingerprint: str | None = None) -> Decision:
        return Decision(
            verdict,
            reason,
            sensitivity=sensitivity,
            locality=provider_locality,
            job_id=job_id,
            provider=provider,
            payload_sha256=payload_sha256,
            approval_fingerprint=fingerprint,
        )

    if provider_locality is Locality.LOCAL:
        return make(Verdict.ALLOW, Reason.ALLOW_LOCAL)
    if sensitivity is Sensitivity.PUBLIC:
        return make(Verdict.ALLOW, Reason.ALLOW_PUBLIC_REMOTE)

    # INTERNAL and CLIENT_CONFIDENTIAL going to a REMOTE provider need a binding approval.
    if approval is None:
        return make(Verdict.DENY, Reason.DENY_APPROVAL_REQUIRED)
    if type(approval) is not Approval:
        return make(Verdict.DENY, Reason.DENY_APPROVAL_INVALID)
    if approval.job_id != job_id:
        return make(Verdict.DENY, Reason.DENY_APPROVAL_JOB)
    if approval.provider != provider:
        return make(Verdict.DENY, Reason.DENY_APPROVAL_PROVIDER)
    if approval.payload_sha256 != payload_sha256:
        return make(Verdict.DENY, Reason.DENY_APPROVAL_PAYLOAD)
    return make(Verdict.ALLOW, Reason.ALLOW_APPROVED_REMOTE, approval.fingerprint())


def fallback_permitted(primary: object, fallback: object) -> bool:
    """Fallback chains may go LOCAL -> LOCAL only (MS 6.4). Everything else is refused."""
    return primary is Locality.LOCAL and fallback is Locality.LOCAL


# ------------------------------------------------------------------ provider registration


def is_loopback_endpoint(base_url: object) -> bool:
    """True only for http(s) URLs whose host is ``localhost`` or a loopback IP literal.

    No DNS lookup is done. Hostnames other than ``localhost``, numeric shortcuts such as
    ``2130706433`` or ``0x7f.1``, userinfo tricks, IPv6 zone ids and unparsable URLs are all
    treated as NOT loopback.
    """
    if type(base_url) is not str or not base_url or len(base_url) > 2048:
        return False
    if not base_url.isascii() or any(
        ch.isspace() or ord(ch) < 0x20 or ch == "\\" for ch in base_url
    ):
        return False
    try:
        parts = urlsplit(base_url)
        _ = parts.port  # raises ValueError for an invalid port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or parts.hostname is None:
        return False
    host = parts.hostname.rstrip(".").lower()
    if "%" in host:
        return False
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


@dataclass(frozen=True, slots=True)
class ProviderRegistration:
    """A provider whose label has been checked. Holds no URL, to keep it out of logs."""

    name: str
    locality: Locality

    def fingerprint(self) -> str:
        return hashlib.sha256(_PROVIDER_DOMAIN + self.name.encode("ascii")).hexdigest()


def register_provider(
    name: object, declared_locality: object, base_url: object = None
) -> ProviderRegistration:
    """Validate a provider label at registration. Raises ``PolicyError`` if it is not credible.

    - LOCAL needs either no endpoint (a controlled local process) or a loopback endpoint.
    - REMOTE needs an endpoint. A REMOTE label on a loopback endpoint is allowed (stricter).
    """
    if not _is_name(name):
        raise PolicyError("invalid provider name")
    if type(declared_locality) is not Locality:
        raise PolicyError("unknown provider locality")
    if declared_locality is Locality.LOCAL:
        if base_url is not None and not is_loopback_endpoint(base_url):
            raise PolicyError("provider labelled LOCAL has a non-loopback endpoint")
    elif base_url is None:
        raise PolicyError("a REMOTE provider needs an endpoint")
    return ProviderRegistration(name=name, locality=declared_locality)


# ------------------------------------------------------------------ audited gate


class PolicyGate:
    """Runs ``decide_route`` and writes one audit event per decision, without content."""

    def __init__(self, audit: AuditLog, *, actor: str = "policy") -> None:
        if not _is_name(actor):
            raise ValueError("invalid actor")
        self._audit = audit
        self._actor = actor

    def record_approval(self, approval: Approval) -> AuditEntry:
        """Audit that a human granted ``approval``. Call when the approval is created."""
        if type(approval) is not Approval:
            raise PolicyError("not an approval")
        try:
            return self._audit.append(
                {
                    "actor": approval.approver,
                    "action": "policy.approval.granted",
                    "job_id": approval.job_id,
                    "object_hashes": {
                        "payload": approval.payload_sha256,
                        "approval": approval.fingerprint(),
                        "provider": hashlib.sha256(
                            _PROVIDER_DOMAIN + approval.provider.encode("ascii")
                        ).hexdigest(),
                    },
                    "outcome": "ok",
                }
            )
        except Exception:  # noqa: BLE001  (fail closed: caller must treat as not recorded)
            raise PolicyAuditError("approval could not be recorded") from None

    def authorise(
        self,
        sensitivity: object,
        provider_locality: object,
        approval: object = None,
        *,
        job_id: object,
        provider: object,
        payload_sha256: object,
    ) -> Decision:
        """Decide and audit. An allowed Decision is returned only after its event is written."""
        decision = decide_route(
            sensitivity,
            provider_locality,
            approval,
            job_id=job_id,
            provider=provider,
            payload_sha256=payload_sha256,
        )
        event: dict[str, object] = {
            "actor": self._actor,
            "action": f"policy.route.{decision.reason.value}",
            "outcome": "ok" if decision.allowed else "denied",
        }
        hashes: dict[str, str] = {}
        if decision.job_id is not None:
            event["job_id"] = decision.job_id
        if decision.payload_sha256 is not None:
            hashes["payload"] = decision.payload_sha256
        if decision.provider is not None:
            hashes["provider"] = hashlib.sha256(
                _PROVIDER_DOMAIN + decision.provider.encode("ascii")
            ).hexdigest()
        if decision.approval_fingerprint is not None:
            hashes["approval"] = decision.approval_fingerprint
        event["object_hashes"] = hashes
        try:
            self._audit.append(event)
        except Exception:  # noqa: BLE001  (fail closed whatever went wrong)
            raise PolicyAuditError("decision could not be recorded; nothing is allowed") from None
        return decision

    def require(
        self,
        sensitivity: object,
        provider_locality: object,
        approval: object = None,
        *,
        job_id: object,
        provider: object,
        payload_sha256: object,
    ) -> Decision:
        """Like ``authorise`` but raises ``PolicyDenied`` unless the route is allowed."""
        decision = self.authorise(
            sensitivity,
            provider_locality,
            approval,
            job_id=job_id,
            provider=provider,
            payload_sha256=payload_sha256,
        )
        if not decision.allowed:
            raise PolicyDenied(decision)
        return decision
