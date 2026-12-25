"""构建通知只给出服务、版本和提交。仓库地址与 Git 凭据由 Hub 管理。"""

from collections import defaultdict
from contextlib import contextmanager
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Lock
from urllib.parse import urlsplit

from . import ops, sources
from .config import find_service
from .errors import CovhubError
from .layout import safe_segment

# Hub 采用单进程部署。拉取和导出只串行访问同一个仓库，期间不占用采集锁。
_repo_locks = defaultdict(Lock)


def configured(cfg, name):
    options = cfg.get("gitSources") or {}
    return isinstance(options, dict) and isinstance(options.get("repositories"), dict) and name in options["repositories"]


def source_status(cfg, name):
    """前端只需要绑定状态。地址、镜像路径和凭据均留在 Hub。"""
    if not configured(cfg, name):
        return {"state": "unbound"}
    try:
        _, prefix, _ = binding(cfg, name)
        return {"state":"bound", "subdir":prefix}
    except (CovhubError, OSError, ValueError):
        return {"state":"invalid"}


def binding(cfg, name):
    options = cfg.get("gitSources") or {}
    if not isinstance(options, dict) or not isinstance(options.get("repositories", {}), dict):
        raise CovhubError("gitSources.repositories 需要按服务名配置")
    spec = (options.get("repositories") or {}).get(name)
    if not isinstance(spec, dict) or not isinstance(spec.get("url"), str):
        raise CovhubError("请在系统设置 → 服务仓库为服务 %s 绑定仓库" % name)
    url = spec["url"].strip()
    if not url or any(ord(c) < 32 for c in url) or url.startswith("-"):
        raise CovhubError("Git 仓库地址无效")
    if not re.fullmatch(r"[\w.-]+@[\w.-]+:[^\s]+", url):
        try:
            parsed = urlsplit(url)
            valid = (
                parsed.scheme in ("ssh", "https")
                and parsed.hostname
                and not parsed.password
                and not parsed.query
                and not parsed.fragment
                and not (parsed.scheme == "https" and parsed.username)
            )
            valid = valid or Path(url).is_absolute()
        except ValueError:
            valid = False
        if not valid:
            raise CovhubError("请配 SSH、无凭据的 HTTPS 地址或 Hub 本地绝对路径")
    folder = spec.get("subdir", "")
    if (
        not isinstance(folder, str)
        or "\\" in folder
        or any(x in (".", "..", "") for x in folder.split("/") if folder)
    ):
        raise CovhubError("subdir 必须是仓库内的相对目录")
    if not isinstance(options.get("cacheDir", ""), str):
        raise CovhubError("cacheDir 必须是目录路径")
    cache = Path(options.get("cacheDir") or ".covhub-git")
    if not cache.is_absolute():
        cache = Path(cfg["baseDir"]) / cache
    cache = cache.resolve()
    for public in (cfg.get("dataDir"), (cfg.get("serve") or {}).get("webDir")):
        if public and cache.is_relative_to(Path(public).resolve()):
            raise CovhubError("gitSources.cacheDir 必须在 dataDir 和看板目录之外")
    key = hashlib.sha256(url.encode()).hexdigest()
    return url, folder, cache / key


def git(cwd, *args, stdin=None, stdout=subprocess.PIPE, timeout=300, auth=None):
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "ssh:https:file",
        "GIT_NO_REPLACE_OBJECTS": "1",
    }
    if auth:
        # 子进程临时使用，令牌不进入命令行、origin 或镜像配置。
        basic = base64.b64encode(auth.encode()).decode()
        env.update(GIT_CONFIG_COUNT="3", GIT_CONFIG_KEY_0="http.extraHeader",
                   GIT_CONFIG_VALUE_0="Authorization: Basic " + basic,
                   GIT_CONFIG_KEY_1="credential.helper", GIT_CONFIG_VALUE_1="",
                   GIT_CONFIG_KEY_2="http.followRedirects", GIT_CONFIG_VALUE_2="false")
    # 构建环境可能带有工作区的 Git 变量，它们不应影响 Hub 的缓存。
    for key in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    ):
        env.pop(key, None)
    try:
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "http.followRedirects=false", *args],
            cwd=cwd,
            env=env,
            input=stdin,
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=True,
        )
        return result.stdout
    except subprocess.TimeoutExpired:
        raise CovhubError("Git 操作超时，请检查 Hub 到仓库的网络和仓库大小") from None
    except (OSError, subprocess.CalledProcessError):
        raise CovhubError("Git %s 失败，请检查 Hub 的 Git、仓库地址、只读权限和构建提交" % args[0]) from None


