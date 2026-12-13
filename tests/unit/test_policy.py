"""T-005 policy gate tests. All identifiers and payloads are synthetic."""

from __future__ import annotations

import itertools
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.audit import AuditLog, verify_chain
from core.policy import (
    DEFAULT_APPROVAL_LIFETIME,
    MAX_APPROVAL_LIFETIME,
    Approval,
    Decision,
    Locality,
    PolicyAuditError,
    PolicyDenied,
    PolicyError,
    PolicyGate,
    Reason,
    Sensitivity,
    Verdict,
    decide_route,
    fallback_permitted,
    is_loopback_endpoint,
    register_provider,
)
from core.redaction import StructuredIdentifierRedactor, payload_sha256

JOB = "job-0001"
PROVIDER = "cloudlm"
HASH_A = payload_sha256("payload A")
HASH_B = payload_sha256("payload B")
NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC)
CHECK = NOW + timedelta(minutes=1)  # the moment decisions are made in these tests


def approval(**over: object) -> Approval:
    fields: dict[str, object] = {
        "job_id": JOB,
        "provider": PROVIDER,
        "payload_sha256": HASH_A,
        "approver": "owner",
        "approved_at": NOW,
        "expires_at": NOW + timedelta(minutes=15),
    }
    fields.update(over)
    return Approval(**fields)  # type: ignore[arg-type]


def route(
    sensitivity: object,
    locality: object,
    appr: object = None,
    *,
    job: object = JOB,
    provider: object = PROVIDER,
    payload: object = HASH_A,
    now: object = CHECK,
) -> Decision:
    return decide_route(
        sensitivity,
        locality,
        appr,
        job_id=job,
        provider=provider,
        payload_sha256=payload,
        now=now,
    )


# ------------------------------------------------------------------ decision table

APPROVAL_CASES: dict[str, object] = {
    "none": None,
    "valid": approval(),
    "wrong_job": approval(job_id="job-0002"),
    "wrong_provider": approval(provider="otherlm"),
    "wrong_payload": approval(payload_sha256=HASH_B),
    "not_an_approval": "approved",
}

EXPECTED_REMOTE_APPROVAL: dict[str, Reason] = {
    "none": Reason.DENY_APPROVAL_REQUIRED,
    "valid": Reason.ALLOW_APPROVED_REMOTE,
    "wrong_job": Reason.DENY_APPROVAL_JOB,
    "wrong_provider": Reason.DENY_APPROVAL_PROVIDER,
    "wrong_payload": Reason.DENY_APPROVAL_PAYLOAD,
    "not_an_approval": Reason.DENY_APPROVAL_INVALID,
}


@pytest.mark.parametrize("sensitivity", list(Sensitivity))
@pytest.mark.parametrize("case", list(APPROVAL_CASES))
def test_local_providers_are_always_allowed_whatever_the_approval(
    sensitivity: Sensitivity, case: str
) -> None:
    decision = route(sensitivity, Locality.LOCAL, APPROVAL_CASES[case])
    assert decision.allowed
    assert decision.reason is Reason.ALLOW_LOCAL
    assert decision.approval_fingerprint is None


@pytest.mark.parametrize("case", list(APPROVAL_CASES))
def test_public_data_may_go_remote_without_approval(case: str) -> None:
    decision = route(Sensitivity.PUBLIC, Locality.REMOTE, APPROVAL_CASES[case])
    assert decision.allowed
    assert decision.reason is Reason.ALLOW_PUBLIC_REMOTE


@pytest.mark.parametrize("sensitivity", [Sensitivity.INTERNAL, Sensitivity.CLIENT_CONFIDENTIAL])
@pytest.mark.parametrize("case", list(APPROVAL_CASES))
def test_confidential_and_internal_remote_need_an_exactly_matching_approval(
    sensitivity: Sensitivity, case: str
) -> None:
    decision = route(sensitivity, Locality.REMOTE, APPROVAL_CASES[case])
    assert decision.reason is EXPECTED_REMOTE_APPROVAL[case]
    assert decision.allowed == (case == "valid")


def test_client_confidential_remote_is_denied_by_default() -> None:
    decision = route(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE)
    assert not decision.allowed
    assert decision.verdict is Verdict.DENY
    assert decision.reason is Reason.DENY_APPROVAL_REQUIRED


