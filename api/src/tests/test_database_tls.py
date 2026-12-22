"""Exercise actual driver arguments without opening a database connection."""

import runpy
from pathlib import Path

import certifi
import pytest
from sqlalchemy import event

from api.src.database import database


@pytest.mark.parametrize(
    ("tls", "query", "expected_mode", "expected_binding", "expected_root"),
    [
        (True, "", "verify-full", None, certifi.where()),
        (
            True,
            "sslmode=require&channel_binding=require",
            "verify-full",
            "require",
            certifi.where(),
        ),
        (True, "sslmode=disable", "verify-full", None, certifi.where()),
        (
            True,
            "sslmode=verify-full&sslrootcert=/local/ca.pem",
            "verify-full",
            None,
            "/local/ca.pem",
        ),
        (False, "", "disable", None, None),
        (False, "sslmode=require&channel_binding=require", "disable", None, None),
    ],
)
def test_database_driver_options(
    monkeypatch: pytest.MonkeyPatch,
    tls: bool,
    query: str,
    expected_mode: str,
    expected_binding: str | None,
    expected_root: str | None,
) -> None:
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    monkeypatch.setenv("DATABASE_REQUIRE_SSL", str(tls))
    monkeypatch.setenv("DATABASE_URL_UNPOOLED", f"postgresql://localhost/test?{query}")
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://localhost/test?sslmode=require&channel_binding=require"
    )
    # Leave module-level engines and ORM metadata used by other tests intact.
    namespace = runpy.run_path(database.__file__)
    sync = namespace["sync_engine"]
    pooled = namespace["engine"]
    assert sync.hide_parameters and pooled.sync_engine.hide_parameters
    assert not pooled.url.query
    assert namespace["async_connect_args"]["ssl"] is tls
    if expected_root == certifi.where():
        assert Path(expected_root).is_file()

    class ConnectionIntercepted(Exception):
        pass

    @event.listens_for(sync, "do_connect")
    def inspect_options(_dialect, _record, _args, params) -> None:
        assert params["sslmode"] == expected_mode
        assert params.get("channel_binding") == expected_binding
        assert params.get("sslrootcert") == expected_root
        assert params["connect_timeout"] == 10
        raise ConnectionIntercepted

    with pytest.raises(ConnectionIntercepted):
        sync.connect()