def repository_auth(cfg, name):
    from .settings import credential

    spec = cfg["gitSources"]["repositories"][name]
    if spec.get("sealed"):
        return spec["username"] + ":" + credential(cfg, spec["sealed"])


def update(cache, url, commit, auth=None):
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=cache.parent) as temp:
            git(cache.parent, "clone", "--mirror", "--no-local", "--", url, temp, auth=auth)
            os.replace(temp, cache)
        action = "clone"
    else:
        if git(cache, "config", "--get", "remote.origin.url").decode().strip() != url:
            raise CovhubError("缓存仓库的 origin 与绑定地址不一致，请检查缓存")
        git(cache, "fetch", "--prune", "--force", "origin", auth=auth)
        action = "fetch"
    try:
        kind = git(cache, "cat-file", "-t", commit).strip()
    except CovhubError:
        raise CovhubError("仓库未找到该提交，请核对构建 SHA、仓库绑定及远端可见分支") from None
    if kind != b"commit":
        raise CovhubError("SHA 必须指向 commit 对象")
    # SHA-256 仓库也可以接受较短的前缀。必须核实对象的完整 ID。
    if git(cache, "rev-parse", "--verify", commit + "^{commit}").decode().strip() != commit:
        raise CovhubError("提交 SHA 长度与仓库不一致")
    return action


def extract(cache, commit, folder, stage):
    # 只读普通文件的原始 blob。忽略软链接、子模块和导出规则，保留实际构建行号。
    paths = []
    keys = []
    prefix = folder + "/" if folder else ""
    for row in git(cache, "ls-tree", "-rz", commit).split(b"\0"):
        if not row:
            continue
        info, raw = row.split(b"\t", 1)
        mode, kind, oid = info.split()
        path = os.fsdecode(raw)
        if mode not in (b"100644", b"100755") or kind != b"blob" or not path.startswith(prefix):
            continue
        parts = path.split("/")
        if not sources.is_main_source(path) or set(parts) & {".git", "target", "build", "node_modules"}:
            continue
        if "\\" in path or any(x in (".", "..", "") for x in parts):
            raise CovhubError("不安全的 Git 源码路径")
        paths.append(path)
        keys.append(oid)
    if not paths:
        raise CovhubError("该提交或子目录没有主源码，请检查仓库绑定和 subdir")
    with tempfile.TemporaryFile(dir=stage.parent) as stream:
        git(cache, "cat-file", "--batch", stdin=b"\n".join(keys) + b"\n", stdout=stream)
        stream.seek(0)
        for name, key in zip(paths, keys):
            oid, kind, size = stream.readline().split()
            if oid != key or kind != b"blob":
                raise CovhubError("源码对象校验失败")
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as f:
                remaining = int(size)
                while remaining:
                    chunk = stream.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise CovhubError("源码对象不完整")
                    f.write(chunk)
                    remaining -= len(chunk)
            if stream.read(1) != b"\n":
                raise CovhubError("源码对象边界异常")


@contextmanager
def refresh_repo(cache, url, commit, auth=None):
    """同一仓库的一次通知共用一轮更新，服务快照可独立选模块。"""
    with _repo_locks[cache]:
        yield update(cache, url, commit, auth)


@contextmanager
def snapshot(cache, commit, folder):
    with tempfile.TemporaryDirectory(dir=cache.parent) as temp:
        stage = Path(temp)
        extract(cache, commit, folder, stage)
        yield stage


def existing(cfg, name, version, revision):
    """调用方持发布锁。通知可能在 Hub 返回成功后丢失，重试时复用原快照。"""
    svc = find_service(cfg, name)
    folder = sources.sources_dir(cfg, svc, version)
    if folder:
        meta = json.loads((Path(folder) / sources.ROOTS_FILE).read_text(encoding="utf8"))
        if meta.get("git") != revision:
            raise CovhubError("版本已绑定其他提交或来源，请为本次构建使用新的 version")
        return dict(
            version=version,
            commit=revision["commit"],
            action="cached",
            reused=True,
            sources=dict(files=meta["files"], roots=meta["roots"]),
        )
    return None


def publish(cfg, name, version, stage, revision, action, diff, base):
    previous = existing(cfg, name, version, revision)
    if previous:
        return previous
    result = ops.upload_sources(cfg, name, version, str(stage), diff=diff, base=base, git_info=revision)
    return dict(**result, commit=revision["commit"], action=action, reused=False)


def validate(version, commit, diff, base):
    safe_segment(version)
    if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", commit):
        raise CovhubError("commit 需要完整的 Git SHA，请使用 git rev-parse HEAD")
    if diff not in ("auto", "skip"):
        raise CovhubError("diff 只能是 auto 或 skip")
    if base:
        safe_segment(base)
        if version == base:
            raise CovhubError("基线和本次版本不能相同")