def test_the_only_remote_client_confidential_allow_is_a_fully_matching_approval() -> None:
    """Exhaustive: vary each binding field independently; only the exact match is allowed."""
    jobs = [JOB, "job-0002"]
    providers = [PROVIDER, "otherlm"]
    payloads = [HASH_A, HASH_B]
    for job, provider, payload in itertools.product(jobs, providers, payloads):
        appr = approval(job_id=job, provider=provider, payload_sha256=payload)
        decision = route(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, appr)
        assert decision.allowed == (job == JOB and provider == PROVIDER and payload == HASH_A)


def test_approval_for_payload_a_cannot_authorise_payload_b() -> None:
    redactor = StructuredIdentifierRedactor()
    first = redactor.redact("Statement for client one")
    second = redactor.redact("Statement for client two")
    appr = approval(payload_sha256=first.sha256)
    assert route(
        Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, appr, payload=first.sha256
    ).allowed
    assert not route(
        Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, appr, payload=second.sha256
    ).allowed


def test_a_single_changed_character_voids_the_approval() -> None:
    base = "redacted payload"
    appr = approval(payload_sha256=payload_sha256(base))
    for changed in (base + " ", base.upper(), base[:-1], "x" + base):
        decision = route(
            Sensitivity.CLIENT_CONFIDENTIAL,
            Locality.REMOTE,
            appr,
            payload=payload_sha256(changed),
        )
        assert decision.reason is Reason.DENY_APPROVAL_PAYLOAD


# ------------------------------------------------------------------ fail closed


class _AlwaysEqual:
    def __eq__(self, other: object) -> bool:
        return True

    def __hash__(self) -> int:
        return 0


BAD_ENUM_VALUES: list[object] = [
    None,
    "client_confidential",
    "CLIENT_CONFIDENTIAL",
    "local",
    "remote",
    "",
    0,
    1,
    True,
    b"local",
    ["local"],
    object(),
    _AlwaysEqual(),
]


@pytest.mark.parametrize("bad", BAD_ENUM_VALUES)
def test_unknown_sensitivity_is_denied_for_every_locality(bad: object) -> None:
    for locality in (*Locality, "local", None):
        decision = route(bad, locality, approval())
        assert not decision.allowed
        assert decision.reason is Reason.DENY_UNKNOWN_SENSITIVITY


@pytest.mark.parametrize("bad", BAD_ENUM_VALUES)
def test_unknown_locality_is_denied_for_every_sensitivity(bad: object) -> None:
    for sensitivity in Sensitivity:
        decision = route(sensitivity, bad, approval())
        assert not decision.allowed
        assert decision.reason is Reason.DENY_UNKNOWN_LOCALITY


class _Str(str):
    pass


BAD_IDS: list[object] = [
    None,
    "",
    " ",
    "a b",
    "job/1",
    "../x",
    "é",
    5,
    b"job-1",
    "x" * 65,
    _Str(JOB),
]
BAD_NAMES: list[object] = [None, "", "Cloud", "1cloud", "a b", "x" * 33, 5, _Str(PROVIDER)]
BAD_HASHES: list[object] = [
    None,
    "",
    HASH_A.upper(),
    HASH_A[:-1],
    HASH_A + "0",
    "g" * 64,
    5,
    HASH_A.encode(),
    _Str(HASH_A),
]


@pytest.mark.parametrize("sensitivity", list(Sensitivity))
@pytest.mark.parametrize("locality", list(Locality))
def test_malformed_request_fields_are_denied_even_for_local_and_public(
    sensitivity: Sensitivity, locality: Locality
) -> None:
    for bad in BAD_IDS:
        assert (
            route(sensitivity, locality, approval(), job=bad).reason is Reason.DENY_INVALID_REQUEST
        )
    for bad in BAD_NAMES:
        assert (
            route(sensitivity, locality, approval(), provider=bad).reason
            is Reason.DENY_INVALID_REQUEST
        )
    for bad in BAD_HASHES:
        assert (
            route(sensitivity, locality, approval(), payload=bad).reason
            is Reason.DENY_INVALID_REQUEST
        )


