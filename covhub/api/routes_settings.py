"""系统设置。地址变化时不能把原有凭据转发给新主机。"""
import re
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .. import config, git_sources, settings
from ..errors import CovhubError
from ..insights import engines
from ..locks import LOCK
from .auth import get_cfg, require_token


def protected(cfg=Depends(get_cfg), auth=Depends(require_token)):
    if not config.token(cfg):
        raise HTTPException(403, "请先设置平台登录令牌再管理系统设置")
    return cfg


router = APIRouter(prefix="/api/settings", tags=["系统设置"], dependencies=[Depends(protected)])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Versioned(Input):
    revision: int = Field(ge=0)


class General(Versioned):
    enabled: bool
    address: str = Field(max_length=253, pattern=r"^[a-zA-Z0-9_.:-]*$")
    interval: int = Field(ge=10, le=86400)


class Source(Versioned):
    url: str = Field(max_length=1024)
    subdir: str = Field(default="", max_length=500)
    username: str = Field(default="", max_length=120, pattern=r"^[^:\s]*$")
    secret: SecretStr | None = Field(default=None, max_length=4096)
    clear: bool = False


class Entry(Input):
    id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,80}$")
    secret: SecretStr | None = Field(default=None, max_length=4096)
    clear: bool = False
    services: list[str] | None = Field(default=None, max_length=500)


class Runner(Entry):
    services: list[str] = Field(min_length=1, max_length=500)


class Engine(Entry):
    kind: Literal["openai", "ollama", "codex", "claude", "cursor"]
    label: str = Field(min_length=1, max_length=100)
    model: str = Field(default="", max_length=200)
    baseUrl: str = Field(default="", max_length=1024)
    runnerId: str = Field(default="", max_length=80)


class Analysis(Versioned):
    engines: list[Engine] = Field(max_length=100)
    runners: list[Runner] = Field(max_length=100)


def revision(cfg, key):
    return cfg["_revisions"].get(key, 0)


def public_entry(row):
    fields = ("id", "kind", "label", "services", "model", "runnerId", "baseUrl")
    result = {k: row[k] for k in fields if k in row}
    result["hasSecret"] = bool(row.get("sealed") or row.get("apiKeyEnv") or row.get("tokenEnv"))
    return result


@router.get("", summary="查看系统设置（凭据仅返回配置状态）")
def read(cfg=Depends(protected)):
    collect = cfg.get("collect") or {}
    options = cfg.get("insights") or {}
    sources = (cfg.get("gitSources") or {}).get("repositories") or {}
    services = []
    for svc in cfg["services"]:
        name = svc["name"]
        spec = sources.get(name) or {}
        if not isinstance(spec, dict):
            spec = {}
        url = spec.get("url") or ""
        # 旧配置可能含有内嵌密码，拒绝将其带回看板。
        if not isinstance(url, str) or ("://" in url and ("?" in url or "#" in url or
                                         re.search(r"://[^/]*:[^/]*@", url))):
            url = ""
        services.append(dict(name=name, project=svc.get("project"),
                             revision=revision(cfg, "source:" + str(svc["id"])),
                             url=url, subdir=spec.get("subdir") or "",
                             username=spec.get("username", ""), hasSecret=bool(spec.get("sealed"))))
    return dict(
        services=services,
        general=dict(revision=revision(cfg, "general"), enabled=options.get("enabled") is True,
                     address=collect.get("advertiseAddress") or "", port=collect.get("port"),
                     interval=(cfg.get("watch") or {}).get("intervalSeconds", 300)),
        analysis=dict(revision=revision(cfg, "analysis"),
                      engines=[public_entry(e) for e in options.get("engines") or []],
                      runners=[public_entry(r) for r in options.get("runners") or []]),
    )


@router.put("/general", summary="更新测试洞察开关与采集配置")
def general(body: General, cfg=Depends(protected)):
    if body.address in ("0.0.0.0", "::") or (body.address and not re.fullmatch(r"[\w.-]+|[a-fA-F0-9:]+", body.address)):
        raise CovhubError("请填写业务 JVM 能访问的主机名或 IP，端口单独由部署指定")
    with LOCK:
        settings.save("general", body.revision, body.model_dump(exclude={"revision"}))
    return {"ok": True}


def keep_secret(cfg, body, old, same_target):
    if body.secret and body.secret.get_secret_value().strip():
        if any(ord(c) < 32 for c in body.secret.get_secret_value().strip()):
            raise CovhubError("凭据中不能含有换行或控制字符")
        return settings.credential(cfg, body.secret.get_secret_value().strip(), encrypt=True)
    if body.clear:
        return None
    if old.get("sealed") and not same_target:
        raise CovhubError("地址或账号变更后，请重新填写凭据或勾选清除")
    return old.get("sealed")


