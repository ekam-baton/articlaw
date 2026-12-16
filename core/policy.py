"""Sensitivity classes and the routing policy gate (MS sections 5 and 6.4, T-005). R3 tier.

THE PUBLIC INTERFACE IS ``PolicyGate`` AND NOTHING ELSE.
-------------------------------------------------------
``PolicyGate.authorise`` / ``require`` derive everything themselves and write the audit event
BEFORE they hand out an ``Authorisation``. The gateway (T-017) must only send data when
``PolicyGate.check_transfer`` accepts the ``Authorisation``. A ``Decision`` on its own, and the
internal evaluator ``_evaluate_route``, grant NOTHING: ``Decision.allowed`` is advisory. Python
cannot stop deliberately malicious code in the same process from forging objects; the aim is that
the secure path is the only convenient one and that accidental bypass fails closed.

What the gate refuses to trust from callers
  - LOCALITY. Callers name a provider and the endpoint they are about to use. Locality comes from
    the ``ProviderRegistry`` entry made at registration (LOCAL needs a loopback endpoint, D-013).
    An unregistered provider, or one whose endpoint no longer matches its registration, is denied
    until it is registered again.
  - PAYLOAD HASH. A remote transfer of INTERNAL or CLIENT_CONFIDENTIAL data takes a genuine
    ``RedactionResult`` from ``core.redaction``; the hash is ``RedactionResult.sha256`` and is
    never caller-supplied.

MANDATORY GATEWAY CONTRACT (for T-017; not implemented here, the gateway does not exist yet)
  1. Redact with ``core.redaction`` (add the client's names as ``listed_terms``) and keep the
     ``RedactionResult``.
  2. Build ``build_transfer_preview(result, provider=..., base_url=...)`` and show the approver
     ``preview.text``: the warning, what was masked and how, the EXACT content and the
     destination. Nothing else may be shown as "what will be sent".
  3. Create the approval for what was shown (``Approval.grant_for(result, preview=preview,
     ...)``) and record it with ``PolicyGate.record_approval``. An approval that was not
     recorded, or that was granted for a different preview (other content OR other
     destination), is denied.
  4. Call ``PolicyGate.require(..., payload=result, approval=approval)`` for every provider call.
     A retry on another provider is a NEW request; pass ``fallback_from`` so that a move from a
     local to a remote provider is denied (MS 6.4: local to local only, never automatic cloud).
  5. Immediately before sending call ``begin_transfer(auth, base_url=..., payload_text=
     result.text)`` and send ONLY if it returns; send exactly ``result.text``. Never rebuild,
     edit or substitute the payload after approval and never fall back to the unredacted content.
  6. Afterwards call ``end_transfer(auth, outcome="ok"|"failed")``.

Fail closed: anything unknown, malformed, mismatched or unrecorded is denied. The evaluator never
raises for bad input; it returns a denied ``Decision``.

Evaluation table (``_evaluate_route``):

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
exact redacted payload being sent. Change any of the three and it is void. Approvals also EXPIRE:
each carries ``expires_at`` (at most ``MAX_APPROVAL_LIFETIME`` after it was granted; the default
from ``Approval.grant`` is ``DEFAULT_APPROVAL_LIFETIME``). At or after ``expires_at``, or before
``approved_at`` (clock skew), the approval is void. Approvals are SINGLE-USE (D-035): the
first authorisation that relies on an approval consumes it, even if the audit write or the send
then fails, and any later request with the same approval is denied (``deny_approval_used``). A
retry or a second provider call needs a fresh preview and a fresh approval. An ``Authorisation``
is also SINGLE-USE: the first ``begin_transfer`` consumes it (see there).

KNOWN LIMITATION (restart and multiple gates): approval and authorisation use is tracked in the
memory of ONE ``PolicyGate`` only. A new gate (a restart, a second process, a second gate object
on the same log) starts with empty state, so re-recording a still-unexpired approval with a new
gate makes it usable once more there. Durable, shared tracking is future work for the SQLite
job store (see docs/agent_handoff/T-005.md); until then the gateway must use ONE gate per
process, must not re-record an approval after a restart, and must not persist approvals.

Providers: ``register_provider`` refuses a LOCAL label on a non-loopback endpoint (D-013). It
never resolves DNS: only the literal host ``localhost`` and loopback IP literals count as
loopback. A name that merely resolves to 127.0.0.1 is not trusted, because DNS can change later.

No decision or audit event contains document content, the payload, or the provider's URL.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Final, TypeGuard
from urllib.parse import unquote_plus, urlsplit

from core.audit import AuditEntry, AuditLog
from core.redaction import RedactionResult, is_issued_result
from core.redaction import payload_sha256 as _sha256_text

__all__ = [
    "DEFAULT_APPROVAL_LIFETIME",
    "MAX_APPROVAL_LIFETIME",
    "Approval",
    "Authorisation",
    "Decision",
    "Locality",
    "PolicyAuditError",
    "PolicyDenied",
    "PolicyError",
    "PolicyGate",
    "PolicyTransferError",
    "ProviderRegistration",
    "ProviderRegistry",
    "Reason",
    "Sensitivity",
    "TransferPreview",
    "Verdict",
    "build_transfer_preview",
    "fallback_permitted",
    "is_loopback_endpoint",
    "register_provider",
]

_NAME_RE: Final = re.compile(r"[a-z][a-z0-9_.\-]{0,31}", re.ASCII)
_JOB_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,63}", re.ASCII)
_HASH_RE: Final = re.compile(r"[0-9a-f]{64}", re.ASCII)
_APPROVAL_DOMAIN: Final = b"articlaw-approval-v3\n"
_PREVIEW_DOMAIN: Final = b"articlaw-preview-v1\n"
_AUTH_DOMAIN: Final = b"articlaw-authorisation-v1\n"
DEFAULT_APPROVAL_LIFETIME: Final = timedelta(minutes=15)
MAX_APPROVAL_LIFETIME: Final = timedelta(hours=24)
_PROVIDER_DOMAIN: Final = b"articlaw-provider-v1\n"
_ENDPOINT_DOMAIN: Final = b"articlaw-endpoint-v1\n"
_REGISTRATION_DOMAIN: Final = b"articlaw-registration-v1\n"
_MINT: Final = object()  # seal for objects only this module should create
# Query-parameter names that suggest a credential. Matched after lower-casing and removing
# separators, as substrings, so "api_key", "X-Auth-Token" and "accessToken" are all caught. This is
# deliberately broad (fail closed): a false positive only means choosing another endpoint.
_CREDENTIAL_QUERY_HINTS: Final = (
    "key",
    "token",
    "secret",
    "pass",
    "pwd",
    "auth",
    "cred",
    "sig",
    "session",
    "bearer",
    "jwt",
    "cookie",
    "login",
    "user",
)
_NO_PAYLOAD: Final = _sha256_text("")  # placeholder hash when a route carries no payload binding


class PolicyError(Exception):
    """Base class for policy failures. Messages never include payloads or endpoints."""


class PolicyDenied(PolicyError):  # noqa: N818  (name fixed by MS 6.6 error taxonomy)
    def __init__(self, decision: Decision) -> None:
        super().__init__(f"policy denied: {decision.reason.value}")
        self.decision = decision


class PolicyTransferError(PolicyError):
    """An authorisation does not cover the transfer that is about to happen."""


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
    DENY_APPROVAL_EXPIRED = "deny_approval_expired"
    DENY_APPROVAL_NOT_YET_VALID = "deny_approval_not_yet_valid"
    DENY_PROVIDER_UNREGISTERED = "deny_provider_unregistered"
    DENY_PROVIDER_CHANGED = "deny_provider_changed"
    DENY_PAYLOAD_NOT_REDACTED = "deny_payload_not_redacted"
    DENY_APPROVAL_PREVIEW = "deny_approval_preview"
    DENY_APPROVAL_NOT_RECORDED = "deny_approval_not_recorded"
    DENY_APPROVAL_USED = "deny_approval_used"
    DENY_FALLBACK_BOUNDARY = "deny_fallback_boundary"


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
    expires_at: datetime
    preview_sha256: str | None = None  # hash of the exact preview (content AND destination) shown

    @classmethod
    def grant(
        cls,
        *,
        job_id: str,
        provider: str,
        payload_sha256: str,
        approver: str,
        now: datetime,
        lifetime: timedelta = DEFAULT_APPROVAL_LIFETIME,
    ) -> Approval:
        """Create an approval granted at ``now`` that expires ``lifetime`` later."""
        if type(lifetime) is not timedelta or type(now) is not datetime:
            raise ValueError("invalid time")
        return cls(job_id, provider, payload_sha256, approver, now, now + lifetime)

    @classmethod
    def grant_for(
        cls,
        result: RedactionResult,
        *,
        preview: TransferPreview,
        job_id: str,
        provider: str,
        approver: str,
        now: datetime,
        lifetime: timedelta = DEFAULT_APPROVAL_LIFETIME,
    ) -> Approval:
        """Approve exactly what a person was shown: the genuine result's own hash AND the
        preview (exact content and destination) that was displayed for it."""
        if not is_issued_result(result):
            raise ValueError("approvals are granted for a genuine redaction result")
        if (
            type(preview) is not TransferPreview
            or preview.payload_sha256 != result.sha256
            or preview.provider != provider
        ):
            raise ValueError("the preview does not belong to this content and provider")
        base = cls.grant(
            job_id=job_id,
            provider=provider,
            payload_sha256=result.sha256,
            approver=approver,
            now=now,
            lifetime=lifetime,
        )
        return replace(base, preview_sha256=preview.sha256)

    def __post_init__(self) -> None:
        if not _is_job_id(self.job_id):
            raise ValueError("invalid job_id")
        if not _is_name(self.provider):
            raise ValueError("invalid provider name")
        if not _is_hash(self.payload_sha256):
            raise ValueError("invalid payload hash")
        if not _is_name(self.approver):
            raise ValueError("invalid approver")
        for moment in (self.approved_at, self.expires_at):
            if type(moment) is not datetime or moment.tzinfo is None or moment.utcoffset() is None:
                raise ValueError("approval times must be timezone-aware datetimes")
        if not self.approved_at < self.expires_at:
            raise ValueError("expires_at must be after approved_at")
        if self.expires_at - self.approved_at > MAX_APPROVAL_LIFETIME:
            raise ValueError("approval lifetime is too long")
        if self.preview_sha256 is not None and not _is_hash(self.preview_sha256):
            raise ValueError("invalid preview hash")

    def fingerprint(self) -> str:
        """Hash identifying this approval (for the audit log). Contains no payload."""
        fmt = "%Y-%m-%dT%H:%M:%S.%fZ"
        material = "\n".join(
            (
                self.job_id,
                self.provider,
                self.payload_sha256,
                self.approver,
                self.approved_at.astimezone(UTC).strftime(fmt),
                self.expires_at.astimezone(UTC).strftime(fmt),
                self.preview_sha256 or "-",
            )
        )
        return hashlib.sha256(_APPROVAL_DOMAIN + material.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class TransferPreview:
    """What the approver must be shown before CLIENT_CONFIDENTIAL (or INTERNAL) data goes to a
    remote provider: the warning, what was masked, the EXACT content and the destination.

    ``text`` may contain the destination URL and the content; show it to the person only and
    never log it. ``sha256`` is what an approval binds to, so approving a preview approves that
    content to that destination and nothing else.
    """

    text: str
    sha256: str
    provider: str
    payload_sha256: str


def build_transfer_preview(
    result: RedactionResult, *, provider: str, base_url: str
) -> TransferPreview:
    """Build the preview for sending ``result`` to ``provider`` at ``base_url``."""
    if not is_issued_result(result):
        raise ValueError("a preview is built from a genuine redaction result")
    if not _is_name(provider) or not _valid_remote_endpoint(base_url):
        raise ValueError("invalid provider or destination")
    text = (
        "TRANSFER PREVIEW: this content would LEAVE this computer\n"
        f"Destination provider: {provider} (REMOTE)\n"
        f"Destination address: {base_url}\n\n"
        f"{result.preview()}\n"
    )
    digest = hashlib.sha256(_PREVIEW_DOMAIN + text.encode("utf-8", "surrogatepass")).hexdigest()
    return TransferPreview(
        text=text, sha256=digest, provider=provider, payload_sha256=result.sha256
    )


@dataclass(frozen=True, slots=True)
class Authorisation:
    """Capability issued by ``PolicyGate`` AFTER its audit event was written.

    It cannot be built without the module seal, and the gate that issued it only accepts it back
    if it is the very object it issued. It is bound to a job, a provider registration, the exact
    payload hash (when one is required) and the approval's expiry.
    """

    nonce: str
    job_id: str
    provider: str
    sensitivity: Sensitivity
    locality: Locality
    registration: str  # fingerprint of the registration it was issued under
    payload_sha256: str | None
    expires_at: datetime | None
    audit_seq: int
    audit_entry_hash: str
    _seal: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._seal is not _MINT:
            raise PolicyError("authorisations are issued only by PolicyGate")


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
    authorisation: Authorisation | None = None

    def __post_init__(self) -> None:
        if (self.verdict is Verdict.ALLOW) != (self.reason in _ALLOW_REASONS):
            raise ValueError("verdict and reason disagree")
        if self.authorisation is not None and self.verdict is not Verdict.ALLOW:
            raise ValueError("a denied decision cannot carry an authorisation")

    @property
    def allowed(self) -> bool:
        """ADVISORY: the evaluation result. It authorises nothing; only an ``Authorisation``
        issued by ``PolicyGate`` (after the audit write) permits a transfer."""
        return self.verdict is Verdict.ALLOW and self.reason in _ALLOW_REASONS


def _is_job_id(value: object) -> TypeGuard[str]:
    return type(value) is str and _JOB_RE.fullmatch(value) is not None


def _is_name(value: object) -> TypeGuard[str]:
    return type(value) is str and _NAME_RE.fullmatch(value) is not None


def _is_hash(value: object) -> TypeGuard[str]:
    return type(value) is str and _HASH_RE.fullmatch(value) is not None


def _evaluate_route(
    sensitivity: object,
    provider_locality: object,
    approval: object = None,
    *,
    job_id: object,
    provider: object,
    payload_sha256: object,
    now: object,
) -> Decision:
    """INTERNAL evaluator: decide whether this payload MAY go to this provider. Grants nothing.

    Total: never raises, fails closed. Application code must use ``PolicyGate`` instead.

    ``payload_sha256`` is the hash of the exact (redacted) payload about to be sent. ``now`` is a
    timezone-aware datetime from the caller's clock; it is used only to check approval expiry.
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
    if type(now) is not datetime or now.tzinfo is None or now.utcoffset() is None:
        return make(Verdict.DENY, Reason.DENY_INVALID_REQUEST)
    if now < approval.approved_at:
        return make(Verdict.DENY, Reason.DENY_APPROVAL_NOT_YET_VALID)
    if now >= approval.expires_at:
        return make(Verdict.DENY, Reason.DENY_APPROVAL_EXPIRED)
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


