"""Offline checks for the image and manual TLS diagnostics."""

import subprocess
from datetime import date, timedelta

import pytest

from scripts import check_runtime_versions as versions
from scripts import check_twilio_tls as twilio


def test_support_warning_is_early_and_requires_a_known_lifetime():
    runtimes = versions.check_versions()
    first = min(versions.SUPPORT_END[name] for name in runtimes)
    versions.check_support(runtimes, first - timedelta(days=184))
    with pytest.raises(ValueError, match="Plan runtime upgrades"):
        versions.check_support(runtimes, first - timedelta(days=183))
    with pytest.raises(ValueError, match="support date"):
        versions.check_support({"new runtime"}, date.today())


def test_twilio_manual_hosts_follow_the_2027_rotation():
    assert set(twilio.hosts("endpoints")) == {twilio.API, twilio.STUDIO}
    assert twilio.hosts("before-february")["acm.tls-test.twilio.com"] == "Amazon"
    assert twilio.hosts("before-february")[twilio.TEST] == "DigiCert"
    after = twilio.hosts("after-february")
    assert "acm.tls-test.twilio.com" not in after
    assert after[twilio.TEST] == "Amazon"
    assert after[twilio.API] == "DigiCert"


def test_twilio_trust_matches_httpx_override_order(monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", "bundle.pem")
    monkeypatch.setenv("SSL_CERT_DIR", "certs")
    assert twilio.trust_options() == ["-no-CAstore", "-no-CApath", "-CAfile", "bundle.pem"]
    monkeypatch.delenv("SSL_CERT_FILE")
    assert twilio.trust_options() == ["-no-CAstore", "-no-CAfile", "-CApath", "certs"]


@pytest.mark.parametrize(
    ("group", "issuer", "code", "ok"),
    [
        ("X25519MLKEM768", "Amazon", 0, True),
        ("X25519", "Amazon", 0, True),
        ("X25519", "DigiCert", 0, False),
        ("", "Amazon", 0, False),
        ("X25519", "Amazon", 1, False),
    ],
)
def test_twilio_requires_verified_chain_and_known_group(
    monkeypatch, capsys, group, issuer, code, ok
):
    def client(args, **kwargs):
        assert args[:2] == ["openssl", "s_client"]
        assert args[args.index("-verify_hostname") + 1] == twilio.STUDIO
        assert "-verify_return_error" in args
        assert "-groups" not in args
        assert kwargs["stdin"] == subprocess.DEVNULL
        transcript = (
            f"depth=1 CN={issuer} test issuer\nProtocol: TLSv1.3\n"
            f"Negotiated TLS1.3 group: {group}\nVerify return code: 0 (ok)\n"
            "synthetic-session-data"
        )
        return subprocess.CompletedProcess(args, code, stdout=transcript)

    monkeypatch.setattr(twilio, "getproxies", dict)
    monkeypatch.setattr(twilio.subprocess, "run", client)
    assert twilio.probe(twilio.STUDIO, "Amazon") is ok
    assert "synthetic-session-data" not in capsys.readouterr().out
