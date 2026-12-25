"""Offline TLS inventory and handshake tests in a finished Python image."""

import asyncio
import ctypes
import re
import socket
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path

import certifi
import httpx


def inventory() -> None:
    print(
        f"Python {sys.version.split()[0]}, {ssl.OPENSSL_VERSION}, HTTPX {httpx.__version__}, certifi {certifi.__version__}"
    )
    roots = {"DigiCert Global Root G2", *(f"Amazon Root CA {i}" for i in range(1, 5))}
    for label, context in (
        ("OS", ssl.create_default_context()),
        ("certifi", ssl.create_default_context(cafile=certifi.where())),
        ("HTTPX", httpx.create_ssl_context()),
    ):
        if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
            raise RuntimeError(f"{label} does not require a verified hostname")
        names = {
            name
            for cert in context.get_ca_certs()
            for entry in cert["subject"]
            for key, name in entry
            if key == "commonName"
        }
        if missing := roots - names:
            raise RuntimeError(f"{label} missing roots: {sorted(missing)}")
        print(f"{label}: hostname and certificate verification enabled, {sorted(roots)} present")

    # The Linux psycopg2-binary wheel ships its own crypto library, independent of CPython.
    for library in Path(sys.prefix).glob(
        "lib/python*/site-packages/psycopg2_binary.libs/libcrypto*.so*"
    ):
        version = ctypes.CDLL(str(library)).OpenSSL_version
        version.argtypes = [ctypes.c_int]
        version.restype = ctypes.c_char_p
        print("psycopg2-binary:", version(0).decode())


async def handshake(directory: Path, context: ssl.SSLContext, *, classical: bool) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    address = f"127.0.0.1:{port}"
    # Limit the fixture server only. Let the client choose from its normal defaults.
    expected = "ecdh_x25519" if classical else "X25519MLKEM768"
    trace = directory / f"{expected}.trace"
    command = [
        "openssl",
        "s_server",
        "-www",
        "-tls1_3",
        "-accept",
        address,
        "-naccept",
        "1",
        "-cert",
        "cert.pem",
        "-key",
        "key.pem",
        "-trace",
        "-msgfile",
        str(trace),
    ]
    if classical:
        command += ["-groups", "X25519"]
    with subprocess.Popen(command, cwd=directory, stdout=subprocess.DEVNULL) as server:
        try:
            async with httpx.AsyncClient(verify=context, trust_env=False, timeout=5) as client:
                for attempt in range(50):
                    try:
                        response = await client.get(f"https://{address}/")
                        response.raise_for_status()
                        break
                    except httpx.ConnectError as exc:
                        if (
                            server.poll() is not None
                            or attempt == 49
                            or isinstance(exc.__cause__, ssl.SSLError)
                        ):
                            raise
                        await asyncio.sleep(0.1)
            if server.wait(timeout=5):
                raise RuntimeError("TLS fixture failed")
        finally:
            if server.poll() is None:
                server.kill()

    # Only the server's selected key share counts. ClientHello and the shared
    # groups list can include a hybrid group even on a classical connection.
    hello = trace.read_text().partition("ServerHello,")[2]
    match = re.search(r"NamedGroup: (\S+)", hello)
    if not match or match[1] != expected:
        raise RuntimeError(
            f"Expected {expected} in ServerHello, got {match[1] if match else 'none'}"
        )
    print(f"Verified HTTPX TLS 1.3 handshake: {expected}")


async def main() -> None:
    inventory()
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-noenc",
                "-days",
                "1",
                "-keyout",
                "key.pem",
                "-out",
                "cert.pem",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-addext",
                "basicConstraints=critical,CA:FALSE",
            ],
            cwd=directory,
            check=True,
            capture_output=True,
        )
        context = httpx.create_ssl_context()
        context.load_verify_locations(cafile=str(directory / "cert.pem"))
        await handshake(directory, context, classical=False)
        await handshake(directory, context, classical=True)


if __name__ == "__main__":
    asyncio.run(main())
