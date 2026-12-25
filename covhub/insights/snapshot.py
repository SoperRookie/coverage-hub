"""扫描时冻结两版源码和行覆盖，避免历史结果显示新版本代码。"""

from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from .. import build, incremental, sources, config
from ..db import repo
from ..errors import CovhubError
from ..layout import safe_segment, svc_dir
from ..locks import LOCK
from .graph import analyze


def identity(cfg, svc, version):
    root = sources.sources_dir(cfg, svc, version)
    if root:
        try:
            meta = (Path(root) / sources.ROOTS_FILE).stat()
            return [meta.st_ino, meta.st_mtime_ns]
        except FileNotFoundError:
            pass
    return None


def versions(cfg, svc, job):
    result = [identity(cfg, svc, version) for version in (job.head, job.base)]
    for name, ref in sorted(job.params.get("peers", {}).items()):
        other = config.find_service(cfg, name)
        if not svc.get("project") or other.get("project") != svc["project"] or name == svc["name"]:
            raise CovhubError("关联服务必须来自同一项目")
        meta = identity(cfg, other, safe_segment(ref))
        if not meta:
            raise CovhubError("关联服务缺少所选源码，请重新选择版本")
        result.append([other["id"], meta])
    return result


def read_java(cfg, svc, version):
    root = Path(sources.sources_dir(cfg, svc, version))
    files = {}
    size = 0
    for path in root.rglob("*.java"):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            continue
        size += path.stat().st_size
        if size > 64 * 1024**2 or len(files) >= 10000 or path.stat().st_size > 2 * 1024**2:
            raise CovhubError("源码过大，请按模块上传，每版最多 10000 个文件、64 MiB，单文件 2 MiB")
        files[path.relative_to(root).as_posix()] = path.read_text(
            encoding=svc.get("sourceEncoding") or "UTF-8"
        )
    if not files:
        raise CovhubError("版本 %s 中缺少 Java 主源码" % version)
    return files


def coverage(cfg, svc, job, files, unit, warnings):
    name = svc["name"]
    root = Path(svc_dir(cfg, svc))
    try:
        with LOCK:
            if unit:
                report = repo.unit_report(name, job.head)
                folder = root / "unit" / job.head
            elif job.params.get("archive"):
                archive = "versions/" + job.params["archive"]
                report = repo.archive_by_dir(name, archive)
                folder = root / archive
            else:
                report = repo.latest(name)
                folder = root / "current"
            xml = folder / "jacoco.xml"
            if not report or report["version"] != job.head or not xml.is_file():
                return {}
            source = sources.sources_dir(cfg, svc, job.head)
            if not source or (Path(source) / sources.ROOTS_FILE).stat().st_mtime_ns > xml.stat().st_mtime_ns:
                warnings.append("源码晚于" + ("单测" if unit else "运行时") + "报告，请重新出报告核对行号")
                return {}
            probes = build.unit_files(str(xml), report) if unit else incremental.parse_jacoco(xml)["files"]
    except Exception:
        warnings.append("读取覆盖率失败，请核对报告及模块")
        return {}
    by_rel = defaultdict(list)
    for group, rel in probes or {}:
        by_rel[rel.lstrip("/")].append((group, probes[group, rel]))
    matches = defaultdict(list)
    for file in files:
        module, _, rel = incremental.normalize_path(file)
        hits = incremental._lookup(by_rel, rel, file, module)
        if len(hits) == 1:
            matches[hits[0]].append(file)
    result = {}
    for (group, rel), names in matches.items():
        if len(names) == 1:
            result[names[0]] = {
                str(n): "hit" if ci else "missed"
                for n, (_, ci) in probes.get((group, rel), probes.get((group, "/" + rel), {})).items()
            }
    return result


