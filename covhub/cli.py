"""命令行入口。

这里只做三件事：解析参数、调 ops、打印。die() 只允许在这个模块出现 ——
库函数抛 CovhubError，由 main() 统一翻成退出码。
"""

import argparse
import json
import os
import sys

from . import __version__, ops
from .config import (CONFIG_CANDIDATES, CONFIG_TEMPLATE_JSON, CONFIG_TEMPLATE_YAML,
                     SERVICE_TEMPLATE_YAML, config_format, describe_database_url, load_config,
                     parse_yaml, resolve_config_path, resolve_database_url)
from .db import migrate
from .errors import CovhubError
from .logbuf import log
from .runtime import load_runtime
from .watch import watch_loop


def die(msg, code=1):
    print("[covhub] %s" % msg, file=sys.stderr)
    sys.exit(code)


def cmd_diagnose(cfg, args):
    r = ops.diagnose(cfg, args.service, args.version)

    # 给流水线用：--json 出结构化结果，省得去解析给人看的排版
    if getattr(args, "json", False):
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return

    print("服务        %s%s" % (r["service"], ("  版本 " + r["version"]) if r["version"] else ""))
    print("exec        %d 个快照 · %d 个类" % (r["execFiles"], r["execClasses"]))
    for s in r["sessions"]:
        print('            会话 "%s"  启动于 %s' % (s["id"], s["start"]))
    print("classfiles  %s" % (" ".join(r["classfiles"]) or "(未配置)"))
    print("            %d 个类" % r["classFileClasses"])
    print()
    if r["matchRate"] is not None:
        print("指纹匹配    %d / %d  (%.1f%%)" % (r["matched"], r["execClasses"], r["matchRate"]))
    print("判定        %s" % r["verdict"])
    if r["missingSamples"]:
        print()
        print("exec 里有、classfiles 里找不到的类（样例）：")
        for name in r["missingSamples"]:
            print("            %s" % name)
    if r["breaks"]:
        print()
        print("断代记录（最近 %d 条）：" % len(r["breaks"]))
        for b in r["breaks"]:
            if b.get("sealedAs"):
                print("            %s  %s → %s  已结算为 %s"
                      % (b["at"], b.get("from", "?"), b.get("to", "?"), b["sealedAs"]))
            else:
                print("            %s  在线实例跑着两份不同的 class（%d 个实例），未结算"
                      % (b["at"], b.get("instances", 0)))



def cmd_agent_opts(cfg, args):
    print(ops.agent_opts(cfg, args.service))


def cmd_status(cfg, args):
    print("%-22s %-8s %-9s %-9s %-10s %s" % ("服务", "连通", "指令%", "分支%", "版本", "最后更新"))
    print("-" * 78)
    for row in ops.status(cfg, args.service):
        latest = row["latest"] or {}
        # push 服务把在线实例数一并显示出来，"连通" 对它来说是「有几个连着」
        if row.get("channel") == "push":
            if row.get("unknown"):
                conn = "?"
            else:
                conn = ("ok(%d)" % len(row["instances"])) if row["online"] else "--"
        else:
            conn = "ok" if row["online"] else "--"
        print("%-22s %-8s %-9s %-9s %-10s %s" % (
            row["name"],
            conn,
            ("%.1f" % latest["instruction"]) if latest else "-",
            ("%.1f" % latest["branch"]) if latest else "-",
            row["version"] or "-",
            latest.get("at", "从未采集"),
        ))


def cmd_dump(cfg, args):
    ops.dump(cfg, args.service)


def cmd_predeploy(cfg, args):
    ops.predeploy(cfg, args.service, version=args.version, allow_missing=args.allow_missing)


def cmd_report(cfg, args):
    ops.report(cfg, args.service)


def cmd_retarget(cfg, args):
    ops.retarget(cfg, args.service, version=args.version,
                 classfiles=args.classfiles, sourcefiles=args.sourcefiles)


def cmd_watch(cfg, args):
    interval = args.interval or cfg.get("watch", {}).get("intervalSeconds", 300)
    log("守护进程启动，每 %d 秒轮询 %d 个目标（Ctrl+C 退出）"
        % (interval, len(cfg["services"])))
    watch_loop(args.config, interval)


