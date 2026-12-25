"""采集周期：快照、结算归档、断代检测。"""

from datetime import datetime
import json
import os
import shutil
import tempfile

from . import build
from .agent import service_channel
from .collector import get_collector, collector_instances
from .db import repo
from .diagnose import diagnose
from .errors import CovhubError
from .jacoco import do_dump, exec_sessions, fingerprint, make_report, merge_execs
from .layout import ensure_dirs, safe_segment, svc_dir
from .logbuf import log
from .sources import source_roots


def record(cfg, svc, summary, kind, version=None, extra=None):
    """把一次报告的统计结果记成一条快照，返回带 id 的 entry。

    报告此时已在 current/ 里，顺手按这一版的 diff 算新增代码的覆盖 —— 每次快照都算，
    历史里就有新增覆盖率的趋势；没有 diff 就是 NULL，不回填。
    """
    version = version or svc.get("version")
    entry = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "kind": kind,
        "version": version,
        "instruction": round(summary["INSTRUCTION"]["pct"], 2),
        "branch": round(summary["BRANCH"]["pct"], 2),
        "covered": summary["INSTRUCTION"]["covered"],
        "total": summary["INSTRUCTION"]["total"],
        "classesHit": summary["CLASS"]["covered"],
        "classesTotal": summary["CLASS"]["total"],
    }
    if extra:
        entry.update(extra)
    result = build.incremental_for_report(cfg, svc, version, os.path.join(svc_dir(cfg, svc), "current"))
    if result is not None:
        entry.update(incCovered=result["covered"], incTotal=result["total"], incPct=result["pct"])
    return repo.add_snapshot(svc["name"], entry)

# --------------------------------------------------------------------------
# 周期封存与断代检测
# --------------------------------------------------------------------------

def auto_version(cfg, svc):
    """给一个周期取名。优先用配置里的版本号，其次用 class 指纹，最后用时间戳。

    指纹比人填的版本号可信 —— 换了代码它必然变，没换必然不变。
    """
    if svc.get("version"):
        return svc["version"]
    try:
        fp = fingerprint(cfg, svc)
    except Exception:
        fp = None
    return ("fp-" + fp) if fp else datetime.now().strftime("%Y%m%d-%H%M%S")


def _safe_fingerprint(cfg, svc):
    """算 class 指纹，失败不影响归档本身。"""
    try:
        return fingerprint(cfg, svc)
    except Exception as exc:
        log("  ! 指纹计算失败（不影响归档）：%s" % exc)
        return None


def _archive_path(root, version):
    """已存在同名归档时另起一个名字。

    归档里的 exec 是不可再生的执行轨迹，宁可多一个目录，也不能覆盖掉。
    """
    base = os.path.join(root, "versions", safe_segment(version))
    # 旧版本中断后可能只留下 exec，没有 manifest，也不能复用这个目录。
    if not os.path.lexists(base):
        return base
    n = 2
    while os.path.lexists("%s-%d" % (base, n)):
        n += 1
    log("  ! versions/%s 已有归档，本次存为 %s-%d" % (version, version, n))
    return "%s-%d" % (base, n)


def check_data_health(cfg, svc):
    """结算前体检 exec 与 class 指纹对不对得上，返回 diagnose 结果。

    **不阻断结算。** 走到 predeploy 说明服务马上要停，exec 是不可再生的 ——
    因为指纹对不上就拒绝归档，只会让这段数据既对不上、又没留下。
    所以这里只负责把话说清楚，并把结论写进 manifest，日后能追。
    """
    try:
        result = diagnose(cfg, svc)
    except Exception as exc:
        log("  ! 数据体检跳过（不影响归档）：%s" % exc)
        return None

    rate = result.get("matchRate")
    if rate is None:
        return result
    if rate < 50:
        log("  !! 指纹匹配率只有 %.1f%% —— 这一版的报告基本是废的" % rate)
        log("     %s" % result["verdict"])
        log("     exec 照常归档（不可再生），但重出报告前得先把 class 产物对上")
    elif rate < 95:
        log("  ! 指纹匹配率 %.1f%%，报告会偏低 —— %s" % (rate, result["verdict"]))
    else:
        log("  数据体检：指纹匹配 %.1f%%，正常" % rate)
    return result


