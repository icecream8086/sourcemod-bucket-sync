"""Credential resolution: env -> .env -> missing, no value ever leaks."""

from __future__ import annotations

from pathlib import Path

import pytest

from bucket_publisher.domain.errors import CredentialError
from bucket_publisher.infrastructure.credentials import DotenvCredentialSource
from bucket_publisher.infrastructure.credentials.dotenv_source import (
    BUCKET_ACCESS_KEY,
    BUCKET_SECRET_KEY,
    BUCKET_SESSION_TOKEN,
    ENV_FILE_OVERRIDE,
)


class _Log:
    def __init__(self) -> None:
        self.warnings: list[tuple[str, tuple[object, ...]]] = []

    def warning(self, message: str, *args: object) -> None:
        self.warnings.append((message, args))


def _source(tmp_path: Path, *, environ: dict[str, str], env_text: str | None = None):
    log = _Log()
    env_file = tmp_path / ".env"
    if env_text is not None:
        env_file.write_text(env_text, encoding="utf-8")
    source = DotenvCredentialSource(env_path=env_file, environ=environ, log=log)
    return source, log, env_file


def test_environment_complete_wins_with_optional_token(tmp_path):
    source, _log, _path = _source(
        tmp_path,
        environ={
            BUCKET_ACCESS_KEY: "AK",
            BUCKET_SECRET_KEY: "SK",
            BUCKET_SESSION_TOKEN: "TOKEN",
        },
        env_text=f"{BUCKET_ACCESS_KEY}=from-file\n{BUCKET_SECRET_KEY}=from-file\n",
    )
    handle = source.resolve()
    assert handle.source == "environment"
    assert (handle.access_key, handle.secret_key, handle.session_token) == (
        "AK",
        "SK",
        "TOKEN",
    )
    assert source.available_keys() == (
        BUCKET_ACCESS_KEY,
        BUCKET_SECRET_KEY,
        BUCKET_SESSION_TOKEN,
    )


def test_partial_environment_falls_back_to_complete_dotenv(tmp_path):
    source, _log, _path = _source(
        tmp_path,
        environ={BUCKET_ACCESS_KEY: "ENV-AK"},
        env_text=(
            f"{BUCKET_ACCESS_KEY}=FILE-AK\n"
            f"{BUCKET_SECRET_KEY}=FILE-SK\n"
            f"{BUCKET_SESSION_TOKEN}=FILE-TOKEN\n"
        ),
    )
    handle = source.resolve()
    assert handle.source == ".env"
    assert (handle.access_key, handle.secret_key) == ("FILE-AK", "FILE-SK")
    assert handle.session_token == "FILE-TOKEN"


def test_missing_credentials_report_key_names_only(tmp_path):
    source, _log, _path = _source(
        tmp_path, environ={"SOMETHING": "else"}, env_text=""
    )
    with pytest.raises(CredentialError) as excinfo:
        source.resolve()
    error = excinfo.value
    assert error.code == "CRED_MISSING"
    assert error.source == "missing"
    assert set(error.missing_keys) == {BUCKET_ACCESS_KEY, BUCKET_SECRET_KEY}
    assert error.missing_keys == (BUCKET_ACCESS_KEY, BUCKET_SECRET_KEY)
    assert "else" not in str(error)
    assert source.available_keys() == ()


def test_partial_credentials_are_cr_ed_partial(tmp_path):
    source, _log, _path = _source(
        tmp_path, environ={BUCKET_ACCESS_KEY: "AK"}, env_text=""
    )
    with pytest.raises(CredentialError) as excinfo:
        source.resolve()
    error = excinfo.value
    assert error.code == "CRED_PARTIAL"
    assert error.missing_keys == (BUCKET_SECRET_KEY,)
    assert "AK" not in str(error)


def test_dotenv_quoting_export_and_spacing(tmp_path):
    source, _log, _path = _source(
        tmp_path,
        environ={},
        env_text=(
            "# comment\n"
            "\n"
            f"export {BUCKET_ACCESS_KEY} = \"quoted-ak\"\n"
            f"  {BUCKET_SECRET_KEY}='single-sk'  \n"
        ),
    )
    handle = source.resolve()
    assert handle.source == ".env"
    assert handle.access_key == "quoted-ak"
    assert handle.secret_key == "single-sk"
    assert handle.session_token is None


def test_invalid_dotenv_line_is_reported_but_valid_keys_survive(tmp_path):
    source, log, _path = _source(
        tmp_path,
        environ={},
        env_text=(
            f"{BUCKET_ACCESS_KEY}=AK\n"
            "this is not a dotenv line\n"
            f"{BUCKET_SECRET_KEY}=SK\n"
        ),
    )
    handle = source.resolve()
    assert handle.access_key == "AK"
    assert handle.secret_key == "SK"
    assert log.warnings
    message, args = log.warnings[0]
    assert "invalid line" in message
    assert args[0] == "2"
    assert "this is not" not in " ".join(str(arg) for arg in args)


def test_unreadable_dotenv_is_cr_ed_dotenv_unreadable(tmp_path):
    directory = tmp_path / ".env"
    directory.mkdir()
    source = DotenvCredentialSource(env_path=directory, environ={}, log=_Log())
    with pytest.raises(CredentialError) as excinfo:
        source.resolve()
    assert excinfo.value.code == "CRED_DOTENV_UNREADABLE"
    assert set(excinfo.value.missing_keys) == {BUCKET_ACCESS_KEY, BUCKET_SECRET_KEY}
    assert source.path == directory


def test_env_file_override_is_honoured(tmp_path):
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        f"{BUCKET_ACCESS_KEY}=OVERRIDE-AK\n{BUCKET_SECRET_KEY}=OVERRIDE-SK\n",
        encoding="utf-8",
    )
    source = DotenvCredentialSource(
        environ={ENV_FILE_OVERRIDE: str(env_file)}, log=_Log()
    )
    handle = source.resolve()
    assert handle.source == ".env"
    assert handle.access_key == "OVERRIDE-AK"
    assert source.path == env_file


def test_secret_never_appears_in_available_keys_or_errors(tmp_path):
    source, _log, _path = _source(
        tmp_path,
        environ={},
        env_text=f"{BUCKET_ACCESS_KEY}=SECRET-AK-VALUE\n",
    )
    with pytest.raises(CredentialError) as excinfo:
        source.resolve()
    rendered = f"{excinfo.value!s} {excinfo.value!r} {source.available_keys()}"
    assert "SECRET-AK-VALUE" not in rendered
    assert source.available_keys() == (BUCKET_ACCESS_KEY,)


def test_session_token_only_counts_as_available_key(tmp_path):
    source, _log, _path = _source(
        tmp_path,
        environ={BUCKET_SESSION_TOKEN: "only-token"},
        env_text="",
    )
    with pytest.raises(CredentialError) as excinfo:
        source.resolve()
    # DOMAIN-MODEL section 8: "missing" means none of the *required* keys.
    assert excinfo.value.code == "CRED_MISSING"
    assert source.available_keys() == (BUCKET_SESSION_TOKEN,)
