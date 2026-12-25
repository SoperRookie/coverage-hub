"""定时轮询。"""

import threading

from .agent import reachable, service_channel
from .collector import get_collector
from .runtime import load_runtime
from .cycle import snapshot
from .db import repo
from .locks import LOCK
from .logbuf import log

def watch_once(cfg):
    for svc in cfg["services"]:
        try:
            if service_channel(svc) == "push" and get_collector() is None:
                # 实例的长连接握在收集端进程手上，这里探不到也取不到；写 online=False 是脏数据
                log("%s：push 服务只能由带收集端的进程采集（serve --with-watch），跳过" % svc["name"])
                continue
            online = reachable(svc)
            # 看板读这里的在线状态：请求路径上不做 TCP 探活，离线服务一个 2 秒会把页面卡住
            repo.set_online(svc["name"], online)
            if not online:
                log("%s：离线，跳过" % svc["name"])
                continue
            with LOCK:
                snapshot(cfg, svc, reset=False, kind="watch")
        except (Exception, SystemExit) as exc:
            # 也接住 SystemExit：die() 抛的就是它，穿过 except Exception 会把
            # 采集线程静默杀死 —— 守护进程无声停摆是最坏的失败模式。
            # KeyboardInterrupt 不在此列，Ctrl+C 仍然能正常退出。
            log("%s：采集失败 —— %s" % (svc["name"], exc))


def watch_loop(cfg_path, interval, stop=None):
    """每轮重新加载配置 —— retarget 换了 classfiles 之后不必重启采集进程。

    stop 是一个 threading.Event：serve 退出时 set 一下，循环立刻收场，
    不用等完一整个间隔。
    """
    stop = stop or threading.Event()
    while not stop.is_set():
        try:
            cfg = load_runtime(cfg_path)
            interval = (cfg.get("watch") or {}).get("intervalSeconds", interval)
            watch_once(cfg)
        except (Exception, SystemExit) as exc:
            log("轮询失败 —— %s" % exc)
        if stop.wait(interval):
            return
