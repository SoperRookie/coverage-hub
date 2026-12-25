"""按服务独立建符号表。只有目标服务、请求方式和路由都匹配时才创建跨服务边。"""

from collections import defaultdict
import re
from urllib.parse import urlsplit

from .graph_java import Edge, Index


def _segments(url):
    return tuple(re.sub(r"\{[^{}]+\}", "{}", part) for part in url.strip("/").split("/") if part)


def _match(request, route):
    if len(request) != len(route):
        return False
    return all(a == b or b == "{}" or a == "{}" for a, b in zip(request, route))


def _link(index, names):
    hosts = defaultdict(list)
    by_service = defaultdict(list)
    for service in names:
        hosts[service.lower()].append(service)
    for api in index.apis:
        by_service[api["service"]].append((api, _segments(api["url"])))
    for n in index.nodes.values():
        if not n.get("remote"):
            continue
        matches = {}
        for request in n["remote"]:
            targets = hosts.get(request["host"].lower(), [])
            if len(targets) != 1 or targets[0] == n["service"]:
                continue
            parts = _segments(request["url"])
            for api, segments in by_service[targets[0]]:
                if request["method"] not in ("ANY", api["method"]) and api["method"] != "ANY":
                    continue
                if not _match(parts, segments):
                    continue
                wildcard = any(x != y for x, y in zip(parts, segments))
                possible = (
                    wildcard
                    or len(n["remote"]) > 1
                    or request["method"] == "ANY"
                    or bool(api["mapping"])
                    or api["method"] == "ANY"
                )
                matches[api["id"]] = (api, possible)
        if not matches:
            index.warnings.append(f"{n['service']} · {n['label']} 未匹配到所选服务的下游路由")
            continue
        for api, possible in matches.values():
            index.edges[n["id"]].append(
                Edge(api["entry"], n["start"], api["mapping"], possible or len(matches) > 1)
            )
            n.setdefault("targets", []).append(
                dict(id=api["entry"], service=api["service"], route=api["method"] + " " + api["url"])
            )
        if len(matches) > 1:
            index.warnings.append(n["label"] + " 匹配多个下游入口，保留候选路径")


def project_index(files, services):
    if not services:
        return Index(files)
    combined = Index({})
    buckets = {name: {} for name in services}
    for key, text in files.items():
        buckets[key.split("/", 1)[0]][key] = text
    for service, code in buckets.items():
        part = Index(code)
        for obj in [*part.nodes.values(), *part.apis]:
            obj["service"] = service
        combined.apis.extend(part.apis)
        combined.edges.update(part.edges)
        combined.nodes.update(part.nodes)
        combined.regions.update(part.regions)
        combined.warnings.extend(part.warnings)
        for k, v in part.stats.items():
            combined.stats[k] += v
    _link(combined, services)
    return combined


def rest_target(receiver, method, first):
    verbs = {
        "getForObject": "GET",
        "getForEntity": "GET",
        "postForObject": "POST",
        "postForEntity": "POST",
        "put": "PUT",
        "delete": "DELETE",
        "patchForObject": "PATCH",
    }
    if (
        method not in verbs
        or not re.search(r"\b(?:RestTemplate|RestOperations)\b", receiver)
        or not first.startswith('"')
    ):
        return []
    try:
        url = urlsplit(first.strip('"'))
        if url.scheme in ("http", "https") and url.hostname and not url.username:
            return [dict(host=url.hostname, method=verbs[method], url=url.path)]
    except ValueError:
        pass
    return []