def source_spec(cfg, name, body):
    if not body.url:
        return {}
    if body.url.startswith("https://") and "@" in body.url.split("/")[2]:
        raise CovhubError("仓库地址不能带账号，请使用独立的用户名和令牌输入框")
    # 本地路径仅支持原来由部署管理员显式绑定的仓库。
    if not re.fullmatch(r"(?:https://|ssh://)[^\s\\]+|[\w.-]+@[\w.-]+:[^\s\\]+", body.url):
        raise CovhubError("请输入 SSH 或 HTTPS 仓库地址")
    if body.url.startswith("ssh://"):
        try:
            user = urlsplit(body.url).username
        except ValueError:
            raise CovhubError("SSH 仓库地址格式错误") from None
        if user and not re.fullmatch(r"[\w.-]+", user):
            raise CovhubError("请输入合法的 SSH 用户名")
    spec = dict(url=body.url, subdir=body.subdir)
    old = ((cfg.get("gitSources") or {}).get("repositories") or {}).get(name) or {}
    git_sources.binding({**cfg, "gitSources": {**(cfg.get("gitSources") or {}),
                                             "repositories": {name: spec}}}, name)
    if body.url.startswith("https://") and not urlsplit(body.url).path.strip("/"):
        raise CovhubError("仓库地址需要包含项目路径")
    sealed = keep_secret(cfg, body, old, body.url == old.get("url") and body.username == old.get("username", ""))
    if sealed:
        if urlsplit(body.url).scheme != "https" or not body.username:
            raise CovhubError("使用访问令牌时请填写 HTTPS 地址和 Git 用户名")
        spec.update(username=body.username, sealed=sealed)
    return spec


@router.put("/sources/{name}", summary="绑定仓库，地址为空时解除绑定")
def source(name: str, body: Source, cfg=Depends(protected)):
    service = config.find_service(cfg, name)
    with LOCK:
        spec = source_spec(cfg, name, body)
        settings.save("source:" + str(service["id"]), body.revision, spec, service["id"])
    return {"ok": True}


@router.post("/sources/{name}/test", summary="验证已保存仓库的只读权限")
def test_source(name: str, cfg=Depends(protected)):
    config.find_service(cfg, name)
    url, _, _ = git_sources.binding(cfg, name)
    git_sources.git(cfg["baseDir"], "ls-remote", "--exit-code", "--", url, "HEAD",
                    auth=git_sources.repository_auth(cfg, name), timeout=20)
    return {"ok": True}


def analysis_rows(cfg, items, key):
    existing = {row["id"]: row for row in (cfg.get("insights") or {}).get(key) or []}
    if len({item.id for item in items}) != len(items):
        raise CovhubError("标识不能重复")
    rows = []
    for item in items:
        old = existing.get(item.id, {})
        row = dict(id=item.id)
        if item.services is not None:
            if not item.services:
                raise CovhubError("请选择至少一项授权服务")
            row["services"] = list(dict.fromkeys(item.services))
        if isinstance(item, Engine):
            if item.id == "rules":
                raise CovhubError("rules 是内置规则保留标识")
            row.update(kind=item.kind, label=item.label)
            if item.kind in engines.CLI:
                if not item.runnerId:
                    raise CovhubError("请为本地智能体选择执行器")
                row["runnerId"] = item.runnerId
                rows.append(row)
                continue
            engines.endpoint(item.baseUrl)
            if not item.model or item.model.startswith("-"):
                raise CovhubError("请填写模型名")
            row.update(model=item.model, baseUrl=item.baseUrl)
            same = old.get("baseUrl") == item.baseUrl and old.get("kind") == item.kind
            env = "apiKeyEnv"
        else:
            same = True
            env = "tokenEnv"
        sealed = keep_secret(cfg, item, old, same)
        if sealed:
            row.update(sealed=sealed)
            if env == "tokenEnv":
                row[env] = ""
        elif old.get(env) and not item.clear:
            if not same:
                raise CovhubError("目标地址已变化，请重新输入凭据或勾选清除")
            row[env] = old[env]
        elif env == "tokenEnv":
            raise CovhubError("请填写执行器的专用令牌")
        if "timeoutSeconds" in old:
            row["timeoutSeconds"] = old["timeoutSeconds"]
        rows.append(row)
    return rows


@router.put("/analysis", summary="更新模型与本地执行器")
def analysis(body: Analysis, cfg=Depends(protected)):
    with LOCK:
        runners = analysis_rows(cfg, body.runners, "runners")
        models = analysis_rows(cfg, body.engines, "engines")
        by_id = {r["id"]: r for r in runners}
        for model in models:
            target = model.get("runnerId")
            if not target:
                continue
            if target not in by_id:
                raise CovhubError("请先添加智能体关联的执行器")
            if model.get("services") and not set(model["services"]).issubset(by_id[target]["services"]):
                raise CovhubError("执行器授权范围需要覆盖智能体选择的全部服务")
        settings.save("analysis", body.revision, dict(engines=models, runners=runners))
    return {"ok": True}
