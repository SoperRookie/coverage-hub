import io
import json
import time
import zipfile

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from covhub.api.app import create_app

ROOT = "/api/insights/svc"
JAVA = """@RestController
class PayController {
  PayService pay;
  @PostMapping("/pay")
  int pay(int amount) { return pay.check(amount); }
  @PostMapping("/retry")
  int retry(int amount) { return pay.check(amount); }
  @GetMapping("/health")
  int health() { return 1; }
}
class PayService {
  int check(int amount) {
    if (amount > LIMIT) return 0;
    return amount;
  }
}
"""


def upload(client, version, limit):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("src/main/java/PayController.java", JAVA.replace("LIMIT", str(limit)))
    r = client.post(
        "/api/upload-sources?service=svc&version=" + version + "&diff=skip", content=buf.getvalue()
    )
    assert r.is_success, r.text


def run(client, route, body):
    r = client.post(ROOT + route, json=body)
    assert r.is_success, r.text
    url = ROOT + "/jobs/" + r.json()["job"]["id"]
    for _ in range(100):
        data = client.get(url).json()
        if data["job"]["status"] == "done":
            return url, data
        assert data["job"]["status"] != "failed", data["job"]
        time.sleep(0.02)
    raise AssertionError("timeout")


def test_end_to_end(tmp_path, db_url_for_app, monkeypatch):
    monkeypatch.delenv("COVHUB_TOKEN", raising=False)
    monkeypatch.delenv("COVHUB_DATABASE_URL", raising=False)
    path = tmp_path / "hub.json"
    cfg = dict(
        dataDir=str(tmp_path / "data"),
        database=dict(url=db_url_for_app),
        serve=dict(token="secret"),
        insights=dict(
            enabled=True,
            runners=[dict(id="mac", tokenEnv="TI_TEST", services=["svc"])],
            engines=[dict(id="local", kind="codex", runnerId="mac")],
        ),
    )
    monkeypatch.setenv("TI_TEST", "local-key")
    path.write_text(json.dumps(cfg))
    with TestClient(create_app(str(path))) as c:
        assert c.get(ROOT + "/workspace").status_code == 401
        c.headers["X-Covhub-Token"] = "secret"
        assert c.post(
            "/api/services", json=dict(name="svc", address="127.0.0.1", port=65530, includes=["a.*"])
        ).is_success
        upload(c, "v1", 100)
        upload(c, "v2", 200)
        xml = (
            b'<report name="test"><package name=""><sourcefile name="PayController.java">'
            b'<line nr="13" mi="2" ci="0"/></sourcefile></package></report>'
        )
        response = c.post("/api/unit-coverage?service=svc&version=v2", content=xml)
        assert response.is_success, response.text
        assert len(c.get(ROOT + "/workspace").json()["versions"]) == 2
        url, data = run(c, "/scans", dict(head="v2", base="v1"))
        graph = data["result"]
        (change,) = graph["changes"]
        assert graph["changes"][0]["code"][0]["unit"] == "missed"
        assert {a["url"] for a in graph["apis"] if a["id"] in change["apiIds"]} == {"/pay", "/retry"}
        assert "200" in c.get(url + "/source?node=" + change["nodeId"]).text
        selection = dict(
            scanId=data["job"]["id"], engine="rules", apiIds=change["apiIds"], changeIds=[change["id"]]
        )
        _, cases = run(c, "/generate", selection)
        assert len(cases["points"]) == 4
        assert any("199" in p["title"] and "201" in p["title"] for p in cases["points"])
        p = cases["points"][0]
        review = ROOT + "/points/" + p["id"] + "/review"
        body = dict(p, status="accepted", title="=1+2")
        assert c.post(review, json=body).is_success
        assert c.post(review, json=body).status_code == 409
        report = load_workbook(io.BytesIO(c.get(url + "/export?format=xlsx").content)).active
        assert report.max_row == 2 and report["I2"].data_type == "s"
        claim = "/api/insights/runner/claim"
        request = dict(runnerId="mac", engines=["local"])
        assert c.post(claim, json=request).status_code == 401
        c.headers["X-Runner-Token"] = "local-key"
        assert c.post(claim, json=request).json()["job"] is None
        assert c.post(ROOT + "/generate", json=dict(selection, engine="local")).is_success
        job = c.post(claim, json=request).json()["job"]
        from covhub.insights.points import rules

        reply = dict(runnerId="mac", id=job["id"], lease=job["lease"], points=rules(job["evidence"]))
        assert c.post("/api/insights/runner/result", json=reply).is_success
        assert c.post("/api/insights/runner/result", json=reply).status_code == 409
        upload(c, "v2", 300)
        assert c.get(url).json()["result"]["stale"]
        assert c.post(ROOT + "/generate", json=selection).status_code == 409
        assert "200" in c.get(url + "/source?node=" + change["nodeId"]).text