def lines(snapshot, file, numbers, base=False):
    source = snapshot["base" if base else "head"][file]

    def state(kind, nr):
        probes = snapshot[kind].get(file)
        return "unknown" if base or probes is None else probes.get(str(nr), "nocode")

    return [
        dict(nr=n, text=source[n - 1], runtime=state("runtime", n), unit=state("unit", n))
        for n in numbers
        if 1 <= n <= len(source)
    ]


def location(cfg, svc, key):
    return Path(svc_dir(cfg, svc)) / "sources" / ".insights" / (key + ".json.gz")


def scan(cfg, svc, job):
    peers = job.params.get("peers", {})
    heads = {svc["name"]: job.head, **peers}
    scope = list(heads) if peers else None
    head = {}
    base = {} if job.base else None
    modules = {}
    size = 0
    with LOCK:
        if job.params["versions"] != versions(cfg, svc, job):
            raise CovhubError("源码已更新，请重新扫描")
        for name, version in heads.items():
            service = config.find_service(cfg, name) if peers else svc
            target = read_java(cfg, service, version)
            prefix = name + "/" if peers else ""
            modules[name] = (service, target, prefix)
            head.update({prefix + file: text for file, text in target.items()})
            if base is not None:
                previous = read_java(cfg, svc, job.base) if name == svc["name"] else target
                base.update({prefix + file: text for file, text in previous.items()})
            size += sum(len(text.encode()) for text in target.values())
            if len(head) > 10000 or size > 64 * 1024**2:
                raise CovhubError("项目源码合计超过 10000 文件或 64 MiB，请减少关联服务")
    graph = analyze(head, base, scope)
    graph["services"] = heads
    graph["primary"] = svc["name"]
    digest = hashlib.sha256()
    for data in (head, base or {}):
        digest.update(json.dumps(data, sort_keys=True, ensure_ascii=False).encode())
    graph["digest"] = digest.hexdigest()
    snapshot = {"graph": graph, "head": {}, "base": {}}
    for kind, data in (("head", head), ("base", base or {})):
        snapshot[kind] = {file: text.splitlines() for file, text in data.items()}
    for kind in ("runtime", "unit"):
        snapshot[kind] = {}
        for name, (service, target, prefix) in modules.items():
            local = job if name == svc["name"] else SimpleNamespace(head=heads[name], params={})
            probes = coverage(cfg, service, local, target, kind == "unit", graph["warnings"])
            snapshot[kind].update({prefix + file: rows for file, rows in probes.items()})
    for change in graph["changes"]:
        change["code"] = lines(
            snapshot, change["file"], (change["lines"] or change["baseLines"])[:200], not change["lines"]
        )
    path = location(cfg, svc, job.id)
    path.parent.mkdir(exist_ok=True)
    with gzip.open(path, "wt", encoding="utf8", compresslevel=3) as f:
        json.dump(snapshot, f, ensure_ascii=False)


def load(cfg, svc, job, fresh=False):
    if job.kind != "scan" or job.status != "done":
        raise CovhubError("需要已完成的扫描")
    stale = versions(cfg, svc, job) != job.params["versions"]
    if stale and fresh:
        raise CovhubError("源码已更新，请重新扫描")
    try:
        with gzip.open(location(cfg, svc, job.id), "rt", encoding="utf8") as f:
            data = json.load(f)
    except (OSError, ValueError, EOFError):
        raise CovhubError("扫描快照已丢失或损坏，请重新扫描") from None
    data["graph"]["stale"] = stale
    return data


def validate(cfg, svc, job):
    safe_segment(job.head)
    if job.base:
        safe_segment(job.base)
    if job.base == job.head:
        raise CovhubError("请选择不同的源码版本")
    archive = job.params.get("archive")
    if archive:
        row = repo.archive_by_dir(svc["name"], "versions/" + safe_segment(archive))
        if not row or row["version"] != job.head:
            raise CovhubError("归档与目标版本不匹配")
    ids = versions(cfg, svc, job)
    if not ids[0] or (job.base and not ids[1]):
        raise CovhubError("请先上传所选版本的源码")
    job.params["versions"] = ids
