"""One-off Twilio handshakes. No HTTP requests, credentials or application data."""

import argparse
import os
import re
import subprocess
import sys
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

import certifi

API = "api.twilio.com"
STUDIO = "studio.twilio.com"
TEST = "tls-test.twilio.com"


def hosts(phase: str) -> dict[str, str | None]:
    expected = {API: None, STUDIO: None}
    if phase == "before-february":
        expected.update({"acm.tls-test.twilio.com": "Amazon", TEST: "DigiCert"})
    elif phase == "after-february":
        expected.update({TEST: "Amazon", API: "DigiCert"})
    return expected


def trust_options() -> list[str]:
    # Match httpx.create_ssl_context(trust_env=True). Do not supplement an
    # explicit bundle with roots from OpenSSL's other default locations.
    if not os.getenv("SSL_CERT_FILE") and os.getenv("SSL_CERT_DIR"):
        return ["-no-CAstore", "-no-CAfile", "-CApath", os.environ["SSL_CERT_DIR"]]
    return ["-no-CAstore", "-no-CApath", "-CAfile", os.getenv("SSL_CERT_FILE") or certifi.where()]


def probe(host: str, expected: str | None) -> bool:
    args = [
        "openssl",
        "s_client",
        "-connect",
        f"{host}:443",
        "-servername",
        host,
        "-verify_hostname",
        host,
        "-verify_return_error",
        "-verify",
        "10",
        *trust_options(),
    ]
    proxies = getproxies()
    proxy = proxies.get("https") or proxies.get("all")
    if proxy and not proxy_bypass(host):
        url = urlsplit(proxy)
        if url.scheme != "http" or not url.hostname or url.username or url.password:
            raise ValueError("Only an unauthenticated HTTP CONNECT proxy is supported")
        args.extend(["-proxy", f"{url.hostname}:{url.port or 80}"])
    try:
        result = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=15,
            text=True,
        )
    except subprocess.TimeoutExpired:
        print(f"{host}: TLS handshake timed out")
        return False
    output = result.stdout
    # s_client output can include session secrets. Never print the raw transcript.
    if result.returncode or "Verify return code: 0 (ok)" not in output:
        print(f"{host}: connection or certificate verification failed")
        return False
    protocol = re.search(r"^Protocol\s*:\s*(\S+)", output, re.M)
    group = re.search(
        r"^(?:Negotiated TLS1.3 group|Server Temp Key|Peer Temp Key):[ \t]*([^,\s]+)", output, re.M
    )
    issuers = re.findall(r"^depth=[1-9]\d* (.+)$", output, re.M)
    print(
        f"{host}: verified, {protocol[1] if protocol else 'protocol unknown'}, "
        f"group {group[1] if group else 'unknown'}, chain {' -> '.join(issuers)}"
    )
    if expected and not any(expected in issuer for issuer in issuers):
        print(f"{host}: expected a {expected} chain for this rotation phase")
        return False
    # A verified classical group is a valid fallback during the staged rollout.
    return bool(protocol and group)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--phase", choices=["endpoints", "before-february", "after-february"], default="endpoints"
    )
    checks = hosts(parser.parse_args().phase)
    results = [probe(host, expected) for host, expected in checks.items()]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