def test_model_adapters(monkeypatch):
    from covhub.insights import engines, runner, points
    from covhub.errors import CovhubError
    import pytest
    import subprocess

    packet = dict(
        items=[
            dict(
                id="a",
                api="GET /test",
                path=["A.x"],
                condition="",
                uncertain=False,
                change=dict(file="A.java", lines=[2], code="return value;"),
            )
        ]
    )
    raw = dict(points=points.rules(packet))

    def fake(url, data, headers, timeout):
        assert data["stream"] is False
        assert json.loads(data["messages"][-1]["content"]) == packet
        msg = {"content": json.dumps(raw)}
        return {"message": msg, "choices": [{"message": msg}]}

    monkeypatch.setattr(engines, "post", fake)
    for kind in engines.DIRECT:
        e = dict(kind=kind, model="test", baseUrl="http://localhost:11434")
        assert engines.generate(e, packet) == raw["points"]
    monkeypatch.setattr(engines, "_binary", lambda kind: kind)
    monkeypatch.setenv("TI_KEY", "mock")
    monkeypatch.setenv("TI_RUNNER", "runner-secret")

    def fake_run(args, **kw):
        assert "TI_RUNNER" not in kw["env"]
        assert b"A.java" in kw["input"]
        obj = raw if args[0] == "codex" else {"result": json.dumps(raw)}
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(obj).encode())

    monkeypatch.setattr(subprocess, "run", fake_run)
    for kind in engines.CLI:
        e = dict(kind=kind, apiKeyEnv="TI_KEY", runnerId="mac")
        assert engines.generate(e, packet) == raw["points"]
    sent = []

    def hub(url, data, headers, timeout):
        assert headers["X-Runner-Token"] == "runner-secret"
        sent.append(data)
        if url.endswith("claim"):
            return dict(job=dict(engine="mac1", evidence=packet, id="one", lease="secret"))
        return dict(ok=True)

    monkeypatch.setattr(engines, "post", hub)
    runner.poll(dict(hub="https://hub", tokenEnv="TI_RUNNER", runnerId="mac"), {"mac1": e})
    assert sent[-1]["points"] == raw["points"]
    raw["points"][0]["lines"] = [99]
    with pytest.raises(CovhubError):
        engines.validate_points(raw["points"], packet)


def test_deleted_and_worktree(tmp_path):
    import subprocess
    from covhub.insights import graph, local

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    path = tmp_path / "PayController.java"
    path.write_text(JAVA)

    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True)

    git("add", path.name)
    git(
        "-c",
        "user.name=Example",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        "commit",
        "-qm",
        "sample",
    )
    path.write_text(
        JAVA.replace('  @PostMapping("/retry")\n', "").replace(
            "  int retry(int amount) { return pay.check(amount); }\n", ""
        )
    )
    head = local.read(tmp_path, "WORKTREE")
    base = local.read(tmp_path, "HEAD")
    result = graph.analyze(head, base)
    assert result["changes"][0]["kind"] == "deleted"
    assert result["changes"][0]["apiIds"]


def test_candidate_paths_condition_and_cycle():
    from covhub.insights.graph import analyze
    from covhub.insights.points import evidence
    from types import SimpleNamespace

    code = """@RestController
@RequestMapping("/orders")
class OrderController {
    Action action;
    @PostMapping("/{id}")
    void submit(String id) {
        if (id == null) return;
        action.send(id);
    }
}
interface Action { void send(String id); }
class Queue implements Action {
    public void send(String id) {
        if (id.isEmpty()) return;
        save(id);
    }
    void save(String id) { save(id); }
}
class Audit implements Action {
    public void send(String id) {}
}"""
    head = {"OrderController.java": code}
    graph = analyze(head, {"OrderController.java": code.replace("        save(id);", "        save(null);")})
    (api,) = graph["apis"]
    assert api["url"] == "/orders/{id}"
    (change,) = graph["changes"]
    assert change["possibleApiIds"] == [api["id"]]
    path = next(p for p in api["paths"] if p["truncated"])
    assert "id == null" in path["condition"]
    change["code"] = []
    packet = evidence(
        {"name": "order"},
        SimpleNamespace(head="v2", base="v1"),
        {"graph": graph, "head": {k: v.splitlines() for k, v in head.items()}},
        dict(apiIds=[api["id"]], changeIds=[change["id"]], pathId=path["id"]),
    )
    assert packet["items"][0]["pathId"] == path["id"]


