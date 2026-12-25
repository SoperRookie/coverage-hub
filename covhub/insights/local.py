"""比较 Git 提交与工作区的 Java 主源码。仅在本机生成报告。"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from ..errors import CovhubError
from ..sources import is_main_source
from . import graph


def read(root, ref, include_untracked=False):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args])

    files = {}
    if ref == "WORKTREE":
        args = ["ls-files", "--cached", "-z"]
        if include_untracked:
            args.extend(["--others", "--exclude-standard"])
        names = git(*args)
    else:
        commit = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
        names = git("ls-tree", "-rz", "--name-only", commit)
    for raw in names.split(b"\0"):
        name = os.fsdecode(raw)
        if not name.endswith(".java") or not is_main_source(name):
            continue
        if ref == "WORKTREE":
            file = root / name
            if file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(root):
                continue
            content = file.read_bytes()
        else:
            content = git("cat-file", "blob", commit + ":" + name)
        files[name] = content.decode("utf-8-sig")
    if not files:
        raise CovhubError("没有找到 Java 主源码，请检查 Git 版本和仓库路径")
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", default="HEAD")
    parser.add_argument("--head", default="WORKTREE")
    parser.add_argument("--include-untracked", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    root = args.repo.resolve()
    base = read(root, args.base)
    head = read(root, args.head, args.include_untracked)
    result = graph.analyze(head, base)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf8") as f:
            f.write(text)
    else:
        print(text)


if __name__ == "__main__":
    try:
        main()
    except (CovhubError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
