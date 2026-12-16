"""T-005 policy gate tests: provider registry, audited authorisation, payload binding.

Every identifier and payload is synthetic. These cover the independent review findings:
1 provider registration bypass, 2 audit gate bypass, 3 payload hash / redaction binding,
4 approval reuse and expiry.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core import policy
from core.audit import AuditLog, verify_chain
from core.policy import (
    Approval,
    Authorisation,
    Decision,
    Locality,
    PolicyAuditError,
    PolicyDenied,
    PolicyError,
    PolicyGate,
    PolicyTransferError,
    ProviderRegistry,
    Reason,
    Sensitivity,
    TransferPreview,
    Verdict,
    build_transfer_preview,
)
from core.redaction import RedactionResult, StructuredIdentifierRedactor, payload_sha256

JOB = "job-0001"
NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC)
CHECK = NOW + timedelta(minutes=1)
LOCAL_URL = "http://127.0.0.1:11434"
CLOUD_URL = "https://api.cloud.test/v1"
R = StructuredIdentifierRedactor()
CC = Sensitivity.CLIENT_CONFIDENTIAL


class Clock:
    def __init__(self, now: datetime = CHECK) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.path = tmp_path / "audit.jsonl"
        self.log = AuditLog(self.path)
        self.registry = ProviderRegistry()
        self.registry.register("ollama", Locality.LOCAL, LOCAL_URL)
        self.registry.register("bitnet", Locality.LOCAL)
        self.registry.register("cloudlm", Locality.REMOTE, CLOUD_URL)
        self.clock = Clock()
        self.gate = PolicyGate(self.log, self.registry, clock=self.clock)

    def events(self, *, routes_only: bool = False) -> list[dict[str, object]]:
        if not self.path.exists():
            return []
        rows = [json.loads(x) for x in self.path.read_text(encoding="utf-8").splitlines()]
        if routes_only:
            rows = [r for r in rows if str(r["action"]).startswith("policy.route.")]
        return rows

    def result(self, text: str = "Statement for client one") -> RedactionResult:
        return R.redact(text)

    def preview(self, result: RedactionResult, url: str = CLOUD_URL) -> TransferPreview:
        return build_transfer_preview(result, provider="cloudlm", base_url=url)

    def approval(
        self, result: RedactionResult, *, record: bool = True, url: str = CLOUD_URL, **over: object
    ) -> Approval:
        """An approval for ``result`` going to cloudlm at ``url``; recorded in the audit log the
        way the gate requires unless ``record`` is False."""
        args: dict[str, object] = {
            "job_id": JOB,
            "provider": "cloudlm",
            "approver": "owner",
            "now": NOW,
            "preview": self.preview(result, url),
        }
        args.update(over)
        approval = Approval.grant_for(result, **args)  # type: ignore[arg-type]
        if record:
            self.gate.record_approval(approval)
        return approval


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


# =============================================================== finding 1: provider registration


def test_a_registered_loopback_provider_follows_the_local_policy(env: Env) -> None:
    for sensitivity in Sensitivity:
        decision = env.gate.authorise(
            sensitivity, provider="ollama", base_url=LOCAL_URL, job_id=JOB
        )
        assert decision.allowed and decision.reason is Reason.ALLOW_LOCAL
        assert decision.locality is Locality.LOCAL
        assert decision.authorisation is not None
    process = env.gate.require(CC, provider="bitnet", job_id=JOB)  # no endpoint: local process
    assert process.locality is Locality.LOCAL


def test_the_gate_has_no_way_to_pass_a_locality(env: Env) -> None:
    result = env.result()
    with pytest.raises(TypeError):
        env.gate.authorise(  # type: ignore[call-arg]
            CC,
            Locality.LOCAL,
            provider="cloudlm",
            base_url=CLOUD_URL,
            job_id=JOB,
            payload=result,
        )
    with pytest.raises(TypeError):
        env.gate.authorise(  # type: ignore[call-arg]
            CC,
            provider="cloudlm",
            base_url=CLOUD_URL,
            job_id=JOB,
            provider_locality=Locality.LOCAL,
        )
    assert env.events() == []


def test_a_remote_provider_is_never_treated_as_local_whatever_the_caller_claims(
    env: Env,
) -> None:
    result = env.result()
    denied = env.gate.authorise(
        CC, provider="cloudlm", base_url=CLOUD_URL, job_id=JOB, payload=result
    )
    assert not denied.allowed and denied.reason is Reason.DENY_APPROVAL_REQUIRED
    assert denied.locality is Locality.REMOTE and denied.authorisation is None
    # the same request with no payload at all is also denied, for a different reason
    no_payload = env.gate.authorise(CC, provider="cloudlm", base_url=CLOUD_URL, job_id=JOB)
    assert no_payload.reason is Reason.DENY_PAYLOAD_NOT_REDACTED


def test_a_remote_endpoint_cannot_get_confidential_access_by_claiming_to_be_local(
    env: Env,
) -> None:
    for url in (CLOUD_URL, "http://10.0.0.5:8000", "http://localhost.evil.test"):
        with pytest.raises(PolicyError):
            env.registry.register("sneaky", Locality.LOCAL, url)
        decision = env.gate.authorise(CC, provider="sneaky", base_url=url, job_id=JOB)
        assert decision.reason is Reason.DENY_PROVIDER_UNREGISTERED
        assert decision.authorisation is None


def test_an_unregistered_provider_cannot_obtain_authorisation(env: Env) -> None:
    for sensitivity in Sensitivity:
        decision = env.gate.authorise(sensitivity, provider="nobody", base_url=None, job_id=JOB)
        assert decision.reason is Reason.DENY_PROVIDER_UNREGISTERED
        assert decision.authorisation is None
    with pytest.raises(PolicyDenied):
        env.gate.require(Sensitivity.PUBLIC, provider="nobody", job_id=JOB)


@pytest.mark.parametrize("bad", [None, "", "Cloud", "a b", 5, b"ollama", ["ollama"], object()])
def test_a_malformed_provider_name_is_denied_not_raised(env: Env, bad: object) -> None:
    decision = env.gate.authorise(Sensitivity.PUBLIC, provider=bad, job_id=JOB)
    assert not decision.allowed and decision.authorisation is None
    assert decision.reason is Reason.DENY_INVALID_REQUEST


def test_a_modified_endpoint_is_refused_until_registered_again(env: Env) -> None:
    for changed in (
        "http://127.0.0.1:9999",  # different port, still loopback
        "http://localhost:11434",  # different spelling of the same machine
        "http://10.0.0.9:11434",  # moved off the machine
        "",
        None,  # registered WITH an endpoint, none presented
        5,
    ):
        decision = env.gate.authorise(CC, provider="ollama", base_url=changed, job_id=JOB)
        assert decision.reason is Reason.DENY_PROVIDER_CHANGED, changed
        assert decision.authorisation is None
    # a process provider registered with no endpoint cannot suddenly gain one
    again = env.gate.authorise(CC, provider="bitnet", base_url=LOCAL_URL, job_id=JOB)
    assert again.reason is Reason.DENY_PROVIDER_CHANGED


def test_registering_again_revalidates_and_replaces_the_old_configuration(env: Env) -> None:
    with pytest.raises(PolicyError):  # the new endpoint is not loopback, so a LOCAL label fails
        env.registry.register("ollama", Locality.LOCAL, "http://10.0.0.9:11434")
    # the failed attempt changed nothing: the original configuration still works
    assert env.gate.authorise(CC, provider="ollama", base_url=LOCAL_URL, job_id=JOB).allowed
    env.registry.register("ollama", Locality.LOCAL, "http://127.0.0.1:9999")
    assert env.gate.authorise(
        CC, provider="ollama", base_url="http://127.0.0.1:9999", job_id=JOB
    ).allowed
    old = env.gate.authorise(CC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    assert old.reason is Reason.DENY_PROVIDER_CHANGED


def test_a_provider_moved_from_local_to_remote_loses_local_treatment(env: Env) -> None:
    before = env.gate.require(CC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    env.registry.register("ollama", Locality.REMOTE, "https://api.cloud.test/v2")
    after = env.gate.authorise(
        CC, provider="ollama", base_url="https://api.cloud.test/v2", job_id=JOB
    )
    assert after.reason is Reason.DENY_PAYLOAD_NOT_REDACTED  # now needs redaction and approval
    with pytest.raises(PolicyTransferError):  # the earlier local authorisation is void too
        env.gate.check_transfer(before, base_url=LOCAL_URL)


def test_unregistering_a_provider_voids_its_authorisations(env: Env) -> None:
    auth = env.gate.require(CC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    env.gate.check_transfer(auth, base_url=LOCAL_URL)
    env.registry.unregister("ollama")
    with pytest.raises(PolicyTransferError):
        env.gate.check_transfer(auth, base_url=LOCAL_URL)
    env.registry.unregister("never-registered")  # harmless
    env.registry.unregister(5)  # harmless


def test_remote_registration_requires_a_well_formed_endpoint() -> None:
    registry = ProviderRegistry()
    for bad in (None, "", "api.cloud.test", "ftp://api.cloud.test", "https://", 5, "http://a b/"):
        with pytest.raises(PolicyError):
            registry.register("cloudlm", Locality.REMOTE, bad)


def test_the_registry_and_registration_never_keep_the_endpoint(env: Env) -> None:
    registration = env.registry.register("cloudlm", Locality.REMOTE, CLOUD_URL + "?k=zz")
    assert "api.cloud.test" not in repr(registration)
    assert registration.endpoint_fingerprint != CLOUD_URL
    assert len(registration.fingerprint()) == 64


def test_registration_fingerprint_changes_with_name_locality_or_endpoint() -> None:
    registry = ProviderRegistry()
    base = registry.register("cloudlm", Locality.REMOTE, CLOUD_URL).fingerprint()
    variants = {
        registry.register("cloudlm", Locality.REMOTE, CLOUD_URL + "/x").fingerprint(),
        registry.register("cloudlm", Locality.REMOTE, "https://localhost:5").fingerprint(),
        registry.register("cloudlm2", Locality.REMOTE, CLOUD_URL).fingerprint(),
    }
    assert base not in variants and len(variants) == 3


def test_gate_requires_a_real_registry_and_a_good_actor(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "a.jsonl")
    for bad in (None, {}, object()):
        with pytest.raises(TypeError):
            PolicyGate(log, bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        PolicyGate(log, ProviderRegistry(), actor="Bad Actor")


# =============================================================== finding 2: audit gate bypass


def test_a_directly_built_allow_decision_cannot_authorise_a_transfer(env: Env) -> None:
    forged = Decision(Verdict.ALLOW, Reason.ALLOW_LOCAL, sensitivity=CC, job_id=JOB)
    assert forged.allowed  # advisory only
    for bad in (forged, True, "allow", None, object()):
        with pytest.raises(PolicyTransferError):
            env.gate.check_transfer(bad)
    assert env.events() == []


def test_the_internal_evaluator_grants_nothing_and_writes_nothing(env: Env) -> None:
    decision = policy._evaluate_route(
        CC,
        Locality.LOCAL,
        None,
        job_id=JOB,
        provider="ollama",
        payload_sha256=payload_sha256("x"),
        now=CHECK,
    )
    assert decision.allowed and decision.authorisation is None
    with pytest.raises(PolicyTransferError):
        env.gate.check_transfer(decision)
    assert env.events() == []  # an evaluation is not an audited authorisation
    assert "decide_route" not in policy.__all__ and "_evaluate_route" not in policy.__all__


def test_authorisations_cannot_be_built_outside_the_gate(env: Env) -> None:
    fields: dict[str, object] = {
        "nonce": "ab" * 16,
        "job_id": JOB,
        "provider": "ollama",
        "sensitivity": CC,
        "locality": Locality.LOCAL,
        "registration": "0" * 64,
        "payload_sha256": None,
        "expires_at": None,
        "audit_seq": 0,
        "audit_entry_hash": "0" * 64,
    }
    with pytest.raises(PolicyError, match="issued only by PolicyGate"):
        Authorisation(**fields)  # type: ignore[arg-type]
    with pytest.raises(PolicyError):
        Authorisation(**fields, _seal=object())  # type: ignore[arg-type]
    with pytest.raises(PolicyError):
        Authorisation(**fields, _seal=True)  # type: ignore[arg-type]


def test_even_a_forged_sealed_authorisation_is_rejected_because_this_gate_did_not_issue_it(
    env: Env,
) -> None:
    """Deliberate in-process forgery (importing the private seal) is out of scope for Python,
    but the gate still checks that it issued the exact object."""
    registration = env.registry.resolve("ollama", LOCAL_URL)[0]
    assert registration is not None
    forged = Authorisation(
        nonce="cd" * 16,
        job_id=JOB,
        provider="ollama",
        sensitivity=CC,
        locality=Locality.LOCAL,
        registration=registration.fingerprint(),
        payload_sha256=None,
        expires_at=None,
        audit_seq=0,
        audit_entry_hash="0" * 64,
        _seal=policy._MINT,
    )
    with pytest.raises(PolicyTransferError, match="not issued by this policy gate"):
        env.gate.check_transfer(forged, base_url=LOCAL_URL)


def test_an_authorisation_from_one_gate_is_not_accepted_by_another(
    env: Env, tmp_path: Path
) -> None:
    auth = env.gate.require(CC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    other = PolicyGate(AuditLog(tmp_path / "other.jsonl"), env.registry, clock=env.clock)
    env.gate.check_transfer(auth, base_url=LOCAL_URL)
    with pytest.raises(PolicyTransferError):
        other.check_transfer(auth, base_url=LOCAL_URL)


def test_a_copied_authorisation_with_changed_fields_is_rejected(env: Env) -> None:
    auth = env.gate.require(CC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    for field, value in (("job_id", "job-9999"), ("provider", "bitnet"), ("expires_at", CHECK)):
        copy = dataclasses.replace(auth, **{field: value})
        with pytest.raises(PolicyTransferError):
            env.gate.check_transfer(copy, base_url=LOCAL_URL)


def test_a_successful_authorisation_is_audited_before_it_is_returned(env: Env) -> None:
    decision = env.gate.authorise(CC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    (row,) = env.events()
    auth = decision.authorisation
    assert auth is not None
    assert row["action"] == "policy.route.allow_local" and row["outcome"] == "ok"
    assert row["actor"] == "policy" and row["job_id"] == JOB
    assert row["seq"] == auth.audit_seq == 0
    assert row["entry_hash"] == auth.audit_entry_hash
    assert set(row["object_hashes"]) == {"provider", "registration"}  # type: ignore[arg-type]
    assert verify_chain(env.path).ok


def test_a_failed_authorisation_is_audited_and_cannot_become_an_allow(env: Env) -> None:
    result = env.result()
    denied = env.gate.authorise(
        CC, provider="cloudlm", base_url=CLOUD_URL, job_id=JOB, payload=result
    )
    (row,) = env.events()
    assert row["action"] == "policy.route.deny_approval_required" and row["outcome"] == "denied"
    assert denied.authorisation is None
    with pytest.raises(ValueError):  # a denied decision cannot carry an authorisation
        Decision(Verdict.DENY, Reason.DENY_APPROVAL_REQUIRED, authorisation=object())  # type: ignore[arg-type]
    flipped = dataclasses.replace(denied, verdict=Verdict.ALLOW, reason=Reason.ALLOW_LOCAL)
    assert flipped.allowed  # a forged evaluation object...
    with pytest.raises(PolicyTransferError):  # ...still authorises nothing
        env.gate.check_transfer(flipped, base_url=CLOUD_URL, payload_text=result.text)
    with pytest.raises(PolicyDenied) as info:
        env.gate.require(CC, provider="cloudlm", base_url=CLOUD_URL, job_id=JOB, payload=result)
    assert info.value.decision.authorisation is None
    assert len(env.events()) == 2  # the second denial was audited too


def test_no_authorisation_exists_when_the_audit_write_fails(tmp_path: Path) -> None:
    registry = ProviderRegistry()
    registry.register("ollama", Locality.LOCAL, LOCAL_URL)
    gate = PolicyGate(AuditLog(tmp_path / "missing_dir" / "audit.jsonl"), registry)
    with pytest.raises(PolicyAuditError):
        gate.authorise(Sensitivity.PUBLIC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    with pytest.raises(PolicyAuditError):
        gate.require(CC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    assert gate._issued == {}  # nothing was minted


def test_audit_failure_does_not_leak_internal_details(tmp_path: Path) -> None:
    registry = ProviderRegistry()
    registry.register("ollama", Locality.LOCAL, LOCAL_URL)
    gate = PolicyGate(AuditLog(tmp_path / "nope" / "secret_name.jsonl"), registry)
    with pytest.raises(PolicyAuditError) as info:
        gate.authorise(Sensitivity.PUBLIC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    assert "secret_name" not in str(info.value) and info.value.__cause__ is None


def test_a_damaged_audit_chain_blocks_authorisation(env: Env) -> None:
    env.gate.authorise(Sensitivity.PUBLIC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    env.gate.authorise(Sensitivity.PUBLIC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    data = env.path.read_bytes().split(b"\n")
    data[0] = data[0].replace(b"allow_local", b"allow_xocal")
    env.path.write_bytes(b"\n".join(data))
    with pytest.raises(PolicyAuditError):  # relies on the T-004 full-chain check being present
        env.gate.authorise(Sensitivity.PUBLIC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)


def test_events_never_contain_the_payload_provider_name_or_endpoint(env: Env) -> None:
    result = env.result("Client Ravi Kumar PAN ABCDE1234F account 123456789012")
    env.gate.authorise(CC, provider="cloudlm", base_url=CLOUD_URL, job_id=JOB, payload=result)
    text = env.path.read_text(encoding="utf-8")
    for needle in ("Ravi", "ABCDE1234F", "123456789012", "cloudlm", "http", "api.cloud"):
        assert needle not in text
    assert result.sha256 in text


def test_require_returns_the_authorisation_or_raises(env: Env) -> None:
    auth = env.gate.require(Sensitivity.PUBLIC, provider="cloudlm", base_url=CLOUD_URL, job_id=JOB)
    assert type(auth) is Authorisation and auth.locality is Locality.REMOTE
    assert auth.payload_sha256 is None and auth.expires_at is None


def test_record_approval_audits_the_grant_without_content(env: Env) -> None:
    result = env.result()
    approval = env.approval(result, record=False)
    env.gate.record_approval(approval)
    (row,) = env.events()
    assert row["actor"] == "owner" and row["action"] == "policy.approval.granted"
    assert row["object_hashes"]["payload"] == result.sha256  # type: ignore[index]
    with pytest.raises(PolicyError):
        env.gate.record_approval("approved")  # type: ignore[arg-type]


def test_audit_outcome_mirrors_the_decision_for_every_combination(env: Env) -> None:
    result = env.result()
    approvals: dict[str, object] = {
        "none": None,
        "valid": env.approval(result),
        "wrong_payload": env.approval(env.result("other text")),
        "expired": env.approval(result, now=NOW - timedelta(hours=1)),
        "text": "approved",
    }
    combos = list(itertools.product(Sensitivity, ("ollama", "cloudlm"), approvals))
    urls = {"ollama": LOCAL_URL, "cloudlm": CLOUD_URL}
    decisions = [
        env.gate.authorise(
            s, provider=p, base_url=urls[p], approval=approvals[a], job_id=JOB, payload=result
        )
        for s, p, a in combos
    ]
    rows = env.events(routes_only=True)
    assert len(rows) == len(combos)
    for decision, row in zip(decisions, rows, strict=True):
        assert (row["outcome"] == "ok") == decision.allowed
        assert (decision.authorisation is not None) == decision.allowed
        assert row["action"] == f"policy.route.{decision.reason.value}"
    assert verify_chain(env.path).ok


# =============================================================== finding 3: payload binding


@pytest.mark.parametrize("sensitivity", [Sensitivity.INTERNAL, CC])
def test_remote_transfer_of_non_public_data_needs_a_genuine_redaction_result(
    env: Env, sensitivity: Sensitivity
) -> None:
    result = env.result()
    approval = env.approval(result)
    forged = RedactionResult(text="unredacted PAN ABCDE1234F", findings=())
    caller_hash = payload_sha256("unredacted PAN ABCDE1234F")
    for bad in (None, forged, caller_hash, "text", b"text", object()):
        decision = env.gate.authorise(
            sensitivity,
            provider="cloudlm",
            base_url=CLOUD_URL,
            approval=approval,
            job_id=JOB,
            payload=bad,
        )
        assert decision.reason is Reason.DENY_PAYLOAD_NOT_REDACTED, bad
        assert decision.authorisation is None
    ok = env.gate.authorise(
        sensitivity,
        provider="cloudlm",
        base_url=CLOUD_URL,
        approval=approval,
        job_id=JOB,
        payload=result,
    )
    assert ok.reason is Reason.ALLOW_APPROVED_REMOTE and ok.authorisation is not None


def test_a_redaction_result_copied_with_different_text_loses_its_seal(env: Env) -> None:
    genuine = env.result("Statement for client one")
    approval = env.approval(genuine)
    swapped = dataclasses.replace(genuine, text="UNREDACTED statement PAN ABCDE1234F")
    decision = env.gate.authorise(
        CC,
        provider="cloudlm",
        base_url=CLOUD_URL,
        approval=approval,
        job_id=JOB,
        payload=swapped,
    )
    assert decision.reason is Reason.DENY_PAYLOAD_NOT_REDACTED


def test_a_forged_result_is_denied_even_for_local_and_public_routes(env: Env) -> None:
    forged = RedactionResult(text="anything", findings=())
    for provider, url, sensitivity in (
        ("ollama", LOCAL_URL, CC),
        ("cloudlm", CLOUD_URL, Sensitivity.PUBLIC),
    ):
        decision = env.gate.authorise(
            sensitivity, provider=provider, base_url=url, job_id=JOB, payload=forged
        )
        assert decision.reason is Reason.DENY_PAYLOAD_NOT_REDACTED


def test_local_and_public_routes_need_no_payload(env: Env) -> None:
    assert env.gate.authorise(CC, provider="ollama", base_url=LOCAL_URL, job_id=JOB).allowed
    assert env.gate.authorise(
        Sensitivity.PUBLIC, provider="cloudlm", base_url=CLOUD_URL, job_id=JOB
    ).allowed


def test_the_approved_hash_is_the_redaction_results_own_hash(env: Env) -> None:
    result = env.result("PAN ABCDE1234F paid rent")
    approval = env.approval(result)
    assert approval.payload_sha256 == result.sha256 == payload_sha256(result.text)
    auth = env.gate.require(
        CC, provider="cloudlm", base_url=CLOUD_URL, approval=approval, job_id=JOB, payload=result
    )
    assert auth.payload_sha256 == result.sha256
    assert "ABCDE1234F" not in result.text


def test_grant_for_refuses_a_forged_result_or_a_foreign_preview(env: Env) -> None:
    genuine = env.result()
    preview = env.preview(genuine)
    forged = RedactionResult(text=genuine.text, findings=())
    base: dict[str, object] = {
        "job_id": JOB,
        "provider": "cloudlm",
        "approver": "owner",
        "now": NOW,
    }
    with pytest.raises(ValueError):
        Approval.grant_for(forged, preview=preview, **base)  # type: ignore[arg-type]
    for bad in (None, "text", object()):
        with pytest.raises(ValueError):
            Approval.grant_for(bad, preview=preview, **base)  # type: ignore[arg-type]
    with pytest.raises(ValueError):  # a preview that was built for different content
        Approval.grant_for(env.result("different"), preview=preview, **base)  # type: ignore[arg-type]
    other_provider = {**base, "provider": "otherlm"}
    with pytest.raises(ValueError):  # a preview that names a different provider
        Approval.grant_for(genuine, preview=preview, **other_provider)  # type: ignore[arg-type]
    for bad_preview in (None, "text", object()):
        with pytest.raises(ValueError):
            Approval.grant_for(genuine, preview=bad_preview, **base)  # type: ignore[arg-type]


def test_approval_for_one_redaction_result_cannot_authorise_another(env: Env) -> None:
    first, second = env.result("Statement for client one"), env.result("Statement for client two")
    approval = env.approval(first)
    decision = env.gate.authorise(
        CC, provider="cloudlm", base_url=CLOUD_URL, approval=approval, job_id=JOB, payload=second
    )
    assert decision.reason is Reason.DENY_APPROVAL_PAYLOAD


def test_check_transfer_accepts_only_exactly_the_approved_text(env: Env) -> None:
    result = env.result("Client PAN ABCDE1234F statement")
    auth = env.gate.require(
        CC,
        provider="cloudlm",
        base_url=CLOUD_URL,
        approval=env.approval(result),
        job_id=JOB,
        payload=result,
    )
    env.gate.check_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    for wrong in (
        "Client PAN ABCDE1234F statement",  # the unredacted original
        result.text + " ",
        result.text.upper(),
        "",
        None,
        result.text.encode(),
    ):
        with pytest.raises(PolicyTransferError, match="payload differs"):
            env.gate.check_transfer(auth, base_url=CLOUD_URL, payload_text=wrong)
    with pytest.raises(PolicyTransferError):
        env.gate.check_transfer(auth, base_url=CLOUD_URL)  # no text given for a bound payload


def test_check_transfer_refuses_a_changed_endpoint(env: Env) -> None:
    result = env.result()
    auth = env.gate.require(
        CC,
        provider="cloudlm",
        base_url=CLOUD_URL,
        approval=env.approval(result),
        job_id=JOB,
        payload=result,
    )
    for url in ("https://api.other.test/v1", None, "http://127.0.0.1:1"):
        with pytest.raises(PolicyTransferError, match="registration or endpoint changed"):
            env.gate.check_transfer(auth, base_url=url, payload_text=result.text)


# =============================================================== finding 4: expiry and reuse


def test_confidential_remote_stays_denied_without_a_valid_unexpired_approval(env: Env) -> None:
    result = env.result()
    args = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    assert env.gate.authorise(CC, **args).reason is Reason.DENY_APPROVAL_REQUIRED
    expired = env.approval(result, now=NOW - timedelta(minutes=16))
    assert env.gate.authorise(CC, approval=expired, **args).reason is Reason.DENY_APPROVAL_EXPIRED
    future = env.approval(result, now=CHECK + timedelta(minutes=5))
    assert (
        env.gate.authorise(CC, approval=future, **args).reason is Reason.DENY_APPROVAL_NOT_YET_VALID
    )
    assert env.gate.authorise(CC, approval=env.approval(result), **args).allowed


def test_gate_uses_its_clock_and_audits_the_expiry_denial(env: Env) -> None:
    result = env.result()
    approval = env.approval(result)
    args = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    assert env.gate.authorise(CC, approval=approval, **args).allowed
    env.clock.now = NOW + timedelta(minutes=15)
    with pytest.raises(PolicyDenied) as info:
        env.gate.require(CC, approval=approval, **args)
    assert info.value.decision.reason is Reason.DENY_APPROVAL_EXPIRED
    assert [r["action"] for r in env.events(routes_only=True)] == [
        "policy.route.allow_approved_remote",
        "policy.route.deny_approval_expired",
    ]


def test_an_authorisation_expires_with_its_approval_at_transfer_time(env: Env) -> None:
    result = env.result()
    auth = env.gate.require(
        CC,
        provider="cloudlm",
        base_url=CLOUD_URL,
        approval=env.approval(result),
        job_id=JOB,
        payload=result,
    )
    env.gate.check_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    env.clock.now = NOW + timedelta(minutes=15) - timedelta(microseconds=1)
    env.gate.check_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    env.clock.now = NOW + timedelta(minutes=15)
    with pytest.raises(PolicyTransferError, match="expired"):
        env.gate.check_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)


def test_an_approval_is_single_use_and_the_second_use_is_denied_and_audited(env: Env) -> None:
    """D-035: the first authorisation consumes the approval; a repeat needs a new approval."""
    result = env.result()
    approval = env.approval(result)
    args = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    env.gate.require(CC, approval=approval, **args)
    again = env.gate.authorise(CC, approval=approval, **args)
    assert not again.allowed and again.authorisation is None
    assert again.reason is Reason.DENY_APPROVAL_USED
    with pytest.raises(PolicyDenied):
        env.gate.require(CC, approval=approval, **args)
    assert [r["action"] for r in env.events(routes_only=True)] == [
        "policy.route.allow_approved_remote",
        "policy.route.deny_approval_used",
        "policy.route.deny_approval_used",
    ]
    fresh = env.approval(result, now=NOW - timedelta(seconds=1))  # a new, separate grant
    assert env.gate.authorise(CC, approval=fresh, **args).allowed


def test_a_denied_request_does_not_consume_the_approval(env: Env) -> None:
    result = env.result()
    approval = env.approval(result)
    wrong = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": "job-other"}
    assert env.gate.authorise(CC, approval=approval, payload=result, **wrong).reason is (
        Reason.DENY_APPROVAL_JOB
    )
    good = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    assert env.gate.authorise(CC, approval=approval, **good).allowed


def test_internal_remote_approvals_are_also_single_use(env: Env) -> None:
    result = env.result()
    approval = env.approval(result)
    args = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    assert env.gate.authorise(Sensitivity.INTERNAL, approval=approval, **args).allowed
    second = env.gate.authorise(Sensitivity.INTERNAL, approval=approval, **args)
    assert second.reason is Reason.DENY_APPROVAL_USED


def test_the_approval_stays_consumed_if_the_audit_write_fails(env: Env) -> None:
    result = env.result()
    approval = env.approval(result)
    args = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    original = env.gate._audit.append

    def broken(event: dict[str, object]) -> object:
        raise OSError("disk full")

    env.gate._audit.append = broken  # type: ignore[method-assign]
    with pytest.raises(PolicyAuditError):
        env.gate.authorise(CC, approval=approval, **args)
    env.gate._audit.append = original  # type: ignore[method-assign]
    assert env.gate.authorise(CC, approval=approval, **args).reason is Reason.DENY_APPROVAL_USED


def test_concurrent_uses_of_one_approval_yield_exactly_one_authorisation(env: Env) -> None:
    result = env.result()
    approval = env.approval(result)
    args = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    with ThreadPoolExecutor(max_workers=8) as pool:
        decisions = list(
            pool.map(lambda _: env.gate.authorise(CC, approval=approval, **args), range(8))
        )
    assert sum(d.allowed for d in decisions) == 1
    assert {d.reason for d in decisions if not d.allowed} == {Reason.DENY_APPROVAL_USED}


def test_default_gate_clock_is_real_utc_time(tmp_path: Path) -> None:
    registry = ProviderRegistry()
    registry.register("cloudlm", Locality.REMOTE, CLOUD_URL)
    gate = PolicyGate(AuditLog(tmp_path / "a.jsonl"), registry)
    result = R.redact("Statement")
    preview = build_transfer_preview(result, provider="cloudlm", base_url=CLOUD_URL)
    now = datetime.now(UTC)
    args = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}

    def grant(at: datetime) -> Approval:
        approval = Approval.grant_for(
            result, preview=preview, job_id=JOB, provider="cloudlm", approver="owner", now=at
        )
        gate.record_approval(approval)
        return approval

    assert gate.authorise(CC, approval=grant(now), **args).allowed
    stale = gate.authorise(CC, approval=grant(now - timedelta(hours=2)), **args)
    assert stale.reason is Reason.DENY_APPROVAL_EXPIRED


# =============================================================== owner requirements, 14 Dec 2026
# exact content AND destination shown; approval and transfer audited; no local-to-cloud fallback


def test_the_preview_shows_the_destination_the_warning_and_the_exact_content(env: Env) -> None:
    result = env.result("Client PAN ABCDE1234F statement")
    preview = env.preview(result)
    assert "Destination provider: cloudlm (REMOTE)" in preview.text
    assert f"Destination address: {CLOUD_URL}" in preview.text
    assert result.preview() in preview.text  # warning, mask summary, exact content
    assert result.text in preview.text and "ABCDE1234F" not in preview.text
    assert "residual sensitive information may remain" in preview.text.lower()
    assert preview.payload_sha256 == result.sha256 and preview.provider == "cloudlm"
    assert len(preview.sha256) == 64


def test_the_preview_hash_changes_with_the_destination_the_content_or_the_provider(
    env: Env,
) -> None:
    result = env.result()
    base = env.preview(result).sha256
    variants = {
        env.preview(result, "https://api.other.test/v1").sha256,
        env.preview(env.result("Statement for client two")).sha256,
        build_transfer_preview(result, provider="otherlm", base_url=CLOUD_URL).sha256,
    }
    assert base not in variants and len(variants) == 3


def test_a_preview_needs_a_genuine_result_and_a_well_formed_destination(env: Env) -> None:
    result = env.result()
    forged = RedactionResult(text="x", findings=())
    for bad in (forged, None, "text"):
        with pytest.raises(ValueError):
            build_transfer_preview(bad, provider="cloudlm", base_url=CLOUD_URL)  # type: ignore[arg-type]
    for url in ("", "api.cloud.test", "ftp://x.test", None, 5):
        with pytest.raises(ValueError):
            build_transfer_preview(result, provider="cloudlm", base_url=url)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        build_transfer_preview(result, provider="Bad Name", base_url=CLOUD_URL)


def test_an_approval_for_one_destination_cannot_be_used_for_another(env: Env) -> None:
    """Same provider name and payload, but the registered endpoint was moved: the person
    approved a preview that named a different address."""
    result = env.result()
    approval = env.approval(result)
    env.registry.register("cloudlm", Locality.REMOTE, "https://api.moved.test/v1")
    decision = env.gate.authorise(
        CC,
        provider="cloudlm",
        base_url="https://api.moved.test/v1",
        approval=approval,
        job_id=JOB,
        payload=result,
    )
    assert decision.reason is Reason.DENY_APPROVAL_PREVIEW and decision.authorisation is None


def test_an_approval_without_a_preview_hash_is_refused(env: Env) -> None:
    result = env.result()
    bare = Approval.grant(
        job_id=JOB, provider="cloudlm", payload_sha256=result.sha256, approver="owner", now=NOW
    )
    env.gate.record_approval(bare)
    decision = env.gate.authorise(
        CC, provider="cloudlm", base_url=CLOUD_URL, approval=bare, job_id=JOB, payload=result
    )
    assert decision.reason is Reason.DENY_APPROVAL_PREVIEW


def test_an_approval_that_was_never_recorded_in_the_audit_log_is_refused(env: Env) -> None:
    result = env.result()
    unrecorded = env.approval(result, record=False)
    args = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    decision = env.gate.authorise(CC, approval=unrecorded, **args)
    assert decision.reason is Reason.DENY_APPROVAL_NOT_RECORDED and decision.authorisation is None
    env.gate.record_approval(unrecorded)
    assert env.gate.authorise(CC, approval=unrecorded, **args).allowed


def test_an_approval_recorded_by_another_gate_is_not_trusted(env: Env, tmp_path: Path) -> None:
    result = env.result()
    approval = env.approval(result, record=False)
    other = PolicyGate(AuditLog(tmp_path / "other.jsonl"), env.registry, clock=env.clock)
    other.record_approval(approval)
    decision = env.gate.authorise(
        CC,
        provider="cloudlm",
        base_url=CLOUD_URL,
        approval=approval,
        job_id=JOB,
        payload=result,
    )
    assert decision.reason is Reason.DENY_APPROVAL_NOT_RECORDED


def test_recording_a_failed_approval_does_not_make_it_usable(tmp_path: Path) -> None:
    registry = ProviderRegistry()
    registry.register("cloudlm", Locality.REMOTE, CLOUD_URL)
    gate = PolicyGate(AuditLog(tmp_path / "missing" / "a.jsonl"), registry, clock=Clock())
    result = R.redact("Statement")
    approval = Approval.grant_for(
        result,
        preview=build_transfer_preview(result, provider="cloudlm", base_url=CLOUD_URL),
        job_id=JOB,
        provider="cloudlm",
        approver="owner",
        now=NOW,
    )
    with pytest.raises(PolicyAuditError):
        gate.record_approval(approval)
    assert gate._recorded_approvals == set()


def test_the_approval_audit_event_carries_the_preview_hash_and_no_content(env: Env) -> None:
    result = env.result("Client Ravi Kumar PAN ABCDE1234F")
    approval = env.approval(result)
    (row,) = env.events()
    assert row["action"] == "policy.approval.granted"
    assert row["object_hashes"]["preview"] == approval.preview_sha256  # type: ignore[index]
    assert row["object_hashes"]["payload"] == result.sha256  # type: ignore[index]
    text = env.path.read_text(encoding="utf-8")
    for needle in ("Ravi", "ABCDE1234F", "api.cloud.test", "cloudlm"):
        assert needle not in text


def _allowed_remote(env: Env) -> tuple[RedactionResult, Authorisation]:
    result = env.result("Client PAN ABCDE1234F statement")
    auth = env.gate.require(
        CC,
        provider="cloudlm",
        base_url=CLOUD_URL,
        approval=env.approval(result),
        job_id=JOB,
        payload=result,
    )
    return result, auth


def test_the_whole_cloud_flow_is_audited_in_order_approval_then_decision_then_transfer(
    env: Env,
) -> None:
    result, auth = _allowed_remote(env)
    env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    env.gate.end_transfer(auth, outcome="ok")
    rows = env.events()
    assert [r["action"] for r in rows] == [
        "policy.approval.granted",
        "policy.route.allow_approved_remote",
        "policy.transfer.begin",
        "policy.transfer.end",
    ]
    assert [r["outcome"] for r in rows] == ["ok", "ok", "ok", "ok"]
    assert all(r["job_id"] == JOB for r in rows)
    begin = rows[2]["object_hashes"]
    assert begin["payload"] == result.sha256  # type: ignore[index]
    assert set(begin) == {"provider", "registration", "authorisation", "payload"}  # type: ignore[arg-type]
    text = env.path.read_text(encoding="utf-8")
    for needle in ("ABCDE1234F", "api.cloud.test", "cloudlm", auth.nonce):
        assert needle not in text
    assert verify_chain(env.path).ok


def test_begin_transfer_checks_before_it_audits_and_audits_nothing_when_refused(
    env: Env,
) -> None:
    result, auth = _allowed_remote(env)
    before = len(env.events())
    with pytest.raises(PolicyTransferError):
        env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text="not the approved text")
    with pytest.raises(PolicyTransferError):
        env.gate.begin_transfer(auth, base_url="https://elsewhere.test", payload_text=result.text)
    with pytest.raises(PolicyTransferError):
        env.gate.begin_transfer("forged", base_url=CLOUD_URL, payload_text=result.text)
    assert len(env.events()) == before


def test_no_transfer_may_start_if_the_audit_write_fails(env: Env, tmp_path: Path) -> None:
    result, auth = _allowed_remote(env)
    env.path.unlink()
    env.path.mkdir()  # the log can no longer be appended to
    with pytest.raises(PolicyAuditError):
        env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    assert auth.nonce not in env.gate._open_transfers


def test_end_transfer_needs_a_begun_transfer_and_a_valid_outcome(env: Env) -> None:
    result, auth = _allowed_remote(env)
    with pytest.raises(PolicyTransferError, match="no transfer was begun"):
        env.gate.end_transfer(auth, outcome="ok")
    env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    for bad in ("done", "", None, "OK"):
        with pytest.raises(PolicyTransferError):
            env.gate.end_transfer(auth, outcome=bad)  # type: ignore[arg-type]
    env.gate.end_transfer(auth, outcome="failed")
    assert env.events()[-1]["outcome"] == "failed"
    with pytest.raises(PolicyTransferError):  # one end per begin
        env.gate.end_transfer(auth, outcome="ok")
    with pytest.raises(PolicyTransferError):
        env.gate.end_transfer("forged", outcome="ok")  # type: ignore[arg-type]


def test_local_transfers_are_audited_too(env: Env) -> None:
    auth = env.gate.require(CC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)
    env.gate.begin_transfer(auth, base_url=LOCAL_URL)
    env.gate.end_transfer(auth, outcome="ok")
    assert [r["action"] for r in env.events()][-2:] == [
        "policy.transfer.begin",
        "policy.transfer.end",
    ]


# ---- no automatic fallback from local to cloud


def test_a_fallback_from_local_to_cloud_is_denied_even_with_a_valid_recorded_approval(
    env: Env,
) -> None:
    result = env.result()
    approval = env.approval(result)
    cloud = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    assert env.gate.authorise(CC, approval=approval, **cloud).allowed  # a normal request is fine
    for sensitivity in Sensitivity:
        decision = env.gate.authorise(
            sensitivity, approval=approval, fallback_from="ollama", **cloud
        )
        assert decision.reason is Reason.DENY_FALLBACK_BOUNDARY
        assert decision.authorisation is None and not decision.allowed


def test_fallback_is_allowed_only_from_local_to_local(env: Env) -> None:
    ok = env.gate.authorise(
        CC, provider="bitnet", base_url=None, job_id=JOB, fallback_from="ollama"
    )
    assert ok.allowed and ok.reason is Reason.ALLOW_LOCAL
    for primary, target, url in (
        ("cloudlm", "ollama", LOCAL_URL),  # remote to local is not a permitted chain either
        ("nobody", "ollama", LOCAL_URL),  # unknown primary
    ):
        decision = env.gate.authorise(
            CC, provider=target, base_url=url, job_id=JOB, fallback_from=primary
        )
        assert decision.reason is Reason.DENY_FALLBACK_BOUNDARY
    for bad in (5, "Bad Name", b"ollama", object()):
        decision = env.gate.authorise(
            CC, provider="bitnet", base_url=None, job_id=JOB, fallback_from=bad
        )
        assert decision.reason is Reason.DENY_FALLBACK_BOUNDARY


def test_a_fallback_denial_is_audited_and_a_fresh_request_is_still_possible(env: Env) -> None:
    result = env.result()
    approval = env.approval(result)
    cloud = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    env.gate.authorise(CC, approval=approval, fallback_from="ollama", **cloud)
    assert env.events()[-1]["action"] == "policy.route.deny_fallback_boundary"
    assert env.events()[-1]["outcome"] == "denied"
    assert env.gate.authorise(CC, approval=approval, **cloud).allowed  # a deliberate request


# ===================================== hardening: authorisations are single-use, remote is https
# Independent review of PRs #13 and #14 (15 Dec 2026), finding 1 (CRITICAL) and finding 2 (HIGH).


def _local_auth(env: Env) -> Authorisation:
    return env.gate.require(CC, provider="ollama", base_url=LOCAL_URL, job_id=JOB)


def _cloud_auth(env: Env, result: RedactionResult) -> Authorisation:
    return env.gate.require(
        CC,
        provider="cloudlm",
        base_url=CLOUD_URL,
        approval=env.approval(result),
        job_id=JOB,
        payload=result,
    )


def _begin_events(env: Env) -> list[dict[str, object]]:
    return [r for r in env.events() if r["action"] == "policy.transfer.begin"]


def test_an_authorisation_cannot_start_a_second_transfer_after_a_completed_one(env: Env) -> None:
    result = env.result()
    auth = _cloud_auth(env, result)
    env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    env.gate.end_transfer(auth, outcome="ok")
    with pytest.raises(PolicyTransferError, match="already been used"):
        env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    with pytest.raises(PolicyTransferError, match="already been used"):
        env.gate.check_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    assert len(_begin_events(env)) == 1  # the refused attempt wrote no begin event


def test_an_authorisation_cannot_be_reused_after_a_failed_transfer(env: Env) -> None:
    result = env.result()
    auth = _cloud_auth(env, result)
    env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    env.gate.end_transfer(auth, outcome="failed")
    with pytest.raises(PolicyTransferError, match="already been used"):
        env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    assert len(_begin_events(env)) == 1


def test_a_second_begin_without_an_end_is_refused(env: Env) -> None:
    result = env.result()
    auth = _cloud_auth(env, result)
    env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    with pytest.raises(PolicyTransferError, match="already been used"):
        env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    env.gate.end_transfer(auth, outcome="ok")  # the first transfer can still be closed
    with pytest.raises(PolicyTransferError):
        env.gate.end_transfer(auth, outcome="ok")  # but only once


@pytest.mark.parametrize("kind", ["local", "cloud"])
def test_concurrent_begin_transfer_calls_let_exactly_one_through(env: Env, kind: str) -> None:
    result = env.result()
    local = kind == "local"
    auth = _local_auth(env) if local else _cloud_auth(env, result)
    url = LOCAL_URL if local else CLOUD_URL
    workers = 16
    barrier = threading.Barrier(workers)
    original = env.registry.resolve

    def resolve_after_all_have_passed_the_used_check(*args: object, **kwargs: object) -> object:
        # check_transfer resolves the registration after its "already used" check and before the
        # claim, so this holds every thread in that window: all of them have seen "unused".
        barrier.wait(timeout=10)
        return original(*args, **kwargs)  # type: ignore[arg-type]

    env.registry.resolve = resolve_after_all_have_passed_the_used_check  # type: ignore[method-assign]

    def attempt(_: int) -> bool:
        try:
            env.gate.begin_transfer(auth, base_url=url, payload_text=result.text)
        except PolicyTransferError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(attempt, range(workers)))
    env.registry.resolve = original  # type: ignore[method-assign]
    assert outcomes.count(True) == 1
    assert len(_begin_events(env)) == 1
    assert verify_chain(env.path).ok


def test_local_and_public_authorisations_are_single_use_too(env: Env) -> None:
    auth = _local_auth(env)
    env.gate.begin_transfer(auth, base_url=LOCAL_URL, payload_text=None)
    env.gate.end_transfer(auth, outcome="ok")
    with pytest.raises(PolicyTransferError, match="already been used"):
        env.gate.begin_transfer(auth, base_url=LOCAL_URL, payload_text=None)
    fresh = _local_auth(env)  # a new, audited authorisation is simply required
    env.gate.begin_transfer(fresh, base_url=LOCAL_URL, payload_text=None)


def test_checking_a_transfer_does_not_consume_the_authorisation(env: Env) -> None:
    result = env.result()
    auth = _cloud_auth(env, result)
    for _ in range(3):
        env.gate.check_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)


def test_a_refused_begin_does_not_consume_the_authorisation(env: Env) -> None:
    result = env.result()
    auth = _cloud_auth(env, result)
    with pytest.raises(PolicyTransferError, match="payload differs"):
        env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text="something else")
    with pytest.raises(PolicyTransferError, match="registration or endpoint changed"):
        env.gate.begin_transfer(
            auth, base_url="https://api.other.test/v1", payload_text=result.text
        )
    env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)


def test_the_authorisation_stays_used_if_the_begin_audit_write_fails(env: Env) -> None:
    result = env.result()
    auth = _cloud_auth(env, result)
    original = env.gate._audit.append

    def broken(event: dict[str, object]) -> object:
        raise OSError("disk full")

    env.gate._audit.append = broken  # type: ignore[method-assign]
    with pytest.raises(PolicyAuditError):
        env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    env.gate._audit.append = original  # type: ignore[method-assign]
    with pytest.raises(PolicyTransferError, match="already been used"):
        env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    assert _begin_events(env) == []


def test_a_new_authorisation_for_a_repeat_send_needs_a_new_approval(env: Env) -> None:
    result = env.result()
    approval = env.approval(result)
    args = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    auth = env.gate.require(CC, approval=approval, **args)
    env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    env.gate.end_transfer(auth, outcome="ok")
    again = env.gate.authorise(CC, approval=approval, **args)
    assert again.reason is Reason.DENY_APPROVAL_USED


def test_the_restart_limitation_is_real_and_documented(env: Env, tmp_path: Path) -> None:
    """Characterisation, not an endorsement: use is tracked in one gate's memory (D-035). A new
    gate on the same log forgets it; re-recording an unexpired approval makes it usable again.
    Durable tracking is future work for the SQLite job store (see the T-005 handoff)."""
    result = env.result()
    approval = env.approval(result)
    args = {"provider": "cloudlm", "base_url": CLOUD_URL, "job_id": JOB, "payload": result}
    env.gate.require(CC, approval=approval, **args)
    registry = ProviderRegistry()
    registry.register("cloudlm", Locality.REMOTE, CLOUD_URL)
    restarted = PolicyGate(env.log, registry, clock=env.clock)
    assert restarted.authorise(CC, approval=approval, **args).reason is (
        Reason.DENY_APPROVAL_NOT_RECORDED
    )
    restarted.record_approval(approval)
    assert restarted.authorise(CC, approval=approval, **args).allowed  # the known gap
    assert "KNOWN LIMITATION (restart and multiple gates)" in (policy.__doc__ or "")


# ---- finding 2: remote endpoints must be https


@pytest.mark.parametrize(
    "url",
    [
        "http://api.cloud.test/v1",
        "http://api.cloud.test",
        "http://localhost:8080",
        "http://127.0.0.1:9",
        "HTTP://api.cloud.test/v1",
        "ftp://api.cloud.test",
        "ws://api.cloud.test",
        "//api.cloud.test/v1",
        "api.cloud.test",
        "https://",
        "https:///path",
    ],
)
def test_a_remote_provider_cannot_be_registered_over_plain_http_or_a_bad_url(url: str) -> None:
    registry = ProviderRegistry()
    with pytest.raises(PolicyError, match="https"):
        registry.register("cloudlm", Locality.REMOTE, url)
    assert registry.locality_of("cloudlm") is None  # nothing was registered


@pytest.mark.parametrize(
    "url",
    ["https://api.cloud.test", "https://api.cloud.test/v1", "https://api.cloud.test:8443/v1/"],
)
def test_a_remote_provider_can_be_registered_over_https(url: str) -> None:
    registry = ProviderRegistry()
    assert registry.register("cloudlm", Locality.REMOTE, url).locality is Locality.REMOTE


def test_loopback_local_providers_keep_working_over_http(env: Env) -> None:
    assert env.registry.locality_of("ollama") is Locality.LOCAL
    assert _local_auth(env).locality is Locality.LOCAL
    registry = ProviderRegistry()
    for url in ("http://127.0.0.1:11434", "http://localhost:8080", "http://[::1]:9/"):
        assert registry.register("ollama", Locality.LOCAL, url).locality is Locality.LOCAL


def test_re_registering_a_remote_provider_over_http_leaves_the_https_entry_intact(
    env: Env,
) -> None:
    with pytest.raises(PolicyError):
        env.registry.register("cloudlm", Locality.REMOTE, "http://api.cloud.test/v1")
    result = env.result()
    assert _cloud_auth(env, result).provider == "cloudlm"


def test_a_remote_request_using_an_http_address_is_denied_and_audited(env: Env) -> None:
    result = env.result()
    decision = env.gate.authorise(
        CC,
        provider="cloudlm",
        base_url="http://api.cloud.test/v1",
        job_id=JOB,
        payload=result,
        approval=env.approval(result),
    )
    assert decision.reason is Reason.DENY_PROVIDER_CHANGED and decision.authorisation is None
    assert env.events(routes_only=True)[-1]["action"] == "policy.route.deny_provider_changed"


def test_the_preview_cannot_be_built_for_an_http_destination(env: Env) -> None:
    result = env.result()
    for url in ("http://api.cloud.test/v1", "ftp://api.cloud.test", "https://"):
        with pytest.raises(ValueError, match="invalid provider or destination"):
            build_transfer_preview(result, provider="cloudlm", base_url=url)


def test_the_approval_preview_names_the_exact_https_destination(env: Env) -> None:
    result = env.result("Client PAN ABCDE1234F statement")
    preview = env.preview(result)
    assert f"Destination address: {CLOUD_URL}\n" in preview.text
    assert "Destination address: https://" in preview.text and "http://" not in preview.text
    other = env.preview(result, "https://api.cloud.test/v2")
    assert other.sha256 != preview.sha256  # a different destination is a different preview


# ================================== follow-up: credentials in remote URLs, deterministic race test

CANARY = "zq7canaryzq7"


@pytest.mark.parametrize(
    "url",
    [
        "https://alice@api.cloud.test/v1",  # username only
        f"https://:{CANARY}@api.cloud.test/v1",  # password only
        f"https://alice:{CANARY}@api.cloud.test/v1",  # both
        "https://@api.cloud.test/v1",  # empty userinfo
        "https://api.cloud.test/v1#frag",
        "https://api.cloud.test/v1#",
        "https://api.cloud.test/v1?x=1#frag",
        f"https://api.cloud.test/v1?api_key={CANARY}",
        f"https://api.cloud.test/v1?apiKey={CANARY}",
        f"https://api.cloud.test/v1?API-KEY={CANARY}",
        f"https://api.cloud.test/v1?access_token={CANARY}",
        f"https://api.cloud.test/v1?password={CANARY}",
        f"https://api.cloud.test/v1?x=1&secret={CANARY}",
        f"https://api.cloud.test/v1?x=1;token={CANARY}",
        f"https://api.cloud.test/v1?%61pi%5Fkey={CANARY}",
        f"https://api.cloud.test/v1?%74oken={CANARY}",  # needs percent-decoding to be seen
        f"https://api.cloud.test/v1?auth={CANARY}",
        f"https://api.cloud.test/v1?signature={CANARY}",
        f"https://api.cloud.test/v1?{CANARY}",  # nameless parameter
        f"https://api.cloud.test/v1?={CANARY}",
        f"https://api.cloud.test/v1?user={CANARY}",
    ],
)
def test_a_remote_url_with_credentials_or_a_fragment_is_refused_without_leaking_it(
    url: str,
) -> None:
    registry = ProviderRegistry()
    with pytest.raises(PolicyError) as info:
        registry.register("cloudlm", Locality.REMOTE, url)
    for leaked in (CANARY, "alice", "api.cloud.test", url):
        assert leaked not in str(info.value) and leaked not in repr(info.value)
    assert registry.locality_of("cloudlm") is None
    with pytest.raises(ValueError, match="invalid provider or destination") as preview_error:
        build_transfer_preview(R.redact("x"), provider="cloudlm", base_url=url)
    assert CANARY not in str(preview_error.value) and "alice" not in str(preview_error.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://api.cloud.test",
        "https://api.cloud.test/v1",
        "https://api.cloud.test:8443/v1/",
        "https://api.cloud.test/v1?api-version=2024-02-01",
        "https://api.cloud.test/v1?region=in&model=small",
        "https://api.cloud.test/v1/users/models",  # path words are not query names
        "https://[2001:db8::1]:8443/v1",
    ],
)
def test_ordinary_https_endpoints_are_still_accepted(url: str) -> None:
    assert ProviderRegistry().register("cloudlm", Locality.REMOTE, url).locality is Locality.REMOTE


def test_a_credential_url_cannot_reach_a_decision_an_audit_record_or_a_preview(env: Env) -> None:
    result = env.result()
    bad = f"https://alice:{CANARY}@api.cloud.test/v1?api_key={CANARY}#f"
    decision = env.gate.authorise(
        CC,
        provider="cloudlm",
        base_url=bad,
        job_id=JOB,
        payload=result,
        approval=env.approval(result),
    )
    assert decision.authorisation is None and not decision.allowed
    assert decision.reason is Reason.DENY_PROVIDER_CHANGED
    blob = env.path.read_text(encoding="utf-8") + repr(decision)
    for leaked in (CANARY, "alice", "api.cloud.test", "api_key"):
        assert leaked not in blob
    with pytest.raises(PolicyDenied) as info:
        env.gate.require(CC, provider="cloudlm", base_url=bad, job_id=JOB, payload=result)
    assert CANARY not in str(info.value) and "alice" not in str(info.value)


def test_re_registering_over_a_credential_url_keeps_the_clean_entry(env: Env) -> None:
    with pytest.raises(PolicyError):
        env.registry.register("cloudlm", Locality.REMOTE, f"https://a:{CANARY}@x.test/v1")
    assert _cloud_auth(env, env.result()).provider == "cloudlm"


def test_http_remote_registration_is_still_refused_and_loopback_local_http_still_works() -> None:
    registry = ProviderRegistry()
    for url in ("http://api.cloud.test/v1", "http://localhost:8080", "http://127.0.0.1:9"):
        with pytest.raises(PolicyError):
            registry.register("cloudlm", Locality.REMOTE, url)
    for url in ("http://127.0.0.1:11434", "http://localhost:8080", "http://[::1]:9/"):
        assert registry.register("ollama", Locality.LOCAL, url).locality is Locality.LOCAL


class _RendezvousSet(set[str]):
    """A set whose SECOND membership test per thread (begin_transfer's claim; the first is
    check_transfer's read) tries to meet the other thread at a barrier. Without a lock around
    claim, both threads meet there having both seen "unused", and both claim: the race is forced,
    not hoped for. With the lock only one thread can be inside, so the barrier times out (once;
    afterwards it is broken and passes straight through) and the outcome is unchanged."""

    def __init__(self, barrier: threading.Barrier) -> None:
        super().__init__()
        self.barrier = barrier
        self.calls = threading.local()
        self.met = threading.Event()  # set only if two threads were inside the claim together

    def __contains__(self, item: object) -> bool:
        seen = item in set(self)  # the real answer, computed BEFORE any pause
        count = getattr(self.calls, "n", 0) + 1
        self.calls.n = count
        if count == 2:
            try:
                self.barrier.wait()
                self.met.set()
            except threading.BrokenBarrierError:
                pass
        return seen


def test_two_threads_cannot_both_claim_one_authorisation_even_when_forced_to_meet(
    env: Env,
) -> None:
    result = env.result()
    auth = _cloud_auth(env, result)
    barrier = threading.Barrier(2, timeout=0.5)
    claimed = _RendezvousSet(barrier)
    env.gate._used_authorisations = claimed  # type: ignore[assignment]
    start = threading.Barrier(2)
    outcomes: list[str] = []
    outcome_lock = threading.Lock()

    def attempt() -> None:
        start.wait()
        try:
            env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
            outcome = "claimed"
        except PolicyTransferError as error:
            outcome = f"refused: {error}"
        with outcome_lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads)

    assert sorted(outcomes) == ["claimed", "refused: authorisation has already been used"]
    assert not claimed.met.is_set()  # the lock kept them apart; they never met inside the claim
    assert len(_begin_events(env)) == 1  # exactly one audited begin
    assert env.gate._open_transfers == {auth.nonce}
    assert set(claimed) == {auth.nonce}
    assert verify_chain(env.path).ok
    env.gate.end_transfer(auth, outcome="ok")  # the one claimed transfer can be closed once
    assert env.gate._open_transfers == set()
    with pytest.raises(PolicyTransferError, match="already been used"):
        env.gate.begin_transfer(auth, base_url=CLOUD_URL, payload_text=result.text)
    assert len(_begin_events(env)) == 1


def test_the_rendezvous_set_really_forces_the_race_when_nothing_protects_the_claim() -> None:
    """Self-test of the test device: two threads that each do the claim's check-then-add with
    no lock DO meet and both see 'unused'. If this ever stops holding, the test above proves
    nothing."""
    barrier = threading.Barrier(2, timeout=5)
    used = _RendezvousSet(barrier)
    wins: list[int] = []

    def unprotected_claim(n: int) -> None:
        _ = "x" in used  # first membership test (the check_transfer read)
        if "x" not in used:  # second membership test (the claim); the barrier is here
            used.add("x")
            wins.append(n)

    threads = [threading.Thread(target=unprotected_claim, args=(n,)) for n in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert used.met.is_set() and len(wins) == 2
