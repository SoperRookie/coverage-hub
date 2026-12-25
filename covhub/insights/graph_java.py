"""Java 源码索引。只读 AST，不加载目标应用的类或运行构建脚本。

先收集类型、签名和 Spring 映射，再按接收者类型解析调用。一个调用点可以有
多个候选，此时每一条边都标为可能，不能悄悄选中遍历碰到的第一个实现。
"""

from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import product
import re

from tree_sitter import Language, Node, Parser
import tree_sitter_java


_TYPES = {"class_declaration", "interface_declaration", "record_declaration", "enum_declaration"}
_HTTP = {
    "GetMapping": "GET",
    "PostMapping": "POST",
    "PatchMapping": "PATCH",
    "PutMapping": "PUT",
    "DeleteMapping": "DELETE",
    "RequestMapping": "ANY",
}
_SQL = {
    "Insert",
    "Select",
    "Update",
    "Delete",
    "InsertProvider",
    "SelectProvider",
    "UpdateProvider",
    "DeleteProvider",
}


def uid(*parts):
    return sha256(repr(parts).encode()).hexdigest()[:20]


def _text(n):
    return n.text.decode("utf-8") if n else ""


def _get(n, key):
    return n.child_by_field_name(key) if n else None


def _name(n):
    return _text(_get(n, "name"))


def _type(n):
    # 保留包名用于区分同名类，泛型实参不参与重载。
    return _text(n).split("<", 1)[0].strip()


def _children(n):
    return [c for c in n.named_children if not c.is_extra] if n else []


def _first(n, kind):
    return next((c for c in _children(n) if c.type == kind), None)


def _walk(root):
    pending = [root] if root else []
    while pending:
        node = pending.pop()
        if node.type in _TYPES or node.type == "class_body":
            continue  # 局部类与匿名类的方法不应当作外层方法直接调用
        yield node
        pending.extend(reversed(_children(node)))


def _annotations(n):
    out = {}
    for ann in _children(_first(n, "modifiers")):
        if ann.type not in ("annotation", "marker_annotation"):
            continue
        attrs = {}
        for pair in _children(_get(ann, "arguments")):
            key = _text(_get(pair, "key")) or "value"
            val = _get(pair, "value") or pair
            values = _children(val) if val.type == "element_value_array_initializer" else [val]
            attrs[key] = [_text(v).strip('"') for v in values]
        out[_name(ann).split(".")[-1]] = attrs
    return out


def _mapping(anns):
    for name, attrs in anns.items():
        if name in _HTTP:
            urls = attrs.get("path") or attrs.get("value") or [""]
            verbs = [s.split(".")[-1] for s in attrs.get("method", [])] or [_HTTP[name]]
            condition = ", ".join(
                k + "=" + "|".join(v)
                for k, v in attrs.items()
                if k in ("params", "headers", "consumes", "produces")
            )
            return urls, verbs, condition
    return None


def _parameters(n):
    params = {}
    for p in _children(_get(n, "parameters")):
        if p.type == "formal_parameter":
            params[_name(p)] = _type(_get(p, "type"))
        elif p.type == "spread_parameter":
            var = _first(p, "variable_declarator")
            params[_name(var)] = _type(p.named_children[0]) + "..."
    return params


def _variables(n):
    t = _type(_get(n, "type"))
    for decl in _children(n):
        if decl.type == "variable_declarator":
            concrete = _type(_get(_get(decl, "value"), "type"))
            yield _name(decl), concrete or t


@dataclass(eq=False)
class _Class:
    file: str
    package: str
    imports: dict
    name: str
    anns: dict
    parents: list
    fields: dict = field(default_factory=dict)
    members: list = field(default_factory=list)
    methods: dict = field(default_factory=lambda: defaultdict(list))
    bases: list = field(default_factory=list)
    impls: list = field(default_factory=list)


@dataclass
class _Method:
    owner: _Class
    tree: Node
    name: str
    params: dict
    anns: dict
    id: str


@dataclass
class Edge:
    target: str
    line: int
    condition: str = ""
    possible: bool = False


def _abrupt(node):
    if node and node.type == "block":
        node = next(reversed(_children(node)), None)
    return node and node.type in ("return_statement", "throw_statement")


