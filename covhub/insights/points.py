"""生成只接受真实可达的接口和变化配对。模型只能引用服务端编好的证据。"""

from io import BytesIO
from html import escape
import json
import re

from ..errors import CovhubError
from . import engines


def label(graph, key):
    node = graph["nodes"][key]
    return (node["service"] + " · " if node.get("service") else "") + node["label"]


def evidence(svc, scan, data, params):
    graph = data["graph"]
    items = []
    changes = {c["id"]: c for c in graph["changes"] if c["lines"]}
    for api in graph["apis"]:
        if api["id"] not in params["apiIds"]:
            continue
        for cid in dict.fromkeys(params["changeIds"]):
            change = changes.get(cid)
            if not change or api["id"] not in change["apiIds"]:
                continue
            routes = [p for p in api["paths"] if change["nodeId"] in p["nodes"]]
            path = min(
                routes, key=lambda p: (p["id"] != params.get("pathId"), p["uncertain"], len(p["nodes"]))
            )
            node = graph["nodes"][change["nodeId"]]
            body = data["head"][node["file"]]
            lo = max(node["start"], change["lines"][0] - 6)
            hi = min(node["end"], change["lines"][-1] + 6)
            code = "\n".join(f"{nr} {body[nr - 1]}" for nr in range(lo, hi + 1))
            alternatives = [
                dict(
                    path=[label(graph, n) for n in p["nodes"]],
                    condition=p["condition"],
                    uncertain=p["uncertain"],
                )
                for p in routes
                if p is not path
            ][:5]
            items.append(
                dict(
                    id=str(len(items)),
                    alternatives=alternatives,
                    apiId=api["id"],
                    changeId=cid,
                    pathId=path["id"],
                    api=api["method"] + " " + api["url"],
                    path=[label(graph, n) for n in path["nodes"]],
                    condition=path["condition"],
                    uncertain=path["uncertain"],
                    change=dict(
                        file=node["file"],
                        lines=change["lines"],
                        code=code,
                        coverage=[(l["nr"], l["unit"], l["runtime"]) for l in change["code"]],
                    ),
                )
            )
    packet = dict(
        service=svc["name"], services=graph.get("services", {}), head=scan.head, base=scan.base, items=items
    )
    engines._items(packet)
    if len(json.dumps(packet, ensure_ascii=False).encode()) > engines.MAX_EVIDENCE:
        raise CovhubError("证据过大，请减少所选接口和变更")
    return packet


def rules(packet):
    result = []
    for item in packet["items"]:
        change = item["change"]
        location = change["file"].split("/")[-1] + " L" + str(change["lines"][0])

        def point(category, scenario, expected, priority):
            result.append(
                dict(
                    itemId=item["id"],
                    priority=priority,
                    category=category,
                    title=f"{item['api']} · {scenario} · {location}",
                    precondition="准备能到达判断位置的请求"
                    if category == "边界"
                    else item["condition"][:1000] or "准备能到达变更方法的有效请求",
                    steps=[scenario, "请求 " + item["api"], "跟踪 " + " → ".join(item["path"])[:980]],
                    expected=[expected],
                    lines=change["lines"][:100],
                    needsConfirmation=[
                        "核对业务返回值和副作用",
                        *(["确认候选调用链实际可达"] if item["uncertain"] else []),
                    ],
                )
            )

        point("回归", "使用有效参数执行变更分支", "核对响应和业务状态，确认执行到 " + location, "P1")
        guard = re.search(r"\bif\s*\((.+?)\)\s*(?:\{|throw|return)", change["code"])
        if guard:
            condition = guard[1][:200]
            scenario = "分别使 " + condition + " 成立和不成立"
            expected = "两次请求分别进入对应分支，提前退出时核对后续写入是否被跳过"
            comparison = re.fullmatch(r"([\w.]+)\s*(>=|<=|>|<|==|!=)\s*(-?\d{1,16})[Ll]?", condition.strip())
            if comparison:
                variable, op, raw = comparison.groups()
                bound = int(raw)
                values = (bound - 1, bound, bound + 1)
                test = {
                    ">": int.__gt__,
                    ">=": int.__ge__,
                    "<": int.__lt__,
                    "<=": int.__le__,
                    "==": int.__eq__,
                    "!=": int.__ne__,
                }[op]
                scenario = f"将 {variable} 分别设为 {bound - 1}、{bound}、{bound + 1}"
                expected = "，".join(f"{n} 时条件" + ("成立" if test(n, bound) else "不成立") for n in values)
                expected += "。核对各分支的返回值和写入次数"
            point("边界", scenario, expected, "P0")
        if re.search(r"idempot|dedup|重复|setIfAbsent|unique", change["code"], re.I):
            point(
                "幂等",
                "使用相同业务标识连续提交两次",
                "核对两次返回及实际写入次数，避免重复产生业务结果",
                "P0",
            )
    return result


def verified(raw, packet, engine):
    by_id = {i["id"]: i for i in packet["items"]}
    for p in engines.validate_points(raw, packet):
        i = by_id[p.pop("itemId")]
        yield dict(
            **p, apiId=i["apiId"], changeId=i["changeId"], pathId=i["pathId"], engine=engine, comment=""
        )


def export(job, graph, points, fmt):
    apis = {a["id"]: a for a in graph["apis"]}
    changes = {c["id"]: c for c in graph["changes"]}
    rows = [
        [
            "目标版",
            "基线",
            "接口",
            "调用链",
            "文件",
            "行号",
            "优先级",
            "分类",
            "标题",
            "前置条件",
            "步骤",
            "预期",
            "待确认",
            "引擎",
            "评审",
            "备注",
        ]
    ]
    for p in points:
        if fmt == "xlsx" and p["status"] != "accepted":
            continue
        api = apis[p["apiId"]]
        path = next(v for v in api["paths"] if v["id"] == p["pathId"])
        rows.append(
            [
                job.head,
                job.base or "",
                (api.get("service", "") + " " + api["method"] + " " + api["url"]).strip(),
                " → ".join(label(graph, n) for n in path["nodes"]),
                changes[p["changeId"]]["file"],
                ", ".join(map(str, p["lines"])),
                p["priority"],
                p["category"],
                p["title"],
                p["precondition"],
                "\n".join(p["steps"]),
                "\n".join(p["expected"]),
                "\n".join(p["needsConfirmation"]),
                p["engine"],
                p["status"],
                p["comment"],
            ]
        )
    if fmt == "xlsx":
        from openpyxl import Workbook

        book = Workbook()
        sheet = book.active
        sheet.title = "已采纳用例"
        for row in rows:
            sheet.append(row)
            for cell in sheet[sheet.max_row]:
                cell.data_type = "s"
        sheet.freeze_panes = "A2"
        stream = BytesIO()
        book.save(stream)
        return stream.getvalue()
    if fmt == "html":
        return (
            '<meta charset="utf-8"><title>测试点评审</title><table border="1">'
            + "".join(
                "<tr>" + "".join("<td>" + escape(c).replace("\n", "<br>") + "</td>" for c in row) + "</tr>"
                for row in rows
            )
            + "</table>"
        )
    return "\n".join(
        "| " + " | ".join(escape(c).replace("|", "&#124;").replace("\n", "<br>") for c in row) + " |"
        for row in [rows[0], ["---"] * len(rows[0]), *rows[1:]]
    )
