"""``/health`` has to say which build is answering.

A container is built from a source copy and carries no ``.git``, so it cannot
work its commit out at runtime. That became a real problem the first time a
rebuild reused a cached layer: the image held the old code while the source on
disk held the new, and from the browser the two looked identical.
"""

from __future__ import annotations

import importlib

import pytest

from iics_parser import buildinfo

pytest.importorskip("flask")

PREFIX = "/parserIICS"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("WORK_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("URL_PREFIX", PREFIX)
    from iics_parser.web import app as web
    importlib.reload(web)
    web.app.config.update(TESTING=True)
    return web.app.test_client()


# ---------------------------------------------------------------- the module

def test_commit_comes_from_the_build_argument(monkeypatch):
    monkeypatch.setenv("BUILD_SHA", "abc1234")
    assert buildinfo.commit() == "abc1234"


def test_commit_is_unknown_when_the_build_did_not_say(monkeypatch):
    monkeypatch.delenv("BUILD_SHA", raising=False)
    assert buildinfo.commit() == buildinfo.UNKNOWN


def test_commit_is_unknown_when_the_argument_is_blank(monkeypatch):
    """An unset build-arg default arrives as an empty string, not as absent."""
    monkeypatch.setenv("BUILD_SHA", "   ")
    assert buildinfo.commit() == buildinfo.UNKNOWN


def test_fingerprint_is_a_short_stable_hash():
    first = buildinfo.code_fingerprint()
    assert first != buildinfo.UNKNOWN
    assert len(first) == 12
    assert first == buildinfo.code_fingerprint()


def test_asset_types_name_what_this_build_can_parse():
    """The feature list a reader checks when no commit was stamped in."""
    types = buildinfo.asset_types()
    assert {"BSERVICE", "MI_FILE_LISTENER", "TASKFLOW", "DTEMPLATE"} <= set(types)
    assert types == sorted(types)


# -------------------------------------------------------------- the endpoint

def test_health_still_reports_status_and_ai(client):
    """The fields that were already there keep working."""
    body = client.get(f"{PREFIX}/health").get_json()
    assert body["status"] == "ok"
    assert "ai" in body


def test_health_identifies_the_running_build(client):
    body = client.get(f"{PREFIX}/health").get_json()
    assert body["code_fingerprint"] == buildinfo.code_fingerprint()
    assert body["version"] == buildinfo.version()
    assert "BSERVICE" in body["asset_types"]


def test_health_reports_the_stamped_commit(monkeypatch, tmp_path):
    """What a stamped image returns, which is the point of the build arg."""
    monkeypatch.setenv("BUILD_SHA", "e6a5f37")
    monkeypatch.setenv("WORK_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("URL_PREFIX", PREFIX)
    from iics_parser.web import app as web
    importlib.reload(web)
    web.app.config.update(TESTING=True)
    body = web.app.test_client().get(f"{PREFIX}/health").get_json()
    assert body["commit"] == "e6a5f37"
