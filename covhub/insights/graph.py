"""构造入口到叶子的路径，按两版方法区间反查变更。"""

from collections import defaultdict
from difflib import SequenceMatcher

from .graph_java import uid
from .project import project_index


def trace(index):
    callers = defaultdict(set)
    for api in index.apis:
        paths = api["paths"] = []
        stack = [([api["entry"]], api["mapping"], False)]
        while stack and len(paths) < 256:
            nodes, condition, uncertain = stack.pop()
            current = nodes[-1]
            edges = index.edges[current]
            cut = len(nodes) >= 48 or current in nodes[:-1]
            if edges and not cut:
                for edge in reversed(edges[:256]):
                    branch = " && ".join(filter(None, (condition, edge.condition)))
                    stack.append((nodes + [edge.target], branch, uncertain or edge.possible))
                if len(edges) > 256:
                    index.warnings.append(index.nodes[current]["label"] + " 调用过多，已截断")
                continue
            paths.append(
                dict(
                    id=uid(api["id"], nodes, condition),
                    nodes=nodes,
                    condition=condition,
                    uncertain=uncertain,
                    truncated=cut,
                )
            )
            for node in nodes:
                callers[node].add(api["id"])
        if stack:
            index.warnings.append(api["url"] + " 路径超过 256 条，请补充人工检查")
    return callers


def regions(index, file, numbers):
    # 单个大文件整段新增时只沿行号扫描一次。保留最内层方法及同一行的并列方法。
    groups = defaultdict(list)
    ranges = sorted(index.regions[file])
    cursor = 0
    active = []
    for nr in numbers:
        while cursor < len(ranges) and ranges[cursor][0][0] < nr:
            active.append(ranges[cursor])
            cursor += 1
        active = [r for r in active if r[1][0] >= nr - 1]
        matches = [(end[0] - start[0], node) for start, end, node in active]
        size = min(matches)[0] if matches else None
        for node in sorted({node for span, node in matches if span == size}) or [None]:
            groups[node].append(nr)
    return groups


def analyze(head, base=None, services=None):
    current = project_index(head, services)
    callers = trace(current)
    changes = []
    result = dict(
        apis=current.apis,
        nodes=current.nodes,
        warnings=current.warnings,
        stats=current.stats,
        changes=changes,
    )
    if base is None:
        return result
    old = project_index(base, services)
    former = trace(old)
    result.update(baseApis=old.apis, baseNodes=old.nodes)
    current.warnings.extend("基线 " + w for w in old.warnings)
    entries = {api["id"]: api for api in current.apis}
    for file in sorted(set(head) | set(base)):
        if head.get(file) == base.get(file):
            continue
        before = base.get(file, "").splitlines()
        after = head.get(file, "").splitlines()
        for tag, a, b, x, y in SequenceMatcher(
            None, before, after, autojunk=max(len(before), len(after)) > 4000
        ).get_opcodes():
            if tag == "equal":
                continue
            previous = regions(old, file, range(a + 1, b + 1))
            groups = regions(current, file, range(x + 1, y + 1)) if x != y else previous
            for node, lines in groups.items():
                ids = sorted((callers if x != y else former)[node])
                possible = [
                    key
                    for key in ids
                    if x != y
                    and not any(node in p["nodes"] and not p["uncertain"] for p in entries[key]["paths"])
                ]
                key = uid(file, tag, node, a, x)
                for api_id in ids:
                    if x != y:
                        entries[api_id]["changeIds"].append(key)
                changes.append(
                    dict(
                        id=key,
                        service=file.split("/", 1)[0] if services else None,
                        file=file,
                        nodeId=node,
                        apiIds=ids,
                        possibleApiIds=possible,
                        baseApiIds=sorted({i for n in previous for i in former[n]}),
                        lines=lines if x != y else [],
                        baseLines=lines if x == y else list(range(a + 1, b + 1)),
                        kind={"insert": "added", "delete": "deleted", "replace": "modified"}[tag],
                        reason="" if ids else "未找到可达入口，请人工核对字段、动态调用或非接口逻辑",
                    )
                )
    if len(changes) > 20000:
        from ..errors import CovhubError

        raise CovhubError("变更超过 20000 处，请缩小模块或基线范围")
    return result
