"""Tests de la lecture des variables d'environnement."""
import pytest

from data_pipeline import config as c


def set_env(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("TEST_VALUE", raising=False)
    else:
        monkeypatch.setenv("TEST_VALUE", value)


@pytest.mark.parametrize("value, expected", [(None, "def"), ("", "def"), ("  abc ", "abc")])
def test_env_str(monkeypatch, value, expected):
    set_env(monkeypatch, value)
    assert c.env_str("TEST_VALUE", "def") == expected


@pytest.mark.parametrize("value, expected", [(None, 1.5), ("", 1.5), ("2.25", 2.25), ("abc", 1.5)])
def test_env_float(monkeypatch, value, expected):
    set_env(monkeypatch, value)
    assert c.env_float("TEST_VALUE", 1.5) == expected


@pytest.mark.parametrize("value, expected", [(None, 7), (" ", 7), ("3", 3), ("3.5", 7), ("x", 7)])
def test_env_int(monkeypatch, value, expected):
    set_env(monkeypatch, value)
    assert c.env_int("TEST_VALUE", 7) == expected


@pytest.mark.parametrize(
    "value, expected",
    [(None, ["localhost"]), ("", ["localhost"]), ("a, b ,,c", ["a", "b", "c"]), (" , ", ["localhost"])],
)
def test_env_list(monkeypatch, value, expected):
    set_env(monkeypatch, value)
    assert c.env_list("TEST_VALUE", ["localhost"]) == expected