def _condition(node):
    """保留调用所在分支和前置 return/throw 守卫。仅记录语法条件，不推导表达式真假。"""
    conditions = []
    while node.parent and node.parent.type not in ("method_declaration", "constructor_declaration"):
        parent = node.parent
        if parent.type in ("if_statement", "ternary_expression"):
            if node == _get(parent, "consequence"):
                conditions.append(_text(_get(parent, "condition")))
            elif node == _get(parent, "alternative"):
                conditions.append("!" + _text(_get(parent, "condition")))
        elif parent.type == "block":
            prev = node.prev_named_sibling
            while prev:
                if (
                    prev.type == "if_statement"
                    and not _get(prev, "alternative")
                    and _abrupt(_get(prev, "consequence"))
                ):
                    conditions.append("!" + _text(_get(prev, "condition")))
                prev = prev.prev_named_sibling
        elif parent.type == "catch_clause":
            conditions.append("catch " + _text(_first(parent, "catch_formal_parameter")))
        elif parent.type in ("switch_block_statement_group", "switch_rule"):
            conditions.append(_text(_first(parent, "switch_label")))
        node = parent
    return " && ".join(" ".join(s.split()) for s in reversed(conditions))[:300]


def _resource(receiver, typ, method):
    """只标注边界，不从相同 topic、表或 key 推断调用关系。"""
    value = (typ + " " + receiver).lower()
    if "redis" in value:
        return "redis"
    if any(
        token in value for token in ("kafka", "rabbit", "rocketmq", "mqtemplate", "mqproducer", "jmstemplate")
    ):
        return "mq"
    if any(token in value for token in ("resttemplate", "webclient", "httpclient", "feign", "restclient")):
        return "http"
    if any(token in value for token in ("jdbc", "sqlsession", "repository", "entitymanager", "jpatemplate")):
        return "sql"
    if re.match(r"(select|insert|update|delete|find|save|count|query)", method) and "mapper" in value:
        return "sql"
    return None


