import pytest

from digest.config import ConfigError, load_config

# All env vars in config.REQUIRED, plus the optional dashboard address.
# Centralized here so adding a required var is a one-line change in both the
# source tuple and this fixture, not a scavenger hunt across success-path tests.
# The credentials come from the pass_get fixture.
_REQUIRED_ENV = {
    "AIRTABLE_BASE_ID": "appABC",
    "JAWN_OPS_DASHBOARD_URL": "http://dash.test:8081",
    "SMTP_USER": "sender@ccm.example",
    "SMTP_FROM_EMAIL": "digest@ccm.example",
}


def _set_required(env):
    for key, value in _REQUIRED_ENV.items():
        env.setenv(key, value)


def test_load_config_reads_env(env):
    _set_required(env)
    cfg = load_config()
    assert cfg.eventbrite_token == "tok123"
    assert cfg.airtable_pat == "pat123"
    assert cfg.airtable_base_id == "appABC"
    assert cfg.dashboard_api_key == "dash123"
    assert cfg.smtp_password == "smtp123"
    assert cfg.smtp_user == "sender@ccm.example"
    assert cfg.smtp_from_email == "digest@ccm.example"


def test_credentials_come_from_pass_and_not_from_the_environment(env):
    _set_required(env)
    for name in ("AIRTABLE_PAT", "EVENTBRITE_PRIVATE_TOKEN", "SMTP_PASSWORD", "DASHBOARD_API_KEY"):
        env.setenv(name, "stale-copy")
    cfg = load_config()
    assert cfg.airtable_pat == "pat123"
    assert cfg.eventbrite_token == "tok123"
    assert cfg.smtp_password == "smtp123"
    assert cfg.dashboard_api_key == "dash123"


@pytest.mark.parametrize("body", ["echo 'gpg: decryption failed' >&2; exit 2", "exit 0"])
@pytest.mark.parametrize("entry", [
    "claude/eventbrite/airtable-pat",
    "claude/eventbrite/eventbrite-token",
    "claude/services/gmail-app-password",
])
def test_unreadable_credential_names_the_pass_entry(env, pass_get, entry, body):
    _set_required(env)
    pass_get(f'if [ "$1" = {entry} ]; then {body}; fi\necho value')
    with pytest.raises(ConfigError, match=entry):
        load_config()


def test_unreadable_dashboard_key_disables_only_crm(env, pass_get, caplog):
    _set_required(env)
    pass_get('if [ "$1" = claude/tokens/dashboard-api ]; then exit 2; fi\necho value')
    with caplog.at_level("ERROR", logger="digest.config"):
        cfg = load_config()
    assert cfg.dashboard_api_key == ""
    assert cfg.smtp_password == "value"
    assert "claude/tokens/dashboard-api" in caplog.text


def test_load_config_builds_api_base_from_the_one_setting(env):
    _set_required(env)
    assert load_config().dashboard_api_base == "http://dash.test:8081/api"
    env.setenv("JAWN_OPS_DASHBOARD_URL", " http://dash.test:8081/ ")
    assert load_config().dashboard_api_base == "http://dash.test:8081/api"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_crm_is_off_without_a_dashboard_url(env, value):
    """There is no built-in address, so the install sends form-only briefings."""
    _set_required(env)
    env.delenv("JAWN_OPS_DASHBOARD_URL")
    if value is not None:
        env.setenv("JAWN_OPS_DASHBOARD_URL", value)
    cfg = load_config()
    assert cfg.dashboard_api_key == ""
    assert cfg.dashboard_api_base == ""


def test_dashboard_api_base_raises_naming_the_setting(env):
    from digest.config import dashboard_api_base

    env.delenv("JAWN_OPS_DASHBOARD_URL", raising=False)
    with pytest.raises(ConfigError, match="JAWN_OPS_DASHBOARD_URL is required"):
        dashboard_api_base()


@pytest.mark.parametrize(
    "value",
    [
        "dash.test:8081",
        "ftp://dash.test",
        "http://dash.test:8081/api",
        "http://u:p@dash.test",
        "http://dash.test?x=1",
        "http://[::1:8081",
        "http://",
    ],
)
def test_a_dashboard_url_that_is_not_an_origin_disables_crm(env, caplog, value):
    _set_required(env)
    env.setenv("JAWN_OPS_DASHBOARD_URL", value)
    with caplog.at_level("ERROR", logger="digest.config"):
        cfg = load_config()
    assert cfg.dashboard_api_key == ""
    assert "JAWN_OPS_DASHBOARD_URL must be" in caplog.text


def test_load_config_raises_on_missing_required(env):
    env.delenv("AIRTABLE_BASE_ID", raising=False)
    with pytest.raises(ConfigError, match="AIRTABLE_BASE_ID"):
        load_config()


@pytest.mark.parametrize("missing_key", ["SMTP_USER", "SMTP_FROM_EMAIL"])
def test_load_config_requires_smtp_identity(env, missing_key):
    """SMTP_USER and SMTP_FROM_EMAIL must fail fast at load, not at send time:
    a placeholder would break SMTP auth or the List-Unsubscribe mailto target.
    """
    _set_required(env)
    env.delenv(missing_key, raising=False)
    with pytest.raises(ConfigError, match=missing_key):
        load_config()


def test_load_config_defaults(env):
    _set_required(env)
    cfg = load_config()
    assert cfg.smtp_host == "smtp.gmail.com"
    assert cfg.smtp_port == 465
    assert cfg.airtable_table_name == "Events"
    assert cfg.gemini_bin == "gemini"
    assert cfg.logo_url == (
        "https://summit.collaborativejournalism.org/ccm-logo.png"
    )


def test_load_config_logo_url_override(env):
    _set_required(env)
    env.setenv("LOGO_URL", "https://example.org/custom-logo.png")
    cfg = load_config()
    assert cfg.logo_url == "https://example.org/custom-logo.png"


def test_load_config_raises_config_error_on_invalid_smtp_port(env):
    _set_required(env)
    env.setenv("SMTP_PORT", "abc")
    with pytest.raises(ConfigError, match="SMTP_PORT"):
        load_config()


def test_load_config_parses_bcc_list(env):
    _set_required(env)
    env.setenv("BCC_ALWAYS", "a@b.com, c@d.com ,  ")
    cfg = load_config()
    assert cfg.bcc_always == ("a@b.com", "c@d.com")


def test_load_config_bcc_default_includes_standing_recipients(env):
    """With BCC_ALWAYS unset, the standing org recipients are copied on every
    digest: Joe, Cassandra, and advinculaa."""
    _set_required(env)
    env.delenv("BCC_ALWAYS", raising=False)
    cfg = load_config()
    assert cfg.bcc_always == (
        "jamditis@gmail.com",
        "etiennec@montclair.edu",
        "advinculaa@montclair.edu",
    )


def test_load_config_parses_cc_list(env):
    _set_required(env)
    env.setenv("CC_ALWAYS", "x@y.com, z@w.com ,  ")
    cfg = load_config()
    assert cfg.cc_always == ("x@y.com", "z@w.com")


def test_load_config_cc_default_copies_ccm_inbox(env):
    """With CC_ALWAYS unset, the CCM org inbox is the standing visible copy."""
    _set_required(env)
    env.delenv("CC_ALWAYS", raising=False)
    cfg = load_config()
    assert cfg.cc_always == ("info@centerforcooperativemedia.org",)
