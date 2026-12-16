import io
from pathlib import Path

import pytest
from pydantic import SecretStr

from destinies import __version__
from destinies.cli import main, parse_args, run_healthcheck
from destinies.llm.fake import DRY_RUN_STORY
from destinies.logging_setup import LogFormat, LogLevel
from tests.support import settings_with


def test_version_prints_package_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        parse_args(["--version"])

    assert exit_info.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_help_lists_modes(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        parse_args(["--help"])

    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert "--dry-run" in out
    assert "--healthcheck" in out


def test_modes_are_selected() -> None:
    assert parse_args([]).dry_run is False
    assert parse_args(["--dry-run"]).dry_run is True
    assert parse_args(["--healthcheck"]).healthcheck is True


def test_dry_run_and_healthcheck_are_mutually_exclusive(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        parse_args(["--dry-run", "--healthcheck"])

    assert exit_info.value.code == 2


def test_main_wires_logging_with_configured_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []

    class FakeSettings:
        log_level = LogLevel.INFO
        log_format = LogFormat.CONSOLE

        def secret_values(self) -> tuple[str, ...]:
            return ("super-secret-token",)

    def record(*args: object) -> None:
        calls.append(args)

    monkeypatch.setattr("destinies.cli.Settings", FakeSettings)
    monkeypatch.setattr("destinies.cli.setup_logging", record)

    assert main(["--dry-run"]) == 0
    assert len(calls) == 1
    assert calls[0][0] is LogLevel.INFO
    assert calls[0][1] is LogFormat.CONSOLE
    assert calls[0][2] == ("super-secret-token",)


def test_dry_run_streams_the_scripted_story(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--dry-run"]) == 0
    assert DRY_RUN_STORY.strip() in capsys.readouterr().out


def test_main_reports_configuration_errors_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from destinies.config import ConfigurationError

    async def failing() -> None:
        raise ConfigurationError("TELEGRAM_BOT_TOKEN is required to run the bot")

    monkeypatch.setattr("destinies.cli.run_bot", failing)

    assert main([]) == 2
    captured = capsys.readouterr()
    assert "TELEGRAM_BOT_TOKEN is required" in captured.err
    assert "Traceback" not in captured.err


def test_healthcheck_ok_reports_config_providers_and_database(tmp_path: Path) -> None:
    settings = settings_with(
        gemini_api_key=SecretStr("test-key"),
        database_path=tmp_path / "health.db",
    )
    out = io.StringIO()

    assert run_healthcheck(settings, out) == 0

    rendered = out.getvalue()
    assert "config: OK" in rendered
    assert "provider gemini: key present" in rendered
    assert "provider groq: no key" in rendered
    assert "provider ollama: local, no key needed" in rendered
    assert "database: OK" in rendered
    assert "healthcheck: OK" in rendered
    assert (tmp_path / "health.db").exists()


def test_healthcheck_fails_with_no_provider_configured(tmp_path: Path) -> None:
    settings = settings_with(
        llm_providers=["gemini"],
        gemini_api_key=None,
        ollama_models=[],
        database_path=tmp_path / "health.db",
    )
    out = io.StringIO()

    assert run_healthcheck(settings, out) == 1
    assert "config: FAIL" in out.getvalue()


def test_healthcheck_never_prints_secrets(tmp_path: Path) -> None:
    settings = settings_with(
        gemini_api_key=SecretStr("super-secret-value"),
        database_path=tmp_path / "health.db",
    )
    out = io.StringIO()

    run_healthcheck(settings, out)

    assert "super-secret-value" not in out.getvalue()


def test_main_healthcheck_wires_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings = settings_with(
        gemini_api_key=SecretStr("test-key"),
        database_path=tmp_path / "health.db",
    )

    def fake_settings() -> object:
        return settings

    def no_logging(*args: object) -> None:
        return None

    monkeypatch.setattr("destinies.cli.Settings", fake_settings)
    monkeypatch.setattr("destinies.cli.setup_logging", no_logging)

    assert main(["--healthcheck"]) == 0


async def test_list_models_prints_each_provider_and_reports_failures() -> None:
    from destinies.cli import list_configured_models
    from destinies.config import ProviderSpec
    from destinies.llm.errors import ProviderHTTPError

    class FakeCatalog:
        closed = False

        async def list_models(self, spec: ProviderSpec) -> tuple[str, ...]:
            if spec.name == "groq":
                raise ProviderHTTPError("groq", 401, "bad key")
            return ("gemini-3.6-flash",)

        async def aclose(self) -> None:
            self.closed = True

    catalog = FakeCatalog()
    out = io.StringIO()
    settings = settings_with(gemini_api_key=SecretStr("k"), groq_api_key=SecretStr("k"))

    assert await list_configured_models(settings, out, client=catalog) == 1

    rendered = out.getvalue()
    assert "gemini: gemini-3.6-flash" in rendered
    assert "groq: FAIL" in rendered
    assert "k\n" not in rendered
    assert catalog.closed is False


def test_list_models_is_a_cli_mode() -> None:
    assert parse_args(["--list-models"]).list_models is True
