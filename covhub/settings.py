"""数据库设置覆盖文件默认值。密钥与数据库分开保存。"""
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from .config import apply_watch_override
from .db.engine import session_scope
from .db.models import HubSetting
from .errors import CovhubError


def credential(cfg, value, *, encrypt=False):
    path = Path(cfg["baseDir"]) / ".covhub-settings.key"
    try:
        if encrypt and not path.exists():
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(Fernet.generate_key())
        cipher = Fernet(path.read_bytes())
        if encrypt:
            return cipher.encrypt(value.encode()).decode()
        return cipher.decrypt(value.encode()).decode()
    except (InvalidToken, OSError, ValueError):
        raise CovhubError("无法读写凭据，请检查配置目录权限或恢复原 .covhub-settings.key") from None


def save(key, revision, value, service_id=None):
    try:
        with session_scope() as session:
            if revision == 0:
                session.add(HubSetting(key=key, service_id=service_id, revision=1, value=value))
            else:
                changed = session.execute(
                    update(HubSetting).where(HubSetting.key == key, HubSetting.revision == revision)
                    .values(value=value, revision=revision + 1)
                )
                if not changed.rowcount:
                    raise CovhubError("配置已变更，请刷新后重试")
    except IntegrityError:
        raise CovhubError("服务或配置已变更，请刷新后重试") from None


def apply_settings(cfg):
    with session_scope() as session:
        rows = session.execute(select(HubSetting.key, HubSetting.service_id, HubSetting.revision, HubSetting.value)).all()
    cfg["_revisions"] = {row.key: row.revision for row in rows}
    if not rows:
        return
    names = {s["id"]: s["name"] for s in cfg["services"]}
    for row in rows:
        value = row.value
        if row.key == "general":
            cfg.setdefault("insights", {})["enabled"] = value["enabled"]
            if value["address"] or cfg.get("collect"):
                cfg.setdefault("collect", {})["advertiseAddress"] = value["address"]
            cfg.setdefault("watch", {})["intervalSeconds"] = value["interval"]
            apply_watch_override(cfg)
        elif row.key == "analysis":
            cfg.setdefault("insights", {}).update(value)
            for item in value["engines"] + value["runners"]:
                if item.get("sealed"):
                    try:
                        field = "_token" if "tokenEnv" in item else "_apiKey"
                        item[field] = credential(cfg, item["sealed"])
                    except CovhubError:
                        item["_invalid"] = True
        elif row.service_id in names:
            repos = cfg.setdefault("gitSources", {}).setdefault("repositories", {})
            name = names[row.service_id]
            if value:
                repos[name] = value
            else:
                repos.pop(name, None)