def test_decide_route_never_raises_on_hostile_input() -> None:
    hostile = [None, object(), _AlwaysEqual(), 5, "x", [], {}, b"x", float("nan")]
    for a, b, c, d, e, f, g in itertools.product(
        hostile, hostile, hostile, [None, JOB], hostile, hostile, [None, CHECK, "now"]
    ):
        decision = decide_route(a, b, c, job_id=d, provider=e, payload_sha256=f, now=g)
        assert not decision.allowed


def test_a_forged_approval_object_is_not_accepted() -> None:
    class Forged:
        job_id = JOB
        provider = PROVIDER
        payload_sha256 = HASH_A
        approver = "owner"
        approved_at = NOW
        expires_at = NOW + timedelta(minutes=15)

        def fingerprint(self) -> str:
            return HASH_A

    decision = route(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, Forged())
    assert decision.reason is Reason.DENY_APPROVAL_INVALID


def test_an_approval_subclass_is_not_accepted() -> None:
    class Sub(Approval):
        pass

    sub = Sub(JOB, PROVIDER, HASH_A, "owner", NOW, NOW + timedelta(minutes=5))
    decision = route(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, sub)
    assert decision.reason is Reason.DENY_APPROVAL_INVALID


def test_decision_cannot_be_built_with_a_contradictory_verdict() -> None:
    with pytest.raises(ValueError):
        Decision(Verdict.ALLOW, Reason.DENY_APPROVAL_REQUIRED)
    with pytest.raises(ValueError):
        Decision(Verdict.DENY, Reason.ALLOW_LOCAL)


def test_decisions_are_immutable() -> None:
    decision = route(Sensitivity.PUBLIC, Locality.LOCAL)
    with pytest.raises(AttributeError):
        decision.verdict = Verdict.DENY  # type: ignore[misc]


# ------------------------------------------------------------------ approval object


def test_approval_validates_every_field() -> None:
    for bad in BAD_IDS:
        with pytest.raises(ValueError):
            approval(job_id=bad)
    for bad in BAD_NAMES:
        with pytest.raises(ValueError):
            approval(provider=bad)
        with pytest.raises(ValueError):
            approval(approver=bad)
    for bad in BAD_HASHES:
        with pytest.raises(ValueError):
            approval(payload_sha256=bad)


def test_approval_requires_a_timezone_aware_timestamp() -> None:
    for bad in (datetime(2026, 12, 13, 12, 0, 0), "2026-12-13", None, 0):
        with pytest.raises(ValueError):
            approval(approved_at=bad)
        with pytest.raises(ValueError):
            approval(expires_at=bad)
    ist = timezone(timedelta(hours=5, minutes=30))
    approval(
        approved_at=datetime(2026, 12, 13, 17, 30, tzinfo=ist),
        expires_at=datetime(2026, 12, 13, 17, 40, tzinfo=ist),
    )


def test_approval_fingerprint_is_stable_and_binds_every_field() -> None:
    base = approval()
    assert base.fingerprint() == approval().fingerprint()
    assert len(base.fingerprint()) == 64
    variants = [
        approval(job_id="job-0002"),
        approval(provider="otherlm"),
        approval(payload_sha256=HASH_B),
        approval(approver="partner"),
        approval(approved_at=NOW + timedelta(seconds=1)),
        approval(expires_at=NOW + timedelta(minutes=16)),
    ]
    assert len({base.fingerprint(), *(v.fingerprint() for v in variants)}) == 7


def test_approval_fingerprint_is_the_same_instant_in_any_timezone() -> None:
    zone = timezone(timedelta(hours=5, minutes=30))
    shifted = approval(
        approved_at=NOW.astimezone(zone), expires_at=(NOW + timedelta(minutes=15)).astimezone(zone)
    )
    assert shifted.fingerprint() == approval().fingerprint()


# ------------------------------------------------------------------ fallback


def test_fallback_may_only_go_local_to_local() -> None:
    assert fallback_permitted(Locality.LOCAL, Locality.LOCAL)
    assert not fallback_permitted(Locality.LOCAL, Locality.REMOTE)
    assert not fallback_permitted(Locality.REMOTE, Locality.LOCAL)
    assert not fallback_permitted(Locality.REMOTE, Locality.REMOTE)
    for bad in BAD_ENUM_VALUES:
        assert not fallback_permitted(bad, Locality.LOCAL)
        assert not fallback_permitted(Locality.LOCAL, bad)