def test_project_links_and_upstream_impact(tmp_path, db_url_for_app, monkeypatch):
    monkeypatch.delenv("COVHUB_TOKEN", raising=False)
    monkeypatch.delenv("COVHUB_DATABASE_URL", raising=False)
    path = tmp_path / "hub.json"
    cfg = dict(
        dataDir=str(tmp_path / "data"),
        database=dict(url=db_url_for_app),
        serve=dict(token="secret"),
        insights=dict(
            enabled=True,
            runners=[dict(id="mac", tokenEnv="TI_TEST", services=["svc"])],
            engines=[dict(id="local", kind="codex", runnerId="mac")],
        ),
    )
    monkeypatch.setenv("TI_TEST", "local-key")
    path.write_text(json.dumps(cfg))
    with TestClient(create_app(str(path))) as c:
        c.headers["X-Covhub-Token"] = "secret"
        assert c.post("/api/projects", json={"name": "shop"}).is_success
        for i, name in enumerate(("svc", "checkout", "external")):
            spec = dict(name=name, address="127.0.0.1", port=61001 + i, includes=["example.*"])
            if name != "external":
                spec["project"] = "shop"
            assert c.post("/api/services", json=spec).is_success
        upload(c, "v1", 100)
        upload(c, "v2", 200)
        upstream = """@FeignClient(name="svc")
interface PayClient {
    @PostMapping("/pay")
    int submit(int amount);
}
@RestController
class BuyController {
    PayClient client;
    @PostMapping("/buy")
    int buy(int amount) {return client.submit(amount);}
    @GetMapping("/ping")
    int ping(){return 1;}
}"""
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as z:
            z.writestr("src/main/java/PayController.java", upstream)
        c.post(
            "/api/upload-sources?service=checkout&version=sha99&diff=skip", content=blob.getvalue()
        ).raise_for_status()
        assert set(c.get(ROOT + "/workspace").json()["peers"]) == {"checkout"}
        selection = dict(head="v2", base="v1", peers={"checkout": "sha99"})
        assert c.post(ROOT + "/scans", json=dict(selection, peers={"external": "v1"})).status_code == 409
        url, data = run(c, "/scans", selection)
        result = data["result"]
        (change,) = result["changes"]
        assert {a["url"] for a in result["apis"] if a["id"] in change["apiIds"]} == {"/pay", "/retry", "/buy"}
        api = next(a for a in result["apis"] if a["url"] == "/buy")
        chain = [result["nodes"][n] for n in api["paths"][0]["nodes"]]
        assert [n["service"] for n in chain][:4] == ["checkout", "checkout", "svc", "svc"]
        assert "client.submit" in c.get(url + "/source?node=" + chain[0]["id"]).text
        # 当前执行器只获变更服务授权，上游源码不可交给它。
        c.headers["X-Runner-Token"] = "local-key"
        c.post("/api/insights/runner/claim", json=dict(runnerId="mac", engines=["local"])).raise_for_status()
        denied = c.post(
            ROOT + "/generate",
            json=dict(engine="local", scanId=data["job"]["id"], apiIds=[api["id"]], changeIds=[change["id"]]),
        )
        assert denied.status_code == 409 and "授权" in denied.text
        _, cases = run(
            c,
            "/generate",
            dict(engine="rules", scanId=data["job"]["id"], apiIds=[api["id"]], changeIds=[change["id"]]),
        )
        assert "checkout" in str(cases["points"])
        c.post(
            "/api/upload-sources?service=checkout&version=sha99&diff=skip", content=blob.getvalue()
        ).raise_for_status()
        assert c.get(url).json()["result"]["stale"]


def test_project_three_hops_and_cycle():
    from covhub.insights.graph import analyze

    files = {
        "store/App.java": """@RestController class ShopController {
            RestTemplate web;
            @GetMapping("/buy") int buy() { return web.getForObject("http://order/orders/7", Integer.class); }
        }""",
        "order/App.java": """@FeignClient(value="stock", path="/stock") interface StockClient {
            @PostMapping("/check") int check();
        }
        @RestController class OrderController {
            StockClient client;
            @GetMapping("/orders/{id}") int view() {return client.check();}
        }""",
        "stock/App.java": """@FeignClient("store") interface ShopClient {
            @GetMapping("/buy") int buy();
        }
        @RestController class StockController {
            ShopClient client;
            @PostMapping("/stock/check") int check() {return client.buy();}
            @GetMapping("/stock/check") int unrelated() {return 2;}
        }""",
        "other/App.java": """@RestController class OrderController {
            @GetMapping("/orders/{id}") int view(){return 1;}
        }""",
    }
    result = analyze(files, services=["store", "order", "stock", "other"])
    start = next(api for api in result["apis"] if api["service"] == "store")
    (path,) = start["paths"]
    assert [result["nodes"][k]["service"] for k in path["nodes"]] == [
        "store",
        "store",
        "order",
        "order",
        "stock",
        "stock",
        "store",
    ]
    assert path["truncated"] and path["uncertain"]
    assert all("unrelated" not in result["nodes"][k]["label"] for k in path["nodes"])