def _prepare_archive(cfg, svc, archive, version, entry, out_dir, execs, reason, health):
    """在暂存目录生成完整归档，失败时保留周期内全部原始 exec。"""
    shutil.copytree(out_dir, archive)

    exec_archive = os.path.join(archive, "exec")
    os.makedirs(exec_archive, exist_ok=True)
    copies = []
    for path in execs:
        dest = os.path.join(exec_archive, os.path.basename(path))
        shutil.copy2(path, dest)
        copies.append(dest)

    # 一个版本压成一个 exec：重出报告更快，转存归档也只用带一个文件。
    # 原始快照仍然保留 —— 它们各自带着会话信息，是日后取证的依据。
    merged = None
    if copies:
        try:
            merged = os.path.join(archive, "merged.exec")
            merge_execs(cfg, copies, merged)
        except RuntimeError as exc:
            if os.path.exists(merged):
                os.unlink(merged)  # 分批合并可能只写完了前几批
            log("  ! merge 失败，跳过（原始快照不受影响）：%s" % exc)
            merged = None

    manifest = {
        "service": svc["name"], "version": version,
        "sealedAt": entry["at"], "sealedBy": reason, "summary": entry,
        "classfiles": svc["classfiles"],
        # 出这份报告实际用的源码根（上传的按版本存，或配置里的 sourcefiles）
        "sourcefiles": source_roots(cfg, svc, svc.get("version") or version),
        "fingerprint": _safe_fingerprint(cfg, svc),
        "execCount": len(copies),
        "matchRate": (health or {}).get("matchRate"),
        "healthVerdict": (health or {}).get("verdict"),
        "merged": os.path.basename(merged) if merged else None,
        "note": "exec 仅对本 manifest 记录的 class 产物有效（JaCoCo 按 CRC64 class id 匹配）",
    }
    with open(os.path.join(archive, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    return manifest


def archive_cycle(cfg, svc, version, entry, out_dir, execs, reason, health=None):
    """结算与重启封存共用。先发布完整目录，再登记数据库，最后清理本周期的原件。"""
    root = svc_dir(cfg, svc)
    execs = list(execs)
    with tempfile.TemporaryDirectory(prefix=".archive-", dir=root) as tmp:
        staged = os.path.join(tmp, "report")
        manifest = _prepare_archive(cfg, svc, staged, version, entry, out_dir, execs, reason, health)
        archive = _archive_path(root, version)
        os.rename(staged, archive)
        try:
            repo.finish_archive(
                svc["name"], snapshot_id=entry["id"], version=version,
                archive_dir=os.path.relpath(archive, root).replace("\\", "/"),
                sealed_by=reason, sealed_at=entry["at"], fingerprint=manifest["fingerprint"],
                exec_count=manifest["execCount"], match_rate=manifest["matchRate"],
                health_verdict=manifest["healthVerdict"], merged=manifest["merged"])
        except Exception:
            # 入库失败只撤回本次发布的副本，原始报告和 exec 都还在。
            os.rename(archive, staged)
            raise
    for path in execs:
        os.unlink(path)
    log("  已归档 → %s" % archive)
    return archive


def detect_break(cfg, svc, new_exec):
    """比对 SessionInfo 的启动时刻，判断被测进程在两次采集之间重启过没有。

    重启意味着 agent 随进程消失、计数器归零，上一周期的数据只到最后一次成功
    dump 为止。此刻必须先把旧周期封存 —— 否则新旧两个进程的数据会混进同一个桶，
    而 JaCoCo 不会为此报任何错。

    注意 dump --reset 也会把启动时刻往前推，所以封存时会把基线清空，
    由下一次采集重新认，避免把自己的 reset 误判成重启。
    """
    sessions = exec_sessions(cfg, [new_exec])
    current = sessions[0]["start"] if sessions else None
    if not current:
        return None, None

    prev = repo.get_state(svc["name"])["sessionStart"]
    if not prev or prev == current:
        return current, None

    root = svc_dir(cfg, svc)
    exec_dir = os.path.join(root, "exec")
    existing = sorted(os.path.join(exec_dir, f)
                      for f in os.listdir(exec_dir) if f.endswith(".exec"))
    if not existing:
        return current, None

    version = auto_version(cfg, svc)
    log("检测到断代：会话启动时刻 %s → %s" % (prev, current))
    log("  被测进程重启过，先结算上一周期为版本 %s" % version)
    summary = make_report(cfg, svc, existing, os.path.join(root, "current"),
                          "%s (%s)" % (svc["name"], version), version=version)
    entry = record(cfg, svc, summary, "seal", version,
                   extra={"reason": "restart-detected", "sessionStart": prev})
    archive = archive_cycle(cfg, svc, version, entry, os.path.join(root, "current"),
                            existing, "restart-detected")

    repo.add_break(svc["name"], at=entry["at"], from_session=prev, to_session=current,
                   sealed_as=os.path.basename(archive))
    return current, archive


def detect_push_break(cfg, svc):
    """push 通道的断代检测：在线实例是不是跑着两份不同的 class。

    pull 那套（比对 SessionInfo 的启动时刻）在这里不成立 —— push 是多副本，
    副本各自重启、扩缩容都是常态，照搬过来会把每次扩容都当成一次断代。

    push 下真正会让报告出错的是**滚动发版中途**：新旧副本的数据落进同一批
    exec，对着任何一份 class 产物都只能对上一半，而 JaCoCo 不会为此报任何错。
    所以这里抓的是混版本，不是重启。

    和 pull 的另一个不同是**不自动封存**。两批数据都真实有效，只是分属两个
    版本，「到此为止」的语义不成立；而多副本下自动封存还会凭空造出一堆归档。
    这里只负责把话说清楚、记进 breaks 让看板亮起来，结算仍由 predeploy 驱动。
    """
    if get_collector() is None:
        return None
    mixed = get_collector().mixed_versions(svc["name"])
    if mixed == repo.get_state(svc["name"])["pushMixed"]:
        return None                 # 状态没变。一次滚动发版会连着好几轮都成立

    entry = repo.record_push_mixed(svc["name"], mixed, len(collector_instances(svc["name"])))
    if mixed:
        log("  !! 在线实例跑着两份不同的 class —— 多半是滚动发版正在进行")
        log("     这一批 exec 跨了两个版本，对着任一份 class 产物都只能对上一半")
        log("     发版流程里补一次 predeploy，把旧版本先结算掉")
    else:
        log("  实例的 class 已经统一，混版本状态解除")
    return entry
def snapshot(cfg, svc, reset, kind, version=None):
    ensure_dirs(cfg, svc)
    root = svc_dir(cfg, svc)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")

    session_start = None
    if service_channel(svc) == "push":
        # 实例是自己连上来的，向每一个各要一次。多副本的数据落成多个 exec，
        # 出报告时一起喂给 cli report，等价于隐式 merge —— 这正是 push 通道
        # 在多副本场景比 pull 省事的地方。
        if get_collector() is None:
            raise CovhubError("push 通道要求收集端在同一进程里，请用 serve --with-watch 启动")
        expected = len(collector_instances(svc["name"]))
        log("%s：向 %d 个在线实例取数%s"
            % (svc["name"], expected, "（含 --reset）" if reset else ""))
        got = get_collector().dump_service(cfg, svc, reset=reset)
        if not got:
            # 探活和取数之间实例断开就会走到这儿，属于正常情况，
            # 交给上层记日志跳过，不能是致命错误（HTTP 是 409 不是 500）
            raise CovhubError("%s 当前没有实例在线，取不到数据" % svc["name"])
        if got < expected:
            # 没应答的实例已被收集端丢弃。它最后一段数据随进程消失了，结算时尤其要让
            # 流水线日志里看得见 —— 这一步之后没有任何补救手段
            log("! %s：%d 个实例只有 %d 个应答，没应答的已断开，%s"
                % (svc["name"], expected, got,
                   "它们结算前最后一段数据已随进程消失" if reset
                   else "最后一轮的数据随进程消失（上界 = 轮询间隔）"))
        # push 没有「进程重启 = 计数器归零」这个信号（多副本各自重启是常态），
        # 会让报告出错的是滚动发版中途的混版本 —— 那才是这里要抓的
        detect_push_break(cfg, svc)
    else:
        # 先落到暂存位置：得先看清这份数据属于哪个进程，才知道该把它归进哪个周期。
        staging = os.path.join(root, ".incoming.exec")
        log("%s：dump%s" % (svc["name"], "（含 --reset）" if reset else ""))
        do_dump(cfg, svc, staging, reset=reset)

        if not reset:
            # --reset 自己就会把会话启动时刻往前推，只在普通采集时做断代判断，
            # 否则每次 predeploy 都会被自己误判成一次重启。
            session_start, sealed = detect_break(cfg, svc, staging)
            if sealed:
                log("  上一周期已封存，本次数据归入新周期")

        # 同秒重试结算时，前一次 reset 取到的快照可能仍在桶里。
        dest = os.path.join(root, "exec", "%s.exec" % ts)
        n = 1
        while os.path.exists(dest):
            n += 1
            dest = os.path.join(root, "exec", "%s-%d.exec" % (ts, n))
        shutil.move(staging, dest)

    # 累加视图始终基于该版本周期内的全部 exec
    execs = sorted(
        os.path.join(root, "exec", f)
        for f in os.listdir(os.path.join(root, "exec")) if f.endswith(".exec")
    )
    out_dir = os.path.join(root, "current")
    summary = make_report(cfg, svc, execs, out_dir,
                          "%s (%s)" % (svc["name"], version or svc.get("version", "runtime")),
                          version=version)
    entry = record(cfg, svc, summary, kind, version)
    if session_start:
        repo.set_session_start(svc["name"], session_start)
    log("  指令 %.1f%%（%d/%d）  分支 %.1f%%  触达类 %d/%d" % (
        summary["INSTRUCTION"]["pct"], summary["INSTRUCTION"]["covered"],
        summary["INSTRUCTION"]["total"], summary["BRANCH"]["pct"],
        summary["CLASS"]["covered"], summary["CLASS"]["total"]))
    return entry, out_dir, execs