# ------------------------------------------------------------------ loopback / registration


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost",
        "http://localhost:8080/v1",
        "https://LOCALHOST/",
        "http://localhost./",
        "http://127.0.0.1:11434",
        "http://127.0.0.1",
        "http://127.1.2.3/",
        "http://[::1]:8000/",
        "http://[::ffff:127.0.0.1]/",
        "https://127.0.0.1:443/x?y=1",
    ],
)
def test_loopback_endpoints_are_recognised(url: str) -> None:
    assert is_loopback_endpoint(url)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "localhost",
        "//localhost",
        "ftp://localhost/",
        "file:///etc/passwd",
        "http://example.com",
        "http://localhost.example.com",
        "http://notlocalhost/",
        "http://evillocalhost:80/",
        "http://xlocalhost.",
        "http://127.0.0.1.example.com",
        "http://127.0.0.1@example.com/",
        "http://localhost@example.com/",
        "http://example.com#@127.0.0.1",
        "http://example.com\\@127.0.0.1/",
        "http://0.0.0.0/",
        "http://10.0.0.5/",
        "http://192.168.1.2/",
        "http://169.254.169.254/",
        "http://2130706433/",
        "http://0x7f.0.0.1/",
        "http://0177.0.0.1/",
        "http://127.1/",
        "http://[::]/",
        "http://[::ffff:8.8.8.8]/",
        "http://[::1%25eth0]/",
        "http://localhost:99999/",
        "http://localhost:abc/",
        "http://local​host/",
        "http://localhost /",
        "http://localhost\n.example.com",
        "http://ｌｏｃａｌｈｏｓｔ/",
        "http://" + "a" * 3000,
    ],
)
def test_non_loopback_or_tricky_endpoints_are_not_loopback(url: str) -> None:
    assert not is_loopback_endpoint(url)


def test_loopback_check_rejects_non_strings() -> None:
    for bad in (None, 5, b"http://localhost", _Str("http://example.com"), ["http://localhost"]):
        assert not is_loopback_endpoint(bad)


def test_loopback_check_does_not_resolve_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("DNS must not be used")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    monkeypatch.setattr(socket, "gethostbyname", boom)
    assert not is_loopback_endpoint("http://my-local-model.internal/")
    assert is_loopback_endpoint("http://localhost:1234")


def test_a_local_label_on_a_non_loopback_host_is_refused_at_registration() -> None:
    for url in ("http://example.com", "https://api.cloud.test/v1", "http://10.1.1.1:8080"):
        with pytest.raises(PolicyError):
            register_provider("sneaky", Locality.LOCAL, url)


def test_a_local_label_on_loopback_or_no_endpoint_is_accepted() -> None:
    assert register_provider("ollama", Locality.LOCAL, "http://127.0.0.1:11434").locality is (
        Locality.LOCAL
    )
    assert register_provider("bitnet", Locality.LOCAL).locality is Locality.LOCAL


def test_remote_registration_needs_an_endpoint_but_may_be_loopback() -> None:
    with pytest.raises(PolicyError):
        register_provider("cloudlm", Locality.REMOTE)
    assert register_provider("cloudlm", Locality.REMOTE, "https://api.cloud.test").locality is (
        Locality.REMOTE
    )
    assert register_provider("proxy", Locality.REMOTE, "http://localhost:9").locality is (
        Locality.REMOTE
    )


def test_registration_rejects_bad_names_and_unknown_localities() -> None:
    for bad in BAD_NAMES:
        with pytest.raises(PolicyError):
            register_provider(bad, Locality.LOCAL)
    for bad in BAD_ENUM_VALUES:
        with pytest.raises(PolicyError):
            register_provider("ollama", bad, "http://localhost")


def test_registration_does_not_keep_or_leak_the_endpoint() -> None:
    reg = register_provider("cloudlm", Locality.REMOTE, "https://user:pw@api.cloud.test/v1?k=zz")
    assert "api.cloud.test" not in repr(reg)
    assert "pw" not in repr(reg)
    with pytest.raises(PolicyError) as info:
        register_provider("sneaky", Locality.LOCAL, "https://user:pw@api.cloud.test/v1")
    assert "api.cloud.test" not in str(info.value)
    assert "pw" not in str(info.value)


