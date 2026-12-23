from datetime import date

import pytest

from core import settings


@pytest.mark.parametrize(
    ("target_date", "theme_name"),
    [
        (date(2026, 12, 24), "Christmas"),
        (date(2026, 12, 26), "Christmas"),
        (date(2027, 1, 1), "New Year"),
        (date(2027, 1, 26), "Republic Day"),
        (date(2027, 8, 15), "Independence Day"),
    ],
)
def test_active_theme_matches_configured_event_dates(
    monkeypatch, target_date, theme_name
):
    monkeypatch.setattr(
        settings,
        "_user_config",
        {"themes": list(settings.DEFAULT_THEMES)},
    )

    assert settings.get_active_theme(target_date)["name"] == theme_name


def test_new_year_theme_matches_both_sides_of_year_boundary(monkeypatch):
    monkeypatch.setattr(
        settings,
        "_user_config",
        {"themes": list(settings.DEFAULT_THEMES)},
    )

    assert settings.get_active_theme(date(2026, 12, 31))["name"] == "New Year"
    assert settings.get_active_theme(date(2027, 1, 1))["name"] == "New Year"


def test_active_theme_is_none_outside_configured_dates(monkeypatch):
    monkeypatch.setattr(
        settings,
        "_user_config",
        {"themes": list(settings.DEFAULT_THEMES)},
    )

    assert settings.get_active_theme(date(2026, 6, 1)) is None


def test_favicon_theme_matches_october_23_and_accepts_short_hex_color(monkeypatch):
    monkeypatch.setattr(
        settings,
        "_user_config",
        {"themes": list(settings.DEFAULT_THEMES)},
    )

    theme = settings.get_active_theme(date(2027, 10, 23))

    assert theme["name"] == "favicon"
    assert theme["background_color"] == "#04A"
    assert theme["svg"] == "favicon.svg"
    assert theme["song"] == "Dancing Queen - ABBA"
    assert settings._validate_themes([theme], strict=True) == [theme]


@pytest.mark.parametrize(
    "theme",
    [
        {**settings.DEFAULT_THEMES[0], "date_range": "32/12-33/12"},
        {**settings.DEFAULT_THEMES[0], "background_color": "red"},
        {**settings.DEFAULT_THEMES[0], "svg": "../favicon.svg"},
        {**settings.DEFAULT_THEMES[0], "svg": []},
    ],
)
def test_theme_updates_reject_invalid_values(theme):
    with pytest.raises(ValueError):
        settings._validate_themes([theme], strict=True)
