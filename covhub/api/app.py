"""app 工厂与生命周期。

lifespan 里做的事和 1.x 的 cmd_serve 一样：建库、渲染看板、起 push 收集端、
起采集线程；退出时把它们收掉。**必须 uvicorn 单 worker** —— 收集端握着长连接、
采集线程和 API 共用一把进程锁，多 worker 就是多份收集端抢端口、多份采集重复取数。
"""

import contextlib
import inspect
import threading
from urllib.parse import urlencode

from fastapi import FastAPI
from starlette.middleware.gzip import GZipMiddleware

from .. import __version__, config
from ..collector import PushCollector, get_collector, set_collector
from ..db import engine
from ..logbuf import log
from ..runtime import load_runtime
from ..watch import watch_loop
from . import routes_insights, routes_settings
from . import docs, routes_build, routes_control, routes_projects, routes_services, routes_view, static
from .responses import PrettyJSONResponse, install_handlers

OPEN_ROUTES = ("/api/health",)

DESCRIPTION = (
    "JaCoCo 运行期覆盖率的采集与看板。整套方案只有 hub 这一个服务端，"
    "被测机器和发版节点不装 Python、不装 java、不放配置文件，"
    "全部通过这些接口驱动 hub 干活 —— 它们只需要 curl。\n\n"
    "**写接口在 hub 内部串行执行**，返回体里带着这次执行的日志。"
    "**非 2xx 一律表示失败**，调用方应据此让部署流程停下来。\n\n"
    "发版节点上更省事的做法是用 integration/covhub-client.sh 包一层。"
)

TAGS = [
    {"name": "探活", "description": "不需要令牌"},
    {"name": "会话", "description": "看板登录：拿令牌换一个 Cookie"},
    {"name": "查询", "description": "只读，不改任何状态"},
    {"name": "采集", "description": "拉数据、出报告，会写 data/"},
    {"name": "发版", "description": "结算、换产物 —— 顺序错了会丢数据"},
    {"name": "产物", "description": "class 产物的上传与取回"},
    {"name": "服务配置", "description": "服务的登记与修改（存数据库，改完立即生效）"},
    {"name": "项目", "description": "服务的分组"},
    {"name": "构建期", "description": "构建流水线送进来的单测报告与 git diff，用于单测覆盖率和新增代码覆盖率"},
    {"name": "看板", "description": "前端面板用的只读视图"},
]


def _retire_legacy_dashboard(data_dir):
    """1.x 把看板渲染成 data/index.html。它不会再刷新了，留着只会在 / 上给出一份过期页面。"""
    import os
    legacy = os.path.join(data_dir, "index.html")
    if os.path.isfile(legacy):
        try:
            os.replace(legacy, legacy + ".legacy")
            log("旧看板 data/index.html 已改名为 index.html.legacy（2.x 的看板是独立前端）")
        except OSError as exc:
            log("! 旧看板 data/index.html 改名失败：%s" % exc)


def _log_web_mode(cfg, port):
    """启动时说清看板由谁托管。

    2.3 起前端是独立交付物，运维最容易困惑的就是「打开 8900 怎么是一页说明」——
    与其让人去翻文档，不如启动时一行说明白。`webDir` 配了却指向空目录是更隐蔽的
    一种坏法（拷贝漏了目录、路径写错），那时看板 404 而 API 一切正常，所以单独告警。
    """
    web = static.web_dir(cfg)
    if web is None:
        log("看板： 由外部托管（未配 serve.webDir，本进程只发 API 与报告目录）")
    elif not (web / "index.html").is_file():
        log("  ! serve.webDir 指向 %s，但那里没有 index.html —— 看板打不开，"
            "API 和报告目录不受影响" % web)
    else:
        log("看板： http://127.0.0.1:%d/  （serve.webDir=%s）" % (port, web))