# ------------------------------------------------------------------ audited gate


def events(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def make_gate(tmp_path: Path) -> tuple[PolicyGate, Path]:
    path = tmp_path / "audit.jsonl"
    return PolicyGate(AuditLog(path), clock=lambda: CHECK), path


def test_every_decision_writes_one_content_free_audit_event(tmp_path: Path) -> None:
    gate, path = make_gate(tmp_path)
    gate.authorise(
        Sensitivity.CLIENT_CONFIDENTIAL,
        Locality.REMOTE,
        None,
        job_id=JOB,
        provider=PROVIDER,
        payload_sha256=HASH_A,
    )
    gate.authorise(
        Sensitivity.CLIENT_CONFIDENTIAL,
        Locality.REMOTE,
        approval(),
        job_id=JOB,
        provider=PROVIDER,
        payload_sha256=HASH_A,
    )
    gate.authorise(
        Sensitivity.CLIENT_CONFIDENTIAL,
        Locality.LOCAL,
        None,
        job_id=JOB,
        provider="ollama",
        payload_sha256=HASH_A,
    )
    gate.authorise(
        "bogus", Locality.LOCAL, None, job_id=JOB, provider="ollama", payload_sha256=HASH_A
    )
    rows = events(path)
    assert [r["action"] for r in rows] == [
        "policy.route.deny_approval_required",
        "policy.route.allow_approved_remote",
        "policy.route.allow_local",
        "policy.route.deny_unknown_sensitivity",
    ]
    assert [r["outcome"] for r in rows] == ["denied", "ok", "ok", "denied"]
    assert all(r["actor"] == "policy" for r in rows)
    assert rows[0]["job_id"] == JOB
    assert set(rows[0]["object_hashes"]) == {"payload", "provider"}  # type: ignore[arg-type]
    assert set(rows[1]["object_hashes"]) == {"payload", "provider", "approval"}  # type: ignore[arg-type]
    assert rows[3]["object_hashes"] == {}
    assert verify_chain(path).ok


def test_audit_events_never_contain_the_payload_provider_name_or_endpoint(tmp_path: Path) -> None:
    gate, path = make_gate(tmp_path)
    client_text = "Client Ravi Kumar PAN ABCDE1234F account 123456789012"
    digest = payload_sha256(client_text)
    gate.authorise(
        Sensitivity.CLIENT_CONFIDENTIAL,
        Locality.REMOTE,
        None,
        job_id=JOB,
        provider="cloudlm",
        payload_sha256=digest,
    )
    text = path.read_text(encoding="utf-8")
    for needle in ("Ravi", "ABCDE1234F", "123456789012", "cloudlm", "http"):
        assert needle not in text
    assert digest in text


def test_allowed_decision_is_not_returned_when_the_audit_write_fails(tmp_path: Path) -> None:
    gate = PolicyGate(AuditLog(tmp_path / "missing_dir" / "audit.jsonl"))
    with pytest.raises(PolicyAuditError):
        gate.authorise(
            Sensitivity.PUBLIC,
            Locality.LOCAL,
            None,
            job_id=JOB,
            provider="ollama",
            payload_sha256=HASH_A,
        )
    with pytest.raises(PolicyAuditError):
        gate.require(
            Sensitivity.CLIENT_CONFIDENTIAL,
            Locality.LOCAL,
            None,
            job_id=JOB,
            provider="ollama",
            payload_sha256=HASH_A,
        )


def test_audit_failure_does_not_leak_internal_details(tmp_path: Path) -> None:
    gate = PolicyGate(AuditLog(tmp_path / "nope" / "secret_name.jsonl"))
    with pytest.raises(PolicyAuditError) as info:
        gate.authorise(
            Sensitivity.PUBLIC,
            Locality.LOCAL,
            None,
            job_id=JOB,
            provider="ollama",
            payload_sha256=HASH_A,
        )
    assert "secret_name" not in str(info.value)
    assert info.value.__cause__ is None


def test_require_raises_policy_denied_with_the_decision(tmp_path: Path) -> None:
    gate, path = make_gate(tmp_path)
    with pytest.raises(PolicyDenied) as info:
        gate.require(
            Sensitivity.CLIENT_CONFIDENTIAL,
            Locality.REMOTE,
            None,
            job_id=JOB,
            provider=PROVIDER,
            payload_sha256=HASH_A,
        )
    assert info.value.decision.reason is Reason.DENY_APPROVAL_REQUIRED
    assert len(events(path)) == 1  # the denial was audited before it was raised
    ok = gate.require(
        Sensitivity.CLIENT_CONFIDENTIAL,
        Locality.LOCAL,
        None,
        job_id=JOB,
        provider="ollama",
        payload_sha256=HASH_A,
    )
    assert ok.allowed


def test_record_approval_audits_the_grant_without_content(tmp_path: Path) -> None:
    gate, path = make_gate(tmp_path)
    gate.record_approval(approval())
    (row,) = events(path)
    assert row["actor"] == "owner"
    assert row["action"] == "policy.approval.granted"
    assert row["job_id"] == JOB
    assert row["outcome"] == "ok"
    assert row["object_hashes"]["payload"] == HASH_A  # type: ignore[index]
    with pytest.raises(PolicyError):
        gate.record_approval("approved")  # type: ignore[arg-type]


def test_gate_rejects_a_bad_actor_name(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        PolicyGate(AuditLog(tmp_path / "a.jsonl"), actor="Bad Actor")


def test_denied_decisions_in_the_audit_log_match_the_returned_decision(tmp_path: Path) -> None:
    """Every (sensitivity, locality, approval) combination: audit outcome mirrors the verdict."""
    gate, path = make_gate(tmp_path)
    combos = list(itertools.product(Sensitivity, Locality, APPROVAL_CASES))
    decisions = [
        gate.authorise(
            s, loc, APPROVAL_CASES[case], job_id=JOB, provider=PROVIDER, payload_sha256=HASH_A
        )
        for s, loc, case in combos
    ]
    rows = events(path)
    assert len(rows) == len(combos)
    for decision, row in zip(decisions, rows, strict=True):
        assert (row["outcome"] == "ok") == decision.allowed
        assert row["action"] == f"policy.route.{decision.reason.value}"
    assert verify_chain(path).ok


# ------------------------------------------------------------------ expiry

REMOTE_SENSITIVE = [Sensitivity.INTERNAL, Sensitivity.CLIENT_CONFIDENTIAL]


@pytest.mark.parametrize("sensitivity", REMOTE_SENSITIVE)
def test_approval_is_valid_from_approved_at_until_just_before_expires_at(
    sensitivity: Sensitivity,
) -> None:
    appr = approval()
    assert route(sensitivity, Locality.REMOTE, appr, now=NOW).allowed
    last = appr.expires_at - timedelta(microseconds=1)
    assert route(sensitivity, Locality.REMOTE, appr, now=last).allowed


@pytest.mark.parametrize("sensitivity", REMOTE_SENSITIVE)
def test_approval_is_void_at_and_after_expires_at(sensitivity: Sensitivity) -> None:
    appr = approval()
    for moment in (
        appr.expires_at,
        appr.expires_at + timedelta(microseconds=1),
        appr.expires_at + timedelta(days=365),
    ):
        decision = route(sensitivity, Locality.REMOTE, appr, now=moment)
        assert not decision.allowed
        assert decision.reason is Reason.DENY_APPROVAL_EXPIRED


def test_approval_is_void_before_it_was_granted() -> None:
    decision = route(
        Sensitivity.CLIENT_CONFIDENTIAL,
        Locality.REMOTE,
        approval(),
        now=NOW - timedelta(microseconds=1),
    )
    assert decision.reason is Reason.DENY_APPROVAL_NOT_YET_VALID


def test_expiry_is_judged_on_the_instant_not_the_timezone() -> None:
    zone = timezone(timedelta(hours=5, minutes=30))
    appr = approval()
    inside = (NOW + timedelta(minutes=14)).astimezone(zone)
    outside = (NOW + timedelta(minutes=16)).astimezone(zone)
    assert route(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, appr, now=inside).allowed
    assert not route(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, appr, now=outside).allowed


@pytest.mark.parametrize(
    "bad_now", [None, "2026-12-13", 0, NOW.replace(tzinfo=None), NOW.timestamp(), object()]
)
def test_a_missing_or_naive_clock_denies_instead_of_skipping_the_expiry_check(
    bad_now: object,
) -> None:
    decision = route(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, approval(), now=bad_now)
    assert not decision.allowed
    assert decision.reason is Reason.DENY_INVALID_REQUEST


def test_a_datetime_subclass_clock_is_denied() -> None:
    class Odd(datetime):
        def __lt__(self, other: object) -> bool:
            return False

        def __ge__(self, other: object) -> bool:
            return False

    odd = Odd(2026, 12, 13, 12, 1, tzinfo=UTC)
    decision = route(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, approval(), now=odd)
    assert not decision.allowed


def test_clock_is_not_needed_for_local_or_public_routes() -> None:
    assert route(Sensitivity.CLIENT_CONFIDENTIAL, Locality.LOCAL, now=None).allowed
    assert route(Sensitivity.PUBLIC, Locality.REMOTE, now=None).allowed


def test_approval_lifetime_must_be_positive_and_bounded() -> None:
    with pytest.raises(ValueError):
        approval(expires_at=NOW)
    with pytest.raises(ValueError):
        approval(expires_at=NOW - timedelta(seconds=1))
    approval(expires_at=NOW + MAX_APPROVAL_LIFETIME)
    with pytest.raises(ValueError):
        approval(expires_at=NOW + MAX_APPROVAL_LIFETIME + timedelta(microseconds=1))


def grant(lifetime: object = None) -> Approval:
    extra: dict[str, object] = {} if lifetime is None else {"lifetime": lifetime}
    return Approval.grant(
        job_id=JOB,
        provider=PROVIDER,
        payload_sha256=HASH_A,
        approver="owner",
        now=NOW,
        **extra,  # type: ignore[arg-type]
    )


def test_grant_defaults_to_the_short_lifetime() -> None:
    appr = grant()
    assert appr.expires_at - appr.approved_at == DEFAULT_APPROVAL_LIFETIME
    assert timedelta(minutes=30) >= DEFAULT_APPROVAL_LIFETIME
    assert grant(timedelta(hours=1)).expires_at == NOW + timedelta(hours=1)
    for bad in (timedelta(0), timedelta(days=2), timedelta(hours=-1), 900, "15m"):
        with pytest.raises(ValueError):
            grant(bad)


def test_gate_uses_its_clock_and_audits_the_expiry_denial(tmp_path: Path) -> None:
    now = [CHECK]
    path = tmp_path / "audit.jsonl"
    gate = PolicyGate(AuditLog(path), clock=lambda: now[0])
    args = {"job_id": JOB, "provider": PROVIDER, "payload_sha256": HASH_A}
    allowed = gate.authorise(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, approval(), **args)
    assert allowed.allowed
    now[0] = NOW + timedelta(minutes=15)
    with pytest.raises(PolicyDenied) as info:
        gate.require(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, approval(), **args)
    assert info.value.decision.reason is Reason.DENY_APPROVAL_EXPIRED
    rows = events(path)
    assert [r["action"] for r in rows] == [
        "policy.route.allow_approved_remote",
        "policy.route.deny_approval_expired",
    ]
    assert rows[1]["outcome"] == "denied"
    assert verify_chain(path).ok


def test_default_gate_clock_is_real_utc_time(tmp_path: Path) -> None:
    gate = PolicyGate(AuditLog(tmp_path / "a.jsonl"))
    now = datetime.now(UTC)
    fresh = Approval.grant(
        job_id=JOB, provider=PROVIDER, payload_sha256=HASH_A, approver="owner", now=now
    )
    stale = Approval.grant(
        job_id=JOB,
        provider=PROVIDER,
        payload_sha256=HASH_A,
        approver="owner",
        now=now - timedelta(hours=2),
    )
    args = {"job_id": JOB, "provider": PROVIDER, "payload_sha256": HASH_A}
    assert gate.authorise(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, fresh, **args).allowed
    denied = gate.authorise(Sensitivity.CLIENT_CONFIDENTIAL, Locality.REMOTE, stale, **args)
    assert denied.reason is Reason.DENY_APPROVAL_EXPIRED