class Index:
    def __init__(self, files):
        self.classes = defaultdict(list)
        self.nodes = {}
        self.edges = defaultdict(list)
        self.regions = defaultdict(list)
        self.apis = []
        self.warnings = []
        self.stats = {"calls": 0, "resolved": 0}
        parser = Parser(Language(tree_sitter_java.language()))
        for path, text in sorted(files.items()):
            if not path.lower().endswith(".java"):
                continue
            tree = parser.parse(text.encode()).root_node
            if tree.has_error:
                self.warnings.append(f"{path} 含 Java 语法错误，扫描结果可能不完整")
            imports, package = {}, ""
            for n in _children(tree):
                if n.type == "package_declaration":
                    package = _text(n.named_children[-1])
                elif n.type == "import_declaration":
                    imported = _text(n.named_children[-1])
                    imports[imported.split(".")[-1]] = imported
                elif n.type in _TYPES:
                    self._add_class(n, path, package, imports)

        classes = [c for group in self.classes.values() for c in group]
        for c in classes:
            pending = list(c.parents)
            while pending:
                parent = pending.pop()
                for base in self._types(c, parent):
                    if base is not c and base not in c.bases:
                        c.bases.append(base)
                        base.impls.append(c)
                        pending.extend(base.parents)
        for c in classes:
            for methods in c.methods.values():
                for method in methods:
                    self._entry(method)
                    self._calls(method)
        # 不让跨版本 diff 同时持有两版 AST。
        self.classes.clear()

    def _types(self, c, name):
        name = name.removesuffix("[]")
        qualified = c.imports.get(name, name)
        options = self.classes.get(qualified.split(".")[-1], [])
        if "." in qualified:
            return [o for o in options if f"{o.package}.{o.name}" == qualified]
        return [o for o in options if o.package == c.package] or options

    def _node(self, c, tree, label, kind, key, region=False):
        node_id = uid(c.file, c.package, c.name, key)
        self.nodes[node_id] = dict(
            id=node_id,
            label=label,
            kind=kind,
            file=c.file,
            start=tree.start_point.row + 1,
            end=tree.end_point.row + 1,
        )
        if region:
            self.regions[c.file].append((tuple(tree.start_point), tuple(tree.end_point), node_id))
        return node_id

    def _add_class(self, tree, file, package, imports):
        parents = []
        for clause in _children(tree):
            if clause.type == "superclass":
                parents.extend(_type(t) for t in _children(clause))
            elif clause.type in ("super_interfaces", "extends_interfaces"):
                parents.extend(_type(t) for t in _children(_first(clause, "type_list")))
        c = _Class(file, package, imports, _name(tree), _annotations(tree), parents)
        self.classes[c.name].append(c)
        body = _get(tree, "body")
        members = _children(body) + _children(_get(tree, "parameters"))
        for n in members:
            if n.type in _TYPES:
                self._add_class(n, file, f"{package}.{c.name}", imports)
            elif n.type in ("field_declaration", "constant_declaration", "formal_parameter"):
                variables = (
                    dict(_variables(n))
                    if n.type != "formal_parameter"
                    else {_name(n): _type(_get(n, "type"))}
                )
                c.fields.update(variables)
                if variables:
                    label = c.name + "." + ",".join(variables)
                    c.members.append(self._node(c, n, label, "field", label, True))
            elif n.type in ("method_declaration", "constructor_declaration"):
                params, name, anns = _parameters(n), _name(n), _annotations(n)
                label = f"{c.name}.{name}({', '.join(params.values())})"
                kind = "method"
                if "FeignClient" in c.anns:
                    kind = "http"
                elif _SQL.intersection(anns) or ("Mapper" in c.anns and not _get(n, "body")):
                    kind = "sql"
                node_id = self._node(c, n, label, kind, label, True)
                if "FeignClient" in c.anns and _mapping(anns):
                    client = c.anns["FeignClient"]
                    host = (client.get("name") or client.get("value") or client.get("serviceId") or [""])[0]
                    if client.get("url"):
                        from urllib.parse import urlsplit

                        try:
                            host = urlsplit(client["url"][0]).hostname or ""
                        except ValueError:
                            host = ""
                    urls, verbs, _ = _mapping(anns)
                    roots = client.get("path") or (_mapping(c.anns) or ([""],))[0]
                    self.nodes[node_id]["remote"] = [
                        dict(
                            host=host,
                            method=verb,
                            url="/" + "/".join(t.strip("/") for t in (root, u) if t.strip("/")),
                        )
                        for root, u, verb in product(roots, urls, verbs)
                    ]
                c.methods[name].append(_Method(c, n, name, params, anns, node_id))
        # 类级路由、注解变化会影响同类的所有方法。
        modifiers = _first(tree, "modifiers")
        if modifiers:
            for methods in c.methods.values():
                for m in methods:
                    self.regions[file].append(
                        (tuple(modifiers.start_point), tuple(modifiers.end_point), m.id)
                    )

    def _entry(self, m):
        c = m.owner
        if "FeignClient" in c.anns or (
            "Controller" not in c.anns
            and "RestController" not in c.anns
            and not c.name.endswith("Controller")
        ):
            return
        if not _get(m.tree, "body") and c.impls:
            return
        mapping, prefix = _mapping(m.anns), _mapping(c.anns)
        for base in c.bases:
            prefix = prefix or _mapping(base.anns)
            for bm in base.methods.get(m.name, []):
                if tuple(m.params.values()) == tuple(bm.params.values()):
                    mapping = mapping or _mapping(bm.anns)
        if not mapping:
            return
        paths, verbs, condition = mapping
        roots, root_verbs, root_condition = prefix or ([""], ["ANY"], "")
        if verbs == ["ANY"]:
            verbs = root_verbs
        condition = ", ".join(filter(None, (root_condition, condition)))
        title = m.anns.get("Operation", {}).get("summary") or m.anns.get("ApiOperation", {}).get("value")
        for root, path, verb in product(dict.fromkeys(roots), dict.fromkeys(paths), dict.fromkeys(verbs)):
            url = "/" + "/".join(x.strip("/") for x in (root, path) if x.strip("/"))
            handler = c.name + "." + m.name
            self.apis.append(
                dict(
                    id=uid(verb, url, m.id, condition),
                    method=verb,
                    url=url,
                    title=title[0] if title else m.name,
                    handler=handler,
                    entry=m.id,
                    mapping=condition,
                    changeIds=[],
                )
            )
            if re.match(r"^[A-Z_][A-Z0-9_.]+$", path) or "\u0024{" in url:
                self.warnings.append(f"{handler} 的路径包含未展开的常量或占位符")
        for typ in m.params.values():
            for dto in self._types(c, typ):
                for member in dto.members:
                    self.edges[m.id].append(Edge(member, self.nodes[m.id]["start"], "请求参数字段引用", True))

    def _expr_type(self, n, variables):
        if not n:
            return ""
        if n.type == "identifier":
            return variables.get(_text(n), _text(n) if _text(n)[:1].isupper() else "")
        if n.type in ("cast_expression", "object_creation_expression"):
            return _type(_get(n, "type"))
        if n.type == "field_access":
            return variables.get(_text(_get(n, "field")), "")
        if n.type.endswith("_integer_literal"):
            return "long" if _text(n).lower().endswith("l") else "int"
        return {
            "string_literal": "String",
            "true": "boolean",
            "false": "boolean",
            "character_literal": "char",
            "decimal_floating_point_literal": "double",
        }.get(n.type, "")

    def _resolve(self, c, typ, name, arg_types):
        matches = {}
        for target in self._types(c, typ):
            methods = []
            for owner in [target, *target.impls]:
                methods.extend(owner.methods.get(name, []))
            if not methods:
                for parent in target.bases:
                    methods.extend(parent.methods.get(name, []))
            by_arity = [
                m
                for m in methods
                if len(m.params) == len(arg_types)
                or (
                    list(m.params.values())[-1:]
                    and list(m.params.values())[-1].endswith("...")
                    and len(arg_types) >= len(m.params) - 1
                )
            ]
            typed = [
                m
                for m in by_arity
                if all(
                    not hint or hint == param or hint == param.split(".")[-1]
                    for hint, param in zip(arg_types, m.params.values())
                )
            ]
            candidates = typed or by_arity
            concrete = [m for m in candidates if _get(m.tree, "body")]
            for m in concrete or candidates:
                matches[m.id] = m
        return list(matches.values())

    def _calls(self, m):
        body, c = _get(m.tree, "body"), m.owner
        variables = {**c.fields, **m.params}
        for item in _walk(body):
            if item.type == "local_variable_declaration":
                variables.update(_variables(item))
                continue
            if item.type == "throw_statement" or (
                item.type == "return_statement"
                and item.parent
                and (item.parent != body or item.prev_named_sibling)
            ):
                if item.type == "return_statement" and _first(item, "method_invocation"):
                    continue
                condition = _condition(item)
                if item.type == "throw_statement" or condition:
                    exc = _first(item, "object_creation_expression")
                    kind = "throw" if item.type == "throw_statement" else "return"
                    label = "抛出 " + (_type(_get(exc, "type")) or "异常") if kind == "throw" else "返回"
                    target = self._node(c, item, label, kind, (m.id, item.start_byte))
                    self.edges[m.id].append(Edge(target, item.start_point.row + 1, condition))
                continue
            if item.type != "method_invocation":
                continue
            receiver, name = _get(item, "object"), _name(item)
            obj = _text(receiver)
            typ = self._expr_type(receiver, variables) if obj and obj != "this" else c.name
            args = _children(_get(item, "arguments"))
            candidates = self._resolve(c, typ, name, [self._expr_type(n, variables) for n in args])
            if not candidates and (
                obj
                in (
                    "log",
                    "logger",
                    "System.out",
                    "System.err",
                    "Objects",
                    "String",
                    "Math",
                    "List",
                    "Map",
                    "Collections",
                    "Arrays",
                )
                or typ in ("String", "List", "Map", "Set", "BigDecimal", "Optional")
            ):
                continue
            self.stats["calls"] += 1
            condition, line = _condition(item), item.start_point.row + 1
            if candidates:
                possible = len(candidates) > 1
                for target in candidates:
                    self.edges[m.id].append(Edge(target.id, line, condition, possible))
                if not possible:
                    self.stats["resolved"] += 1
                continue
            kind = _resource(obj, typ, name) or "unresolved"
            label = (obj[:70] + "." if obj else "") + name
            if kind == "mq" and args and args[0].type == "string_literal":
                label += " · " + _text(args[0]).strip('"')[:60]
            target = self._node(c, item, label, kind, (m.id, item.start_byte))
            if args and args[0].type == "string_literal":
                from .project import rest_target

                remote = rest_target(typ, name, _text(args[0]))
                if remote:
                    self.nodes[target].update(kind="http", remote=remote)
            self.edges[m.id].append(Edge(target, line, condition, True))