def cmd_init(cfg_path, args):
    if os.path.exists(cfg_path):
        die("%s 已存在，不覆盖" % cfg_path)
    if config_format(cfg_path) == "yaml":
        with open(cfg_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(CONFIG_TEMPLATE_YAML)
    else:
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(CONFIG_TEMPLATE_JSON, f, ensure_ascii=False, indent=2)
    print("已生成配置模板 %s，按需修改后即可使用。" % cfg_path)
    print("服务配置在数据库里：covhub service add <name> ... 登记，或 covhub import 导入旧的 targets.yaml。")


# ---- 服务配置 ----

SERVICE_FLAGS = (
    # (命令行参数, 字段名, 是否列表)
    ("--project", "project", False),
    ("--version", "version", False), ("--channel", "channel", False),
    ("--address", "address", False), ("--port", "port", False),
    ("--bind-address", "bindAddress", False), ("--includes", "includes", True),
    ("--excludes", "excludes", True), ("--class-dump-dir", "classDumpDir", False),
    ("--classfiles", "classfiles", True), ("--sourcefiles", "sourcefiles", True),
    ("--report-excludes", "reportExcludes", True),
    ("--source-encoding", "sourceEncoding", False), ("--dump-retry", "dumpRetry", False),
)


def _add_service_flags(p):
    for flag, field, is_list in SERVICE_FLAGS:
        if is_list:
            p.add_argument(flag, nargs="+", dest=field, metavar="X", help="%s（可多个）" % field)
        elif field in ("port", "dumpRetry"):
            p.add_argument(flag, type=int, dest=field)
        else:
            p.add_argument(flag, dest=field)
    p.add_argument("--from-file", metavar="FILE",
                   help="从 YAML / JSON 文件读取整条配置（命令行参数覆盖文件里的同名字段）")


def _service_fields(args, cfg):
    fields = {}
    if args.from_file:
        with open(args.from_file, encoding="utf-8") as f:
            text = f.read()
        data = parse_yaml(text, args.from_file) if config_format(args.from_file) == "yaml" \
            else json.loads(text)
        if not isinstance(data, dict):
            die("%s 的顶层必须是一个对象" % args.from_file)
        fields.update(data)
    for _flag, field, _is_list in SERVICE_FLAGS:
        value = getattr(args, field, None)
        if value is not None:
            fields[field] = value
    # 相对路径存原文、相对配置文件目录解析；在别的目录里敲命令的人容易以为
    # 是相对当前目录，提示一句
    for key in ("classfiles", "sourcefiles"):
        for path in fields.get(key) or []:
            if not os.path.isabs(path):
                log("  %s 里的相对路径 %s 将相对 %s 解析" % (key, path, cfg["baseDir"]))
    return fields


def _print_service(row):
    print(json.dumps(row, ensure_ascii=False, indent=2))


def cmd_service(cfg, args):
    if args.action == "list":
        rows = ops.service_list(cfg, project=args.project)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            return
        print("%-22s %-14s %-6s %-22s %-10s %s" % ("服务", "项目", "通道", "端点", "版本", "classfiles"))
        print("-" * 100)
        for r in rows:
            endpoint = "%s:%s" % (r.get("address", "-"), r.get("port", "-")) \
                if r.get("channel", "pull") == "pull" else "-"
            print("%-22s %-14s %-6s %-22s %-10s %s" % (
                r["name"], r.get("project") or "-", r.get("channel", "pull"), endpoint,
                r.get("version") or "-", ", ".join(r.get("classfiles") or []) or "-"))
        return
    if args.action == "show":
        return _print_service(ops.service_get(cfg, args.name))
    if args.action == "add":
        fields = _service_fields(args, cfg)
        fields["name"] = args.name
        return _print_service(ops.service_add(cfg, fields))
    if args.action == "update":
        fields = _service_fields(args, cfg)
        if args.no_project:
            fields["project"] = None
        return _print_service(ops.service_update(cfg, args.name, fields))
    if args.action == "remove":
        if not args.yes:
            die("删除服务配置需要加 --yes 确认（data/%s/ 里的采集数据不会被删）" % args.name)
        return ops.service_remove(cfg, args.name)
    if args.action == "template":
        print(SERVICE_TEMPLATE_YAML, end="")


def cmd_project(cfg, args):
    if args.action == "list":
        rows = ops.project_list(cfg)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            return
        print("%-20s %-24s %-6s %s" % ("项目", "标题", "服务数", "服务"))
        print("-" * 90)
        for r in rows:
            print("%-20s %-24s %-6d %s" % (r["name"], r.get("title") or "-",
                                          len(r["services"]), ", ".join(r["services"]) or "-"))
        return
    if args.action == "show":
        return _print_service(ops.project_get(cfg, args.name))
    if args.action == "add":
        return _print_service(ops.project_add(cfg, {
            "name": args.name, "title": args.title, "description": args.description}))
    if args.action == "update":
        fields = {k: v for k, v in (("title", args.title), ("description", args.description))
                  if v is not None}
        return _print_service(ops.project_update(cfg, args.name, fields))
    if args.action == "remove":
        if not args.yes:
            die("删除项目需要加 --yes 确认（项目下的服务会变成未分组，不会被删）")
        return ops.project_remove(cfg, args.name)


def cmd_unit_coverage(cfg, args):
    out = ops.unit_coverage(cfg, args.service, args.version, args.xml, group=args.group)
    _print_service(out)


def cmd_diff(cfg, args):
    if args.from_sources:
        if args.file:
            die("--from-sources 不接 diff 文件：hub 自己比对已上传的源码")
        _print_service(ops.diff_from_sources(cfg, args.service, args.version, args.base))
        return
    if not args.file:
        die("要么给 diff 文件（配 --base <commit>），要么 --from-sources 让 hub 比对源码")
    if not args.base:
        die("上传 git diff 需要 --base <基线的 commit / tag>")
    with open(args.file, encoding="utf-8", errors="replace") as f:
        text = f.read()
    _print_service(ops.push_diff(cfg, args.service, args.version, args.base, text, head=args.head))


def cmd_upload_sources(cfg, args):
    _print_service(ops.upload_sources(cfg, args.service, args.version, args.src,
                                      diff="skip" if args.no_diff else "auto", base=args.base))


def cmd_recompute(cfg, args):
    _print_service(ops.recompute_incremental(cfg, args.service, args.version))


def cmd_import(cfg, args):
    ops.import_legacy(cfg, args.source or cfg["configPath"],
                      dry_run=args.dry_run, overwrite=args.overwrite)


def cmd_export(cfg, args):
    data = ops.export_config(cfg)
    if args.json or (args.out and config_format(args.out) == "json"):
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    else:
        import yaml
        # 不排序键，name 在最前面才好读；PyYAML 会给 "1.4" 这种版本串自动加引号
        text = "# covhub export：项目与服务配置，用 covhub import 本文件 导进另一个库。\n" + \
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        log("已导出 %d 个项目、%d 个服务到 %s" % (len(data["projects"]), len(data["services"]), args.out))
    else:
        print(text, end="")


def cmd_serve(cfg, args):
    from .api.app import serve
    from .config import override_watch_interval
    port = args.port or (cfg.get("serve") or {}).get("port", 8900)
    override_watch_interval(args.interval)      # agent-opts 的 idle 要和实际轮询间隔一致
    serve(args.config, port, with_watch=args.with_watch, interval=args.interval)


def cmd_openapi(cfg, args):
    """把 FastAPI 生成的 OpenAPI 描述导出成文件（docs/openapi.json 就是这么来的）。"""
    from .api.app import create_app
    spec = create_app(args.config).openapi()
    text = json.dumps(spec, ensure_ascii=False, indent=2) + "\n"
    if args.check:
        try:
            with open(args.out, encoding="utf-8") as f:
                current = f.read()
        except OSError:
            current = None
        if current != text:
            die("%s 与当前接口定义不一致，重新导出：covhub openapi --out %s" % (args.out, args.out))
        print("%s 是最新的" % args.out)
        return
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print("已导出 %s（%d 条路径）" % (args.out, len(spec.get("paths", {}))))


def cmd_db(cfg, args):
    url = resolve_database_url(cfg)
    if args.action == "upgrade":
        migrate.upgrade(url, args.revision)
        print("数据库结构已升到 %s（%s）" % (migrate.current(url), describe_database_url(url)))
    elif args.action == "current":
        print("当前 %s，最新 %s（%s）" % (migrate.current(url) or "空库", migrate.head(),
                                       describe_database_url(url)))
    elif args.action == "revision":
        migrate.revision(url, args.message, autogenerate=not args.empty)


def main():
    parser = argparse.ArgumentParser(
        prog="covhub", description="通用 JaCoCo 运行期覆盖率采集与看板")
    parser.add_argument("-c", "--config",
                        help="配置文件路径，缺省按 %s 顺序探测"
                             % " / ".join(CONFIG_CANDIDATES))
    parser.add_argument("-V", "--version", action="version",
                        version="covhub %s" % __version__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="生成配置模板")
    p.add_argument("--json", action="store_true",
                   help="生成 covhub.json（默认生成 YAML，YAML 需要 PyYAML）")

    p = sub.add_parser("agent-opts", help="打印启动时应注入的 -javaagent 参数（push 通道可能是空格隔开的两个）")
    p.add_argument("service")

    p = sub.add_parser("status", help="查看目标连通性与最新覆盖率")
    p.add_argument("service", nargs="?")

    p = sub.add_parser("dump", help="拉一次快照并出报告（累加）")
    p.add_argument("service")

    p = sub.add_parser("predeploy", help="发版/重启前结算并归档（dump --reset）")
    p.add_argument("service")
    p.add_argument("--version", help="版本标识，缺省取配置里的 version")
    p.add_argument("--allow-missing", action="store_true",
                   help="目标已离线时不报错退出（谨慎：意味着这段数据已丢失）")

    p = sub.add_parser("report", help="用已有 exec 重新出报告")
    p.add_argument("service")

    p = sub.add_parser("diagnose", help="诊断 exec 与 class 产物是否对得上")
    p.add_argument("service")
    p.add_argument("--version", help="诊断某个已归档版本，缺省诊断当前周期")
    p.add_argument("--json", action="store_true", help="输出 JSON，供流水线判断")

    p = sub.add_parser("retarget", help="发版后更新服务的 version / classfiles")
    p.add_argument("service")
    p.add_argument("--version", help="新版本标识")
    p.add_argument("--classfiles", nargs="+", help="新版本 class 产物路径，可多个")
    p.add_argument("--sourcefiles", nargs="+", help="新版本源码路径，可多个")

    p = sub.add_parser("service", help="服务配置的增删改查（存数据库）")
    sp = p.add_subparsers(dest="action", required=True)
    q = sp.add_parser("list", help="列出全部服务")
    q.add_argument("--json", action="store_true")
    q.add_argument("--project", help="只列某个项目下的服务")
    q = sp.add_parser("show", help="查看一条服务的完整配置")
    q.add_argument("name")
    q = sp.add_parser("add", help="登记一条服务")
    q.add_argument("name")
    _add_service_flags(q)
    q = sp.add_parser("update", help="修改服务的若干字段")
    q.add_argument("name")
    _add_service_flags(q)
    q.add_argument("--no-project", action="store_true", help="从项目里解绑")
    q = sp.add_parser("remove", help="删除服务配置（不删采集数据）")
    q.add_argument("name")
    q.add_argument("--yes", action="store_true")
    sp.add_parser("template", help="打印 --from-file 用的 YAML 模板")

    p = sub.add_parser("unit-coverage", help="收一份构建流水线产出的单测 jacoco.xml")
    p.add_argument("service")
    p.add_argument("version", nargs="?", help="版本标识，缺省取服务当前 version")
    p.add_argument("xml", help="jacoco.xml 路径（jacoco-aggregate 的也行）")
    p.add_argument("--group", help="聚合报告里只取这个模块（<group name=artifactId>）")

    p = sub.add_parser("diff", help="某版本的 diff（新增代码覆盖率的依据）：hub 比对两版源码生成，或收流水线的 git diff")
    p.add_argument("service")
    # version 不能像 unit-coverage 那样可选：后面的 file 也是可选位置参数，省掉 version 时
    # argparse 会把文件名当版本、再报「没给 diff 文件」
    p.add_argument("version", help="版本标识（和 upload-sources / predeploy 用的一致）")
    p.add_argument("file", nargs="?", help="git diff 输出文件（--from-sources 时不给）")
    p.add_argument("--from-sources", action="store_true",
                   help="由 hub 比对该版本与基线版本经 upload-sources 传上来的源码生成，不需要 diff 文件")
    p.add_argument("--base", help="基线：上传 git diff 时是上一版的 commit / tag；--from-sources 时是基线的版本标识，"
                                  "缺省自动定（服务当前 version → 最近结算的版本 → 最近上传过源码的版本）")
    p.add_argument("--head", help="本次的 commit（上传 git diff 时）")

    p = sub.add_parser("upload-sources", help="收一份某版本的源码（报告下钻到行、新增代码看源码），并顺带生成这一版的 diff")
    p.add_argument("service")
    p.add_argument("version", nargs="?", help="版本标识，缺省取服务当前 version")
    p.add_argument("src", help="源码压缩包（tar.gz / zip），或一个源码目录（如 hub 上 checkout 的仓库）")
    p.add_argument("--base", help="生成 diff 时的基线版本标识，缺省自动定")
    p.add_argument("--no-diff", action="store_true", help="只存源码，不生成 diff")

    p = sub.add_parser("recompute", help="按已有 diff 重算某版本的新增代码覆盖")
    p.add_argument("service")
    p.add_argument("--version")

    p = sub.add_parser("project", help="项目的增删改查（服务的分组）")
    sp = p.add_subparsers(dest="action", required=True)
    q = sp.add_parser("list", help="列出全部项目")
    q.add_argument("--json", action="store_true")
    q = sp.add_parser("show", help="查看一个项目")
    q.add_argument("name")
    q = sp.add_parser("add", help="创建项目")
    q.add_argument("name")
    q.add_argument("--title")
    q.add_argument("--description")
    q = sp.add_parser("update", help="修改项目的标题 / 描述")
    q.add_argument("name")
    q.add_argument("--title")
    q.add_argument("--description")
    q = sp.add_parser("remove", help="删除项目（服务变成未分组）")
    q.add_argument("name")
    q.add_argument("--yes", action="store_true")

    p = sub.add_parser("import", help="把配置文件里的 projects / services 导入数据库（旧 targets.yaml 或 export 的输出）")
    p.add_argument("source", nargs="?", help="配置文件路径，缺省用 -c 指向的那个")
    p.add_argument("--dry-run", action="store_true", help="只报告会做什么，不写库")
    p.add_argument("--overwrite", action="store_true", help="同名项目 / 服务已存在时覆盖")

    p = sub.add_parser("export", help="把库里的项目与服务配置导出成 import 能吃的文件（换库、备份用）")
    p.add_argument("--out", metavar="FILE", help="写到文件（按扩展名选 YAML / JSON），不给则打到 stdout")
    p.add_argument("--json", action="store_true", help="输出 JSON 而不是 YAML")

    p = sub.add_parser("db", help="数据库结构维护")
    sp = p.add_subparsers(dest="action", required=True)
    q = sp.add_parser("upgrade", help="升级表结构到指定版本（默认最新）")
    q.add_argument("revision", nargs="?", default="head")
    sp.add_parser("current", help="查看当前表结构版本")
    q = sp.add_parser("revision", help="（开发用）生成一份迁移脚本")
    q.add_argument("-m", "--message", required=True)
    q.add_argument("--empty", action="store_true", help="不自动比对模型，生成空脚本")

    p = sub.add_parser("openapi", help="导出接口的 OpenAPI 描述")
    p.add_argument("--out", default="docs/openapi.json")
    p.add_argument("--check", action="store_true", help="只比对文件是否最新，不一致则非零退出")

    p = sub.add_parser("watch", help="守护进程：定时轮询全部目标")
    p.add_argument("--interval", type=int, help="间隔秒数")

    p = sub.add_parser("serve", help="起 HTTP 服务：看板 + 远程控制 API")
    p.add_argument("--port", type=int)
    p.add_argument("--with-watch", action="store_true",
                   help="同一进程内跑采集轮询，整套方案只需要这一个服务端")
    p.add_argument("--interval", type=int, help="--with-watch 的轮询间隔秒数")

    args = parser.parse_args()

    if args.cmd == "init":
        return cmd_init(args.config or ("covhub.json" if args.json else "covhub.yaml"), args)

    args.config = resolve_config_path(args.config)
    if args.cmd == "openapi":
        # 导出接口只需路由定义，避免访问运行库并触发迁移。
        return cmd_openapi(None, args)
    try:
        if args.cmd == "db":
            # 结构维护命令自己管升级，不能被 load_runtime 的自动升级 / 校验抢先
            cfg = load_config(args.config)
        else:
            cfg = load_runtime(args.config)
    except CovhubError as exc:
        die(str(exc))
    # 只有要起 java 出报告的命令才检查 jacocoCli。jacocoAgent / covhubAgent 填的是**被测端**路径，
    # 只用来拼参数串，hub 本机读它们只在 /api/agent.jar 下载时 —— 这里不检查，否则按文档把它改成
    # 容器内路径后 serve / dump 都起不来
    if args.cmd in ("dump", "predeploy", "report", "diagnose", "watch", "serve") \
            and not os.path.isfile(cfg.get("jacocoCli", "")):
        die("配置项 jacocoCli 指向的文件不存在：%s" % cfg.get("jacocoCli"))
    os.makedirs(cfg["dataDir"], exist_ok=True)

    handlers = {
        "agent-opts": cmd_agent_opts, "status": cmd_status, "dump": cmd_dump,
        "predeploy": cmd_predeploy, "report": cmd_report, "retarget": cmd_retarget,
        "diagnose": cmd_diagnose, "service": cmd_service, "project": cmd_project,
        "import": cmd_import, "export": cmd_export, "db": cmd_db, "unit-coverage": cmd_unit_coverage,
        "diff": cmd_diff, "recompute": cmd_recompute, "upload-sources": cmd_upload_sources,
        "watch": cmd_watch, "serve": cmd_serve,
    }
    try:
        handlers[args.cmd](cfg, args)
    except KeyboardInterrupt:
        print()
        log("已退出")
    except (CovhubError, RuntimeError) as exc:
        die(str(exc))
