"""测试洞察。只在服务端绑定调用路径、行号、引擎和执行器授权范围。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import os
import secrets
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from .. import config, git_sources, sources
from ..db.engine import session_scope
from ..db.models import InsightJob as Job, InsightPoint as Point, Service
from ..errors import CovhubError
from ..insights import engines, points, snapshot
from .auth import get_cfg, require_token, token_ok

router = APIRouter(prefix="/api/insights", tags=["测试洞察"])
ACTIVE = ("running", "queued")


def setup(app):
    app.state.insight_pool = ThreadPoolExecutor(2, thread_name_prefix="insight")
    app.state.runners = {}
    with session_scope() as s:
        s.execute(
            update(Job).where(Job.status.in_(ACTIVE)).values(status="failed", error="服务已重启，请重试")
        )


def enabled(cfg):
    return (cfg.get("insights") or {}).get("enabled") is True and bool(config.token(cfg))


def settings(cfg, key):
    return (cfg.get("insights") or {}).get(key) or []


def context(service: str, cfg=Depends(get_cfg), auth=Depends(require_token)):
    if not enabled(cfg):
        raise CovhubError("请在系统设置中开启测试洞察并设置平台登录令牌")
    return cfg, config.find_service(cfg, service)


def allowed(row, name):
    return "services" not in row or name in row["services"]


def catalog(cfg, name, state):
    yield dict(id="rules", kind="rules", label="内置规则"), ""
    for e in settings(cfg, "engines"):
        if e["id"] == "rules" or not allowed(e, name):
            continue
        reason = ""
        runner = e.get("runnerId")
        if runner:
            if e["kind"] not in engines.CLI or not any(
                r["id"] == runner and name in r.get("services", []) for r in settings(cfg, "runners")
            ):
                continue
            if state.runners.get((runner, e["id"]), datetime.min) <= datetime.now():
                reason = "执行器离线或未启用该引擎"
        elif e["kind"] in engines.DIRECT:
            try:
                engines.check_engine(e)
            except CovhubError as err:
                reason = str(err)
        else:
            continue
        yield e, reason


def public(j):
    return dict(
        id=j.id,
        kind=j.kind,
        head=j.head,
        base=j.base,
        archive=j.params.get("archive"),
        peers=j.params.get("peers", {}),
        createdAt=j.created_at.isoformat(),
        status=j.status,
        error=j.error,
        engine=j.engine,
        scanId=j.scan_id,
        pathId=j.params.get("pathId"),
        apiIds=j.params.get("apiIds", []),
        changeIds=j.params.get("changeIds", []),
    )


def get_job(s, svc, key):
    job = s.get(Job, key)
    if not job or job.service_id != svc["id"]:
        raise HTTPException(404, "任务不存在")
    return job


def present(p):
    return dict(**p.detail, id=p.id, status=p.status, revision=p.revision, history=p.history)


def all_points(s, job):
    cond = Point.scan_id == job.id if job.kind == "scan" else Point.job_id == job.id
    return [present(p) for p in s.scalars(select(Point).where(cond).order_by(Point.id))]


def expire(s):
    s.execute(
        update(Job)
        .where(Job.status.in_(ACTIVE), Job.expires_at < datetime.now())
        .values(status="failed", error="任务已超时，请重试", lease=None)
    )


@router.get("/{service}/workspace", dependencies=[Depends(require_token)])
def workspace(service: str, request: Request, cfg=Depends(get_cfg)):
    svc = config.find_service(cfg, service)
    if not enabled(cfg):
        return dict(enabled=False, versions=[], engines=[], jobs=[])
    options = [
        dict(
            id=e["id"],
            label=e.get("label", e["id"]),
            kind=e["kind"],
            model=e.get("model", ""),
            runnerId=e.get("runnerId"),
            available=not reason,
            reason=reason,
        )
        for e, reason in catalog(cfg, service, request.app.state)
    ]
    with session_scope() as s:
        expire(s)
        jobs = s.scalars(select(Job).where(Job.service_id == svc["id"]).order_by(Job.created_at.desc()))
        peers = {
            row["name"]: sources.uploaded_versions(cfg, row)
            for row in cfg["services"]
            if svc.get("project") and row.get("project") == svc["project"] and row["id"] != svc["id"]
        }
        return dict(
            gitSource=git_sources.source_status(cfg, service),
            enabled=True,
            versions=sources.uploaded_versions(cfg, svc),
            peers=peers,
            engines=options,
            jobs=[public(j) for j in jobs],
        )


def finish(job, packet=None, raw=None, error=None):
    with session_scope() as s:
        changed = s.execute(
            update(Job)
            .where(Job.id == job.id, Job.status == "running", Job.lease == job.lease)
            .values(status="failed" if error else "done", error=error, lease=None)
        )
        if not changed.rowcount:
            raise CovhubError("任务已取消或过期")
        if packet and not error:
            for detail in points.verified(raw, packet, job.engine):
                s.add(Point(id=uuid4().hex, job_id=job.id, scan_id=job.scan_id, detail=detail))


def evidence(cfg, svc, job):
    with session_scope() as s:
        parent = get_job(s, svc, job.scan_id)
    # 证据可以包含整个上游服务的调用链，所有参与方都必须在允许范围内。
    if job.engine != "rules":
        for peer in [svc["name"], *parent.params.get("peers", {})]:
            if not any(
                e["id"] == job.engine and e.get("runnerId") == job.runner_id and allowed(e, peer)
                for e in settings(cfg, "engines")
            ):
                raise CovhubError("引擎未获全部关联服务授权")
            if job.runner_id and not any(
                r["id"] == job.runner_id and peer in r.get("services", []) for r in settings(cfg, "runners")
            ):
                raise CovhubError("执行器未获全部关联服务授权")
    return points.evidence(svc, parent, snapshot.load(cfg, svc, parent, True), job.params)


def execute(cfg, svc, job, engine):
    with session_scope() as s:
        if not s.execute(
            update(Job).where(Job.id == job.id, Job.status == "queued").values(status="running")
        ).rowcount:
            return
    try:
        if job.kind == "scan":
            snapshot.scan(cfg, svc, job)
            finish(job)
        else:
            packet = evidence(cfg, svc, job)
            raw = points.rules(packet) if job.engine == "rules" else engines.generate(engine, packet)
            finish(job, packet, raw)
    except Exception as err:
        if job.kind == "scan":
            snapshot.location(cfg, svc, job.id).unlink(missing_ok=True)
        with session_scope() as s:
            s.execute(
                update(Job)
                .where(Job.id == job.id, Job.status == "running")
                .values(
                    status="failed",
                    error=str(err)
                    if isinstance(err, CovhubError)
                    else "任务失败，请检查源码编码、依赖和配置（%s）" % type(err).__name__,
                )
            )


def submit(request, cfg, svc, job, engine=None):
    job.id = uuid4().hex
    job.expires_at = datetime.now() + timedelta(minutes=15)
    with session_scope() as s:
        expire(s)
        if len(s.scalars(select(Job.id).where(Job.status.in_(ACTIVE)).limit(16)).all()) >= 16:
            raise CovhubError("已有 16 个活跃任务，请稍后重试")
        s.add(job)
    if not job.runner_id:
        request.app.state.insight_pool.submit(execute, cfg, svc, job, engine)
    return {"job": public(job)}


class Scan(BaseModel):
    head: str
    base: str | None = None
    archive: str | None = None
    peers: dict[str, str] = Field(default_factory=dict, max_length=30)


@router.post("/{service}/scans")
def scan(request: Request, body: Scan, ctx=Depends(context)):
    cfg, svc = ctx
    job = Job(
        service_id=svc["id"],
        kind="scan",
        head=body.head,
        base=body.base,
        params={"archive": body.archive, "peers": body.peers},
    )
    snapshot.validate(cfg, svc, job)
    return submit(request, cfg, svc, job)


class Selection(BaseModel):
    scanId: str
    pathId: str | None = Field(default=None, max_length=40)
    engine: str = Field(min_length=1, max_length=80)
    apiIds: list[str] = Field(min_length=1, max_length=20)
    changeIds: list[str] = Field(min_length=1, max_length=20)


@router.post("/{service}/generate")
def generate(request: Request, body: Selection, ctx=Depends(context)):
    cfg, svc = ctx
    with session_scope() as s:
        parent = get_job(s, svc, body.scanId)
    for engine, reason in catalog(cfg, svc["name"], request.app.state):
        if engine["id"] == body.engine:
            if reason:
                raise CovhubError(reason)
            job = Job(
                service_id=svc["id"],
                kind="generate",
                head=parent.head,
                base=parent.base,
                scan_id=parent.id,
                engine=body.engine,
                runner_id=engine.get("runnerId"),
                params=dict(
                    peers=parent.params.get("peers", {}),
                    apiIds=body.apiIds,
                    changeIds=body.changeIds,
                    pathId=body.pathId,
                    archive=parent.params.get("archive"),
                ),
            )
            evidence(cfg, svc, job)
            return submit(request, cfg, svc, job, engine)
    raise CovhubError("引擎未授权")


@router.get("/{service}/jobs/{key}")
def result(key: str, ctx=Depends(context)):
    cfg, svc = ctx
    with session_scope() as s:
        expire(s)
        job = get_job(s, svc, key)
        rows = all_points(s, job)
    graph = snapshot.load(cfg, svc, job)["graph"] if job.kind == "scan" and job.status == "done" else None
    return dict(job=public(job), points=rows, result=graph)


@router.post("/{service}/jobs/{key}/cancel")
def cancel(key: str, ctx=Depends(context)):
    _, svc = ctx
    with session_scope() as s:
        get_job(s, svc, key)
        if not s.execute(
            update(Job).where(Job.id == key, Job.status.in_(ACTIVE)).values(status="cancelled", lease=None)
        ).rowcount:
            raise CovhubError("任务已经结束")
        return dict(job=public(get_job(s, svc, key)))


@router.get("/{service}/jobs/{key}/source")
def source(key: str, node: str, base: bool = False, ctx=Depends(context)):
    cfg, svc = ctx
    with session_scope() as s:
        job = get_job(s, svc, key)
    data = snapshot.load(cfg, svc, job)
    n = data["graph"].get("baseNodes" if base else "nodes", {}).get(node)
    if not n or not n["file"]:
        raise HTTPException(404, "缺少该节点源码")
    end = min(n["end"], n["start"] + 399)
    return dict(
        file=n["file"],
        lines=snapshot.lines(data, n["file"], range(n["start"], end + 1), base),
        truncated=end < n["end"],
    )


class Review(BaseModel):
    revision: int
    status: Literal["pending", "accepted", "rejected"]
    title: str = Field(min_length=1, max_length=1024)
    steps: list[str] = Field(min_length=1, max_length=30)
    expected: list[str] = Field(min_length=1, max_length=30)
    comment: str = Field(default="", max_length=2000)


@router.post("/{service}/points/{key}/review")
def review(key: str, body: Review, ctx=Depends(context)):
    cfg, svc = ctx
    if any(not t.strip() or len(t) > 2000 for t in [body.title, *body.steps, *body.expected]):
        raise CovhubError("评审内容为空或过长")
    with session_scope() as s:
        p = s.get(Point, key)
        if not p:
            raise HTTPException(404, "测试点不存在")
        job = get_job(s, svc, p.scan_id)
        if snapshot.versions(cfg, svc, job) != job.params["versions"]:
            raise CovhubError("源码已更新，请重新扫描")
        history = p.history + [
            dict(**p.detail, status=p.status, revision=p.revision, at=datetime.now().isoformat())
        ]
        detail = {**p.detail, **body.model_dump(exclude={"revision", "status"})}
        if not s.execute(
            update(Point)
            .where(Point.id == key, Point.revision == body.revision)
            .values(history=history, status=body.status, detail=detail, revision=Point.revision + 1)
        ).rowcount:
            raise CovhubError("评审版本冲突，请刷新")
        s.refresh(p)
        return dict(point=present(p))


@router.get("/{service}/jobs/{key}/export")
def export(key: str, format: Literal["xlsx", "md", "html"], ctx=Depends(context)):
    cfg, svc = ctx
    with session_scope() as s:
        job = get_job(s, svc, key)
        rows = all_points(s, job)
    body = points.export(job, snapshot.load(cfg, svc, job, True)["graph"], rows, format)
    return Response(
        body,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="insights-{key}.{format}"'},
    )


def authenticate(cfg, runner, token):
    for r in settings(cfg, "runners"):
        if enabled(cfg) and r["id"] == runner and token and token_ok(token, r.get("_token") or os.getenv(r.get("tokenEnv", ""))):
            return r
    raise HTTPException(401, "执行器认证失败")


class Claim(BaseModel):
    runnerId: str
    engines: list[str] = Field(max_length=100)


def permitted(cfg, runner, name, engine):
    return name in runner["services"] and any(
        e["id"] == engine
        and e.get("runnerId") == runner["id"]
        and e["kind"] in engines.CLI
        and allowed(e, name)
        for e in settings(cfg, "engines")
    )


@router.post("/runner/claim")
def claim(request: Request, body: Claim, x_runner_token: str = Header(""), cfg=Depends(get_cfg)):
    r = authenticate(cfg, body.runnerId, x_runner_token)
    now = datetime.now()
    valid = {row["id"] for row in settings(cfg, "engines") if row.get("runnerId") == r["id"]}
    for key in valid.intersection(body.engines):
        request.app.state.runners[r["id"], key] = now + timedelta(seconds=45)
    with session_scope() as s:
        expire(s)
        query = (
            select(Job, Service.name)
            .join(Service)
            .where(Job.status == "queued", Job.runner_id == r["id"], Job.engine.in_(body.engines))
            .order_by(Job.created_at)
        )
        for j, name in s.execute(query):
            if not all(permitted(cfg, r, x, j.engine) for x in [name, *j.params.get("peers", {})]):
                continue
            if s.execute(
                update(Job)
                .where(Job.id == j.id, Job.status == "queued")
                .values(
                    status="running", lease=secrets.token_hex(32), expires_at=now + timedelta(seconds=360)
                )
            ).rowcount:
                s.refresh(j)
                break
        else:
            return {"job": None}
    try:
        packet = evidence(cfg, config.find_service(cfg, name), j)
    except CovhubError as exc:
        finish(j, error=str(exc))
        return {"job": None}
    return dict(job=dict(id=j.id, lease=j.lease, engine=j.engine, evidence=packet))


class Reply(BaseModel):
    runnerId: str
    id: str
    lease: str
    points: list[dict] | None = Field(default=None, max_length=80)
    error: str | None = None


@router.post("/runner/result")
def reply(body: Reply, x_runner_token: str = Header(""), cfg=Depends(get_cfg)):
    r = authenticate(cfg, body.runnerId, x_runner_token)
    with session_scope() as s:
        j = s.get(Job, body.id)
        if (
            not j
            or j.runner_id != r["id"]
            or j.status != "running"
            or not j.lease
            or not token_ok(j.lease, body.lease)
            or j.expires_at <= datetime.now()
        ):
            raise CovhubError("任务租约无效")
        svc = s.get(Service, j.service_id).name
        if not all(permitted(cfg, r, x, j.engine) for x in [svc, *j.params.get("peers", {})]):
            raise HTTPException(403, "服务未授权")
    if body.error:
        finish(j, error="执行器失败，请查看本机日志")
    else:
        finish(j, evidence(cfg, config.find_service(cfg, svc), j), body.points)
    return {"ok": True}