def _endpoint_fingerprint(base_url: str | None) -> str:
    material = b"" if base_url is None else base_url.encode("utf-8", "surrogatepass")
    return hashlib.sha256(_ENDPOINT_DOMAIN + material).hexdigest()


@dataclass(frozen=True, slots=True)
class ProviderRegistration:
    """A provider whose label and endpoint were validated. Holds no URL, only its fingerprint."""

    name: str
    locality: Locality
    endpoint_fingerprint: str

    def fingerprint(self) -> str:
        """Identifies this exact (name, locality, endpoint) combination."""
        material = f"{self.name}\n{self.locality.value}\n{self.endpoint_fingerprint}"
        return hashlib.sha256(_REGISTRATION_DOMAIN + material.encode("ascii")).hexdigest()

    def name_fingerprint(self) -> str:
        return _provider_hash(self.name)


def _provider_hash(name: str) -> str:
    return hashlib.sha256(_PROVIDER_DOMAIN + name.encode("ascii")).hexdigest()


def _query_carries_credentials(query: str) -> bool:
    """True if a query name looks like a credential, or a parameter is bare or nameless."""
    for pair in re.split(r"[&;]", query):
        if not pair:
            continue
        name, equals, _value = pair.partition("=")
        compact = re.sub(r"[^a-z0-9]", "", unquote_plus(name).lower())
        if not equals or not compact or any(h in compact for h in _CREDENTIAL_QUERY_HINTS):
            return True  # a bare value (no "name=") could be a token, so it is refused too
    return False


