import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from covhub.api.app import create_app
from covhub.db.engine import session_scope
from covhub.db.models import HubSetting
from covhub.runtime import load_runtime
from covhub import git_sources
from covhub.insights import engines


@pytest.fixture
def platform(tmp_path, db_url_for_app, monkeypatch):
    monkeypatch.delenv("COVHUB_TOKEN", raising=False)
    path = tmp_path / "hub.json"
    path.write_text(json.dumps({"database": {"url": db_url_for_app}, "serve": {"token": "test"},
                                "dataDir": str(tmp_path / "data"),
                                "collect": {"advertiseAddress": "legacy"}}))
    with TestClient(create_app(str(path))) as api:
        assert api.get("/api/settings").status_code == 401
        api.headers["X-Covhub-Token"] = "test"
        assert api.post("/api/services", json={"name": "pay", "channel": "push"}).is_success
        yield api, str(path)


def test_repo_and_secret(platform, monkeypatch):
    api, path = platform
    target = "/api/settings/sources/pay"
    body = dict(url="https://git.example.org/a.git", subdir="pay", revision=0,
                username="reader", secret="repo-password")
    assert api.put(target, json=body).is_success
    data = api.get("/api/settings")
    assert "repo-password" not in data.text
    assert data.json()["services"][0]["hasSecret"]
    cfg = load_runtime(path)
    assert git_sources.binding(cfg, "pay")[:2] == (body["url"], "pay")
    assert git_sources.repository_auth(cfg, "pay") == "reader:repo-password"
    with session_scope() as db:
        assert "repo-password" not in str(db.scalar(select(HubSetting)).value)
    monkeypatch.setattr(git_sources, "git", lambda *args, **kwargs: b"abc HEAD")
    assert api.post(target + "/test").is_success
    assert api.put(target, json=body).status_code == 409
    body.pop("secret")
    body.update(revision=1, url="https://other.example.org/b.git")
    assert api.put(target, json=body).status_code == 409
    assert api.put(target, json=dict(body, clear=True)).is_success
    assert not git_sources.repository_auth(load_runtime(path), "pay")
    for url in ("/private", "file:///tmp/a", "https://user:pass@git.example.org/a"):
        assert api.put(target, json=dict(body, url=url, revision=2)).status_code == 409
    assert api.delete("/api/services/pay").is_success
    with session_scope() as db:
        assert db.scalar(select(HubSetting)) is None


def test_platform_runtime(platform):
    api, path = platform
    general = dict(revision=0, enabled=True, address="app.internal", interval=60)
    assert api.get("/api/settings").json()["general"]["address"] == "legacy"
    assert api.put("/api/settings/general", json=general).is_success
    assert api.put("/api/settings/general", json=general).status_code == 409
    model = dict(id="local", label="模型", kind="openai", model="model",
                 baseUrl="https://ai.example.org/v1", secret="model-key", services=["pay"])
    runner = dict(id="mac", secret="dedicated-runner", services=["pay"])
    cli = dict(id="dev", label="Codex", kind="codex", runnerId="mac")
    body = dict(revision=0, engines=[model, cli], runners=[runner])
    assert api.put("/api/settings/analysis", json=body).is_success
    read = api.get("/api/settings")
    assert "model-key" not in read.text and "dedicated-runner" not in read.text
    cfg = load_runtime(path)
    assert cfg["collect"]["advertiseAddress"] == "app.internal"
    assert cfg["watch"]["intervalSeconds"] == 60
    assert cfg["insights"]["enabled"]
    assert engines._key(cfg["insights"]["engines"][0]) == "model-key"
    assert cfg["insights"]["runners"][0]["_token"] == "dedicated-runner"
    model.pop("secret")
    runner.pop("secret")
    body.update(revision=1)
    assert api.put("/api/settings/analysis", json=body).is_success
    model.update(baseUrl="https://other.example.org")
    body.update(revision=2)
    assert api.put("/api/settings/analysis", json=body).status_code == 409
    assert api.put("/api/settings/analysis", json=dict(body, engines=[], runners=[])).is_success
    assert not load_runtime(path)["insights"]["engines"]


def test_settings_restart_and_login(tmp_path, db_url_for_app, monkeypatch):
    monkeypatch.delenv("COVHUB_TOKEN", raising=False)
    path = tmp_path / "setup.json"
    raw = {"database": {"url": db_url_for_app}, "dataDir": str(tmp_path / "data")}
    path.write_text(json.dumps(raw))
    with TestClient(create_app(str(path))) as api:
        assert api.get("/api/settings").status_code == 403
    raw["serve"] = {"token": "admin"}
    text = json.dumps(raw)
    path.write_text(text)
    headers = {"X-Covhub-Token": "admin"}
    with TestClient(create_app(str(path)), headers=headers) as api:
        assert api.post("/api/projects", json={"name": "shop"}).is_success
        assert api.post("/api/services", json={"name": "cart", "project": "shop", "channel": "push"}).is_success
        body = dict(revision=0, url="https://git.example.org/cart.git", username="read", secret="a-test-value")
        assert api.put("/api/settings/sources/cart", json=body).is_success
    with TestClient(create_app(str(path)), headers=headers) as api:
        row = api.get("/api/settings").json()["services"][0]
        assert row["project"] == "shop" and row["revision"] == 1
        assert git_sources.repository_auth(load_runtime(path), "cart") == "read:a-test-value"
        assert api.put("/api/settings/sources/cart", json={"url": "", "revision": 1}).is_success
        assert not git_sources.configured(load_runtime(path), "cart")
    assert path.read_text() == text
