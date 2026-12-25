"""本机轮询 Hub。只运行本机配置文件登记的引擎。"""

import argparse
import os
from pathlib import Path
import sys
import time

import yaml

from . import engines
from ..errors import CovhubError


def poll(options, available):
    url = options["hub"].rstrip("/") + "/api/insights/runner/"
    headers = {"X-Runner-Token": os.environ[options["tokenEnv"]]}
    runner = options["runnerId"]
    job = engines.post(url + "claim", dict(runnerId=runner, engines=list(available)), headers, 15)["job"]
    if not job:
        return
    result = dict(runnerId=runner, id=job["id"], lease=job["lease"])
    try:
        engine = available[job["engine"]]
        result["points"] = engines.generate(engine, job["evidence"])
    except (KeyError, CovhubError) as error:
        print("执行器任务失败", str(error), file=sys.stderr)
        result["error"] = "failed"
    engines.post(url + "result", result, headers, 15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    options = yaml.safe_load(Path(args.config).read_text(encoding="utf8"))
    engines.endpoint(options["hub"])
    if not args.check and not os.getenv(options["tokenEnv"]):
        raise CovhubError("请先设置执行器令牌环境变量")
    available = {}
    for e in options["engines"]:
        if e["kind"] not in engines.CLI:
            raise CovhubError("本机执行器仅支持 codex、claude、cursor")
        engine = dict(e, runnerId=options["runnerId"])
        engines.check_engine(engine)
        available[e["id"]] = engine
        print(e["id"], "本地配置检查通过", flush=True)
    if args.check:
        return
    while True:
        try:
            poll(options, available)
        except CovhubError as exc:
            if args.once:
                raise
            print(exc, file=sys.stderr)
        if args.once:
            return
        time.sleep(max(1, int(options.get("pollSeconds", 5))))


if __name__ == "__main__":
    try:
        main()
    except CovhubError as exc:
        sys.exit(str(exc))
