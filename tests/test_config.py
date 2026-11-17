import os

from expander.config import load_project_env


def test_local_settings_load_without_overriding_explicit_environment(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text(
        'EXPANDER_GATEWAY_API_KEY="local-test-key"\nEXPANDER_GATEWAY_BASE_URL="https://local.example/v1"\n'
    )
    monkeypatch.delenv("EXPANDER_GATEWAY_API_KEY", raising=False)
    monkeypatch.setenv("EXPANDER_GATEWAY_BASE_URL", "https://explicit.example/v1")
    load_project_env(path)
    assert os.environ["EXPANDER_GATEWAY_API_KEY"] == "local-test-key"
    assert os.environ["EXPANDER_GATEWAY_BASE_URL"] == "https://explicit.example/v1"
    monkeypatch.delenv("EXPANDER_GATEWAY_API_KEY")


def test_env_values_are_not_interpolated(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text('EXPANDER_GATEWAY_API_KEY="literal-${SOME_VARIABLE}"\n')
    monkeypatch.delenv("EXPANDER_GATEWAY_API_KEY", raising=False)
    monkeypatch.setenv("SOME_VARIABLE", "changed")
    load_project_env(path)
    assert os.environ["EXPANDER_GATEWAY_API_KEY"] == "literal-${SOME_VARIABLE}"
    monkeypatch.delenv("EXPANDER_GATEWAY_API_KEY")