def create_app(cfg_path, *, with_watch=False, interval=None):
    @contextlib.asynccontextmanager
    async def lifespan(app):
        cfg = load_runtime(cfg_path)
        url = config.resolve_database_url(cfg)
        log("数据库：%s" % config.describe_database_url(url))
        _retire_legacy_dashboard(cfg["dataDir"])

        collect = cfg.get("collect") or {}
        if collect.get("port"):
            collector = PushCollector(lambda: load_runtime(cfg_path))
            set_collector(collector)
            collector.start(int(collect["port"]), collect.get("bindAddress", "0.0.0.0"))
            if not with_watch:
                log("  ! 收集端已起，但没带 --with-watch —— 连上来的实例不会被定时取数")
            if not cfg.get("covhubAgent"):
                # 升级上来的老配置没有这一项：不报错，但这次重启断掉的实例不会回来，得有人知道
                log("  ! 未配置 covhubAgent：push 服务挂的是 JaCoCo 自带的 output=tcpclient，"
                    "hub 一重启它们就不再连回来（要等被测服务重启）。配上 covhubAgent 后"
                    "重新取 agent-opts 即可")

        stop = threading.Event()
        if with_watch:
            every = interval or (cfg.get("watch") or {}).get("intervalSeconds", 300)
            threading.Thread(target=watch_loop, args=(cfg_path, every, stop),
                             daemon=True, name="covhub-watch").start()
            log("采集线程已启动，每 %d 秒轮询一次" % every)

        port = app.state.port
        log("covhub %s 已启动： http://127.0.0.1:%d/  （根目录 %s）"
            % (__version__, port, cfg["dataDir"]))
        log("控制 API： http://127.0.0.1:%d/api/health%s"
            % (port, "" if config.token(cfg) else
               "    [未设置 serve.token：写接口与 data/ 整个目录都对外敞开]"))
        _log_web_mode(cfg, port)
        try:
            routes_insights.setup(app)
            yield
        finally:
            stop.set()
            if get_collector() is not None:
                get_collector().stop()
                set_collector(None)
            if hasattr(app.state, "insight_pool"):
                app.state.insight_pool.shutdown()
            engine.dispose()

    app = FastAPI(
        title="covhub 控制 API", version=__version__, description=DESCRIPTION,
        openapi_tags=TAGS, lifespan=lifespan,
        # 内置的 /docs 从 CDN 拉 Swagger UI，内网起不来，也违背看板不引 CDN 的约定；
        # 关掉它，/docs 由 api/docs.py 用包里自带的 swagger-ui-dist 托管，spec 直接内嵌在页面里
        # （不单独暴露 /api/openapi.json；仓库里的 docs/openapi.json 由 covhub openapi 导出）
        docs_url=None, redoc_url=None, openapi_url=None,
        default_response_class=PrettyJSONResponse,
    )
    app.state.cfg_path = cfg_path
    app.state.port = 8900
    install_handlers(app)
    # 看板的接口返回体是 indent=2 的 JSON（见 responses.py），详情页带新增代码按文件的行号明细、
    # 总览带全部服务，几百 KB 很平常，内网跨机房也能压到十分之一。只对带 Accept-Encoding: gzip
    # 的请求压 —— curl 默认不带，所以 covhub-client.sh / Jenkins 库 grep 返回体的那几处不受影响。
    # exec / class 这种二进制下载不压：没收益，白耗 CPU（tar.gz 的 application/gzip 中间件默认就排除）
    app.add_middleware(GZipMiddleware, minimum_size=1024, **_gzip_exclusions())

    @app.middleware("http")
    async def access_log(request, call_next):
        response = await call_next(request)
        # 静态目录不记；health 会被反复轮询，也不记
        path = request.url.path
        if path.startswith("/api/") and path not in OPEN_ROUTES:
            # multi_items 先解码参数名，重复、百分号编码的 token 也要全部去掉。
            query = urlencode([(k, v) for k, v in request.query_params.multi_items()
                               if k.casefold() != "token"])
            shown = path + ("?" + query if query else "")
            log("%s %s -> %d" % (request.method, shown, response.status_code))
        return response

    app.include_router(routes_control.open_router)
    app.include_router(routes_control.session_router)
    app.include_router(routes_control.router)
    app.include_router(routes_services.router)
    app.include_router(routes_services.import_router)
    app.include_router(routes_projects.router)
    app.include_router(routes_build.router)
    app.include_router(routes_settings.router)
    app.include_router(routes_insights.router)
    app.include_router(routes_view.router)
    app.include_router(docs.router)
    app.include_router(static.router)        # 兜底，必须最后挂
    return app


def _gzip_exclusions():
    """部分 Starlette 版本已有排除列表常量，但中间件尚未开放同名参数。"""
    if "exclude_content_types" not in inspect.signature(GZipMiddleware).parameters:
        return {}
    try:
        from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES
    except ImportError:
        return {}
    return {"exclude_content_types": DEFAULT_EXCLUDED_CONTENT_TYPES
            + ("application/octet-stream", "application/java-vm")}


def serve(cfg_path, port, with_watch=False, interval=None):
    """起 uvicorn。传 app **对象**而不是 import 字符串：uvicorn 对对象拒绝 workers>1
    和 reload，从物理上堵死「多进程」这条路。"""
    import uvicorn

    app = create_app(cfg_path, with_watch=with_watch, interval=interval)
    app.state.port = port
    uvicorn.run(app, host="0.0.0.0", port=port, workers=1, access_log=False,
                log_level="warning")