def _valid_remote_endpoint(base_url: object) -> TypeGuard[str]:
    """A REMOTE endpoint must be a well-formed HTTPS URL. Plain HTTP is never accepted for a
    remote provider, whatever the host (loopback LOCAL providers are validated separately).

    It must also carry no credentials and no fragment: no user name or password (any ``@`` in the
    authority, even an empty one), no ``#`` fragment, and no query parameter whose name looks like
    a credential. Such a URL would put a secret into the approval preview and the endpoint
    fingerprint's input. Credentials hidden in the path cannot be recognised and are not checked.
    """
    if type(base_url) is not str or not base_url or len(base_url) > 2048:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ch == "\\" for ch in base_url):
        return False
    try:
        parts = urlsplit(base_url)
        _ = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.hostname is None:
        return False
    if "@" in parts.netloc or "#" in base_url:
        return False
    return not _query_carries_credentials(parts.query)


def register_provider(
    name: object, declared_locality: object, base_url: object = None
) -> ProviderRegistration:
    """Validate a provider label at registration. Raises ``PolicyError`` if it is not credible.

    - LOCAL needs either no endpoint (a controlled local process) or a loopback endpoint.
    - REMOTE needs a well-formed https endpoint. Plain http is refused for REMOTE, including a
      REMOTE label on a loopback address (LOCAL providers keep their loopback http endpoints).

    The result only proves the combination was checked. ``PolicyGate`` trusts nothing but the
    entries of its own ``ProviderRegistry``.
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
    elif not _valid_remote_endpoint(base_url):
        raise PolicyError(
            "a REMOTE provider needs a well-formed https endpoint without credentials or fragment"
        )
    endpoint = base_url if isinstance(base_url, str) else None
    return ProviderRegistration(
        name=name, locality=declared_locality, endpoint_fingerprint=_endpoint_fingerprint(endpoint)
    )


class ProviderRegistry:
    """The only source of truth about where a provider runs.

    A provider is usable only under the (name, locality, endpoint) it was registered with. Any
    change of endpoint, or a name that was never registered, is refused until ``register`` is
    called again, which re-runs the loopback check.
    """

    def __init__(self) -> None:
        self._entries: dict[str, ProviderRegistration] = {}
        self._lock = threading.Lock()

    def register(
        self, name: object, declared_locality: object, base_url: object = None
    ) -> ProviderRegistration:
        registration = register_provider(name, declared_locality, base_url)
        with self._lock:
            self._entries[registration.name] = registration
        return registration

    def unregister(self, name: object) -> None:
        if _is_name(name):
            with self._lock:
                self._entries.pop(name, None)

    def locality_of(self, name: object) -> Locality | None:
        """Registered locality of ``name`` (endpoint not checked), or None if unregistered."""
        if not _is_name(name):
            return None
        with self._lock:
            registration = self._entries.get(name)
        return None if registration is None else registration.locality

    def resolve(
        self, name: object, base_url: object
    ) -> tuple[ProviderRegistration | None, Reason | None]:
        """Registration if ``name`` is registered for exactly this endpoint; else why not."""
        if not _is_name(name):
            return None, Reason.DENY_INVALID_REQUEST
        with self._lock:
            registration = self._entries.get(name)
        if registration is None:
            return None, Reason.DENY_PROVIDER_UNREGISTERED
        if base_url is not None and type(base_url) is not str:
            return None, Reason.DENY_PROVIDER_CHANGED
        if _endpoint_fingerprint(base_url) != registration.endpoint_fingerprint:
            return None, Reason.DENY_PROVIDER_CHANGED
        return registration, None


# ------------------------------------------------------------------ audited gate


class PolicyGate:
    """The public authorisation interface. Derives locality and payload hash itself, writes one
    content-free audit event per decision, and issues an ``Authorisation`` only after that event
    exists."""

    def __init__(
        self,
        audit: AuditLog,
        registry: ProviderRegistry,
        *,
        actor: str = "policy",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not _is_name(actor):
            raise ValueError("invalid actor")
        if type(registry) is not ProviderRegistry:
            raise TypeError("registry must be a ProviderRegistry")
        self._audit = audit
        self._registry = registry
        self._actor = actor
        self._clock = clock or (lambda: datetime.now(UTC))
        self._issued: dict[str, Authorisation] = {}
        self._recorded_approvals: set[str] = set()
        self._used_approvals: set[str] = set()
        self._open_transfers: set[str] = set()
        self._used_authorisations: set[str] = set()
        self._lock = threading.Lock()

    def record_approval(self, approval: Approval) -> AuditEntry:
        """Audit that a human granted ``approval``. Call when the approval is created."""
        if type(approval) is not Approval:
            raise PolicyError("not an approval")
        hashes = {
            "payload": approval.payload_sha256,
            "approval": approval.fingerprint(),
            "provider": _provider_hash(approval.provider),
        }
        if approval.preview_sha256 is not None:
            hashes["preview"] = approval.preview_sha256
        try:
            entry = self._audit.append(
                {
                    "actor": approval.approver,
                    "action": "policy.approval.granted",
                    "job_id": approval.job_id,
                    "object_hashes": hashes,
                    "outcome": "ok",
                }
            )
        except Exception:  # noqa: BLE001  (fail closed: caller must treat as not recorded)
            raise PolicyAuditError("approval could not be recorded") from None
        with self._lock:
            self._recorded_approvals.add(approval.fingerprint())
        return entry

    def _evaluate(
        self,
        sensitivity: object,
        provider: object,
        base_url: object,
        approval: object,
        job_id: object,
        payload: object,
        now: datetime,
        fallback_from: object = None,
    ) -> tuple[Decision, ProviderRegistration | None]:
        known_sensitivity = sensitivity if type(sensitivity) is Sensitivity else None
        registration, why = self._registry.resolve(provider, base_url)
        if registration is None or why is not None:
            return (
                Decision(
                    Verdict.DENY,
                    why or Reason.DENY_INVALID_REQUEST,
                    sensitivity=known_sensitivity,
                    job_id=job_id if _is_job_id(job_id) else None,
                    provider=provider if _is_name(provider) else None,
                ),
                None,
            )
        if fallback_from is not None:
            primary = self._registry.locality_of(fallback_from)
            if primary is None or not fallback_permitted(primary, registration.locality):
                return (
                    Decision(
                        Verdict.DENY,
                        Reason.DENY_FALLBACK_BOUNDARY,
                        sensitivity=known_sensitivity,
                        locality=registration.locality,
                        job_id=job_id if _is_job_id(job_id) else None,
                        provider=registration.name,
                    ),
                    registration,
                )
        needs_payload = (
            registration.locality is Locality.REMOTE and sensitivity is not Sensitivity.PUBLIC
        )
        genuine = payload is not None and is_issued_result(payload)
        if (payload is not None and not genuine) or (needs_payload and not genuine):
            return (
                Decision(
                    Verdict.DENY,
                    Reason.DENY_PAYLOAD_NOT_REDACTED,
                    sensitivity=known_sensitivity,
                    locality=registration.locality,
                    job_id=job_id if _is_job_id(job_id) else None,
                    provider=registration.name,
                ),
                registration,
            )
        digest = payload.sha256 if genuine and isinstance(payload, RedactionResult) else _NO_PAYLOAD
        decision = _evaluate_route(
            sensitivity,
            registration.locality,
            approval,
            job_id=job_id,
            provider=registration.name,
            payload_sha256=digest,
            now=now,
        )
        if not genuine:
            decision = replace(decision, payload_sha256=None)
        if decision.reason is Reason.ALLOW_APPROVED_REMOTE and type(approval) is Approval:
            # The approval must be for the exact content AND destination a person was shown, and
            # must have been recorded in the audit log before it is used.
            if not isinstance(payload, RedactionResult) or not _valid_remote_endpoint(base_url):
                return replace(
                    decision, verdict=Verdict.DENY, reason=Reason.DENY_APPROVAL_PREVIEW
                ), registration
            expected = build_transfer_preview(
                payload, provider=registration.name, base_url=base_url
            )
            if approval.preview_sha256 != expected.sha256:
                deny = Reason.DENY_APPROVAL_PREVIEW
            elif approval.fingerprint() not in self._recorded_approvals:
                deny = Reason.DENY_APPROVAL_NOT_RECORDED
            else:
                with self._lock:  # check and consume atomically: single use (D-035)
                    fingerprint = approval.fingerprint()
                    if fingerprint not in self._used_approvals:
                        self._used_approvals.add(fingerprint)
                        return decision, registration
                deny = Reason.DENY_APPROVAL_USED
            return (
                replace(decision, verdict=Verdict.DENY, reason=deny, approval_fingerprint=None),
                registration,
            )
        return decision, registration

    def authorise(
        self,
        sensitivity: object,
        *,
        provider: object,
        base_url: object = None,
        approval: object = None,
        job_id: object,
        payload: object = None,
        fallback_from: object = None,
    ) -> Decision:
        """Decide and audit. An allowed Decision (with its ``Authorisation``) is returned only
        after the audit event is written. ``base_url`` is the endpoint about to be used.

        ``fallback_from`` names the provider that just failed when this call is a fallback. A
        fallback may only go LOCAL to LOCAL (MS 6.4): moving to a remote provider is denied
        however it is approved, and a new, separately approved request is needed instead.
        """
        now = self._clock()
        decision, registration = self._evaluate(
            sensitivity, provider, base_url, approval, job_id, payload, now, fallback_from
        )
        hashes: dict[str, str] = {}
        if decision.payload_sha256 is not None:
            hashes["payload"] = decision.payload_sha256
        if registration is not None:
            hashes["provider"] = registration.name_fingerprint()
            hashes["registration"] = registration.fingerprint()
        elif decision.provider is not None:
            hashes["provider"] = _provider_hash(decision.provider)
        if decision.approval_fingerprint is not None:
            hashes["approval"] = decision.approval_fingerprint
        event: dict[str, object] = {
            "actor": self._actor,
            "action": f"policy.route.{decision.reason.value}",
            "outcome": "ok" if decision.allowed else "denied",
            "object_hashes": hashes,
        }
        if decision.job_id is not None:
            event["job_id"] = decision.job_id
        try:
            entry = self._audit.append(event)
        except Exception:  # noqa: BLE001  (fail closed whatever went wrong)
            raise PolicyAuditError("decision could not be recorded; nothing is allowed") from None
        if not decision.allowed or registration is None:
            return decision
        expires = None
        if decision.approval_fingerprint is not None and type(approval) is Approval:
            expires = approval.expires_at
        if decision.sensitivity is None or decision.job_id is None:
            raise PolicyAuditError("internal error: allowed decision is incomplete")
        auth = Authorisation(
            nonce=secrets.token_hex(16),
            job_id=decision.job_id,
            provider=registration.name,
            sensitivity=decision.sensitivity,
            locality=registration.locality,
            registration=registration.fingerprint(),
            payload_sha256=decision.payload_sha256,
            expires_at=expires,
            audit_seq=entry.seq,
            audit_entry_hash=entry.entry_hash,
            _seal=_MINT,
        )
        with self._lock:
            self._issued[auth.nonce] = auth
        return replace(decision, authorisation=auth)

    def require(
        self,
        sensitivity: object,
        *,
        provider: object,
        base_url: object = None,
        approval: object = None,
        job_id: object,
        payload: object = None,
        fallback_from: object = None,
    ) -> Authorisation:
        """Like ``authorise`` but returns the ``Authorisation`` or raises ``PolicyDenied``."""
        decision = self.authorise(
            sensitivity,
            provider=provider,
            base_url=base_url,
            approval=approval,
            job_id=job_id,
            payload=payload,
            fallback_from=fallback_from,
        )
        if decision.authorisation is None:
            raise PolicyDenied(decision)
        return decision.authorisation

    def check_transfer(
        self,
        authorisation: object,
        *,
        base_url: object = None,
        payload_text: object = None,
    ) -> None:
        """Call immediately before sending. Raises ``PolicyTransferError`` unless the transfer is
        exactly what ``authorisation`` was issued for. Returns None when it is covered.

        Checks: issued by THIS gate and not forged; provider still registered for this endpoint;
        approval not expired now; the text to send hashes to the approved payload.
        """
        if type(authorisation) is not Authorisation:
            raise PolicyTransferError("not an authorisation issued by the policy gate")
        with self._lock:
            known = self._issued.get(authorisation.nonce)
            used = authorisation.nonce in self._used_authorisations
        if known is not authorisation:
            raise PolicyTransferError("authorisation was not issued by this policy gate")
        if used:
            raise PolicyTransferError("authorisation has already been used")
        registration, _ = self._registry.resolve(authorisation.provider, base_url)
        if registration is None or registration.fingerprint() != authorisation.registration:
            raise PolicyTransferError(
                "provider registration or endpoint changed since authorisation"
            )
        now = self._clock()
        if authorisation.expires_at is not None and (
            type(now) is not datetime or now >= authorisation.expires_at
        ):
            raise PolicyTransferError("authorisation has expired")
        if authorisation.payload_sha256 is not None and (
            type(payload_text) is not str
            or _sha256_text(payload_text) != authorisation.payload_sha256
        ):
            raise PolicyTransferError("payload differs from the approved payload")

    def _transfer_event(
        self, action: str, authorisation: Authorisation, outcome: str
    ) -> dict[str, object]:
        hashes = {
            "provider": _provider_hash(authorisation.provider),
            "registration": authorisation.registration,
            "authorisation": hashlib.sha256(
                _AUTH_DOMAIN + authorisation.nonce.encode("ascii")
            ).hexdigest(),
        }
        if authorisation.payload_sha256 is not None:
            hashes["payload"] = authorisation.payload_sha256
        return {
            "actor": self._actor,
            "action": action,
            "job_id": authorisation.job_id,
            "object_hashes": hashes,
            "outcome": outcome,
        }

    def begin_transfer(
        self,
        authorisation: object,
        *,
        base_url: object = None,
        payload_text: object = None,
    ) -> None:
        """Validate the transfer (``check_transfer``) and audit that it is ABOUT to happen.

        Call this immediately before sending and send only if it returns. If the audit write
        fails it raises ``PolicyAuditError`` and the caller must not send. Pair every call with
        ``end_transfer``.

        An ``Authorisation`` is SINGLE-USE: the first successful claim here consumes it (before
        the audit write, so a failed write also consumes it), and every later ``begin_transfer`` or
        ``check_transfer`` with it is refused, after success, after failure, or concurrently. A
        retry needs a new ``require`` (and, for approval-requiring routes, a new approval).
        """
        self.check_transfer(authorisation, base_url=base_url, payload_text=payload_text)
        if type(authorisation) is not Authorisation:  # check_transfer already refused this
            raise PolicyTransferError("not an authorisation issued by the policy gate")
        with self._lock:  # claim the authorisation atomically: it is single-use
            if authorisation.nonce in self._used_authorisations:
                raise PolicyTransferError("authorisation has already been used")
            self._used_authorisations.add(authorisation.nonce)
        try:
            self._audit.append(self._transfer_event("policy.transfer.begin", authorisation, "ok"))
        except Exception:  # noqa: BLE001  (fail closed; the authorisation stays used)
            raise PolicyAuditError("transfer could not be recorded; do not send") from None
        with self._lock:
            self._open_transfers.add(authorisation.nonce)

    def end_transfer(self, authorisation: object, *, outcome: str) -> None:
        """Audit how a transfer that ``begin_transfer`` allowed ended (``ok`` or ``failed``)."""
        if type(authorisation) is not Authorisation or outcome not in ("ok", "failed"):
            raise PolicyTransferError("invalid transfer end")
        with self._lock:
            if self._issued.get(authorisation.nonce) is not authorisation:
                raise PolicyTransferError("authorisation was not issued by this policy gate")
            if authorisation.nonce not in self._open_transfers:
                raise PolicyTransferError("no transfer was begun for this authorisation")
        try:
            self._audit.append(self._transfer_event("policy.transfer.end", authorisation, outcome))
        except Exception:  # noqa: BLE001  (fail closed)
            raise PolicyAuditError("transfer result could not be recorded") from None
        with self._lock:
            self._open_transfers.discard(authorisation.nonce)
