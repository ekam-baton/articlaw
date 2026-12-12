from pathlib import Path

import secret_scan

# Fake secrets are assembled at runtime so this file itself contains no secret-shaped text.
FAKE_AWS = "AKIA" + "A" * 16
FAKE_TELEGRAM = "12345678" + ":" + "a" * 35
FAKE_KEY_BLOCK = "-----BEGIN " + "RSA PRIVATE KEY-----"
FAKE_ASSIGN = "api_key = " + '"' + "x" * 20 + '"'


def test_detects_each_rule_without_returning_matched_text() -> None:
    for text, rule in [
        (FAKE_AWS, "aws-access-key-id"),
        (FAKE_TELEGRAM, "telegram-bot-token"),
        (FAKE_KEY_BLOCK, "private-key-block"),
        (FAKE_ASSIGN, "generic-credential-assignment"),
    ]:
        assert secret_scan.scan_text("ok\n" + text) == [(2, rule)]


def test_clean_text_and_placeholders_pass() -> None:
    assert secret_scan.scan_text("ARTICLAW_TELEGRAM_BOT_TOKEN=\npassword = os.environ['X']") == []


def test_scan_paths_reports_location_and_skips_binary(tmp_path: Path) -> None:
    (tmp_path / "bad.txt").write_text("x\n" + FAKE_AWS + "\n")
    (tmp_path / "bin.pdf").write_bytes(b"\0" + FAKE_AWS.encode())
    out = secret_scan.scan_paths([tmp_path / "bad.txt", tmp_path / "bin.pdf"], tmp_path)
    assert out == ["bad.txt:2: aws-access-key-id"]


def test_repository_is_clean() -> None:
    root = Path(__file__).resolve().parents[2]
    assert secret_scan.scan_paths(secret_scan.tracked_files(root), root) == []
