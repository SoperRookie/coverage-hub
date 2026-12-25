"""数据目录布局。"""

from contextlib import contextmanager
import os
import re
import shutil

from .errors import CovhubError

# --------------------------------------------------------------------------
# 目录布局
# --------------------------------------------------------------------------
#   <dataDir>/
#     <service>/
#       current/                最新报告（html + jacoco.xml + jacoco.csv + incremental.json）
#       exec/<ts>.exec          历次快照原始数据
#       versions/<version>/     发版结算归档（报告 + exec + manifest）
#       artifacts/<version>/    经 upload-classes 传上来的 class 产物
#       classes/                按 reportExcludes 过滤后的 class 副本
#       unit/<version>/         构建流水线传上来的单测 jacoco.xml + incremental.json
#       diff/<version>.diff     流水线传上来的 git diff 原文 + .lines.json 行号明细
#       sources/<version>/      流水线传上来的源码（sources.py），不经静态路径外发
#   历史统计、归档元数据、断代记录在数据库里（db/models.py）
# --------------------------------------------------------------------------

def svc_dir(cfg, svc):
    return os.path.join(cfg["dataDir"], svc["name"])


def ensure_dirs(cfg, svc):
    root = svc_dir(cfg, svc)
    for sub in ("current", "exec", "versions", "classes", "artifacts", "unit", "diff"):
        os.makedirs(os.path.join(root, sub), exist_ok=True)
    return root


@contextmanager
def publish_directory(staged, dest):
    """切换同一文件系统上的版本目录，后续入库失败时恢复旧目录。调用方持写锁。"""
    parent, name = os.path.split(dest)
    backup = os.path.join(parent, ".%s.previous" % name)
    # 上次进程若在两次改名之间退出，先找回原件。备份在临时目录之外，
    # 即便回滚本身遇到 I/O 错误，也不会被临时目录清理掉。
    if os.path.exists(backup):
        if not os.path.exists(dest):
            os.replace(backup, dest)
        else:
            shutil.rmtree(backup)
    had_previous = os.path.exists(dest)
    if had_previous:
        os.replace(dest, backup)
    try:
        os.replace(staged, dest)
        try:
            yield
        except BaseException:
            os.replace(dest, staged)
            raise
    except BaseException:
        if had_previous:
            os.replace(backup, dest)
        raise
    if had_previous:
        shutil.rmtree(backup, ignore_errors=True)


_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
MAX_SEGMENT = 100       # 与 db/models.py 各表 version 列的 String(100) 一致


def safe_segment(value, what="版本"):
    """要当目录名用的外部输入（版本号等）必须是单段、字符集保守 —— 别让 ../ 溜进路径。"""
    text = str(value or "")
    if not _SEGMENT_RE.match(text) or text in (".", ".."):
        raise CovhubError("%s %r 不能用作目录名：只能用字母、数字、. _ -，且不能以 . 或 - 开头"
                          % (what, text))
    if len(text) > MAX_SEGMENT:
        # 库里的 version 列是 String(100)：MySQL 严格模式下超长是 DataError，
        # SQLite 不检查长度，测试里看不出来
        raise CovhubError("%s 太长：%d 个字符，上限 %d" % (what, len(text), MAX_SEGMENT))
    return text
