#!groovy
/**
 * covhub —— Jenkins Shared Library
 *
 * 安装：把 integration/jenkins 目录作为一个 Shared Library 仓库配置到
 * Manage Jenkins → System → Global Pipeline Libraries，名字建议就叫 covhub。
 * 之后在 Jenkinsfile 顶部 @Library('covhub') _ 即可使用。
 *
 * 两种工作模式，优先用第一种：
 *
 *   ① 远程模式（推荐）—— 节点上只要有 curl。
 *      hub    covhub 服务端地址，如 http://covhub.internal:8900
 *             也可以不传，改设环境变量 COVHUB_URL
 *      tokenCredentialsId   hub 配了 serve.token 时，存令牌的 Secret text 凭据 ID
 *             也可以不传，改设环境变量 COVHUB_TOKEN
 *
 *      整套方案只需要一个服务端。发版节点不装 Python、不装 java、不放
 *      配置文件 —— dump / 结算 / 出报告全在 hub 上完成。
 *
 *   ② 本地模式（兜底）—— 节点上装了 covhub 本体时才可用，即 Jenkins agent 就
 *      跑在 hub 那台机器上。此时节点需要 Python 3、java、covhub.py 与配置文件。
 *      home    covhub 安装目录，默认 /opt/coverage-hub
 *      config  配置文件路径，不传则由 covhub 在 <home> 下自行探测
 *              （covhub.yaml → covhub.yml → covhub.json → targets.yaml → targets.yml → targets.json）
 *      python  python 可执行文件，默认 python3
 *
 * 没传 hub 也没设 COVHUB_URL 时自动落到本地模式。
 */

// --------------------------------------------------------------------------
// 内部
// --------------------------------------------------------------------------

/** hub 地址；返回空串表示走本地模式 */
private String hubUrl(Map args) {
    String url = args.hub ?: env.COVHUB_URL ?: ''
    return url.replaceAll('/+$', '')
}

/** 本地模式的命令前缀 */
private String cli(Map args) {
    String home = args.home ?: '/opt/coverage-hub'
    String python = args.python ?: 'python3'
    // 不传 config 就不加 -c，交给 covhub 在工作目录里按 covhub.yaml → yml → json → targets.* 探测
    String opt = args.config ? " -c ${args.config}" : ''
    return "cd ${home} && ${python} ${home}/covhub.py${opt}"
}

/**
 * 发一次请求，返回响应体。HTTP 非 2xx 直接让这一步失败 ——
 * 覆盖率结算失败必须停住流水线，而不是带着丢失的数据继续往下走。
 */
private String http(Map args, String method, String path) {
    String url = hubUrl(args) + path
    String script = """
        set -e
        code=\$(curl -sS -X ${method} -H "X-Covhub-Token: \${COVHUB_TOKEN:-}" \\
                 -o .covhub-resp -w '%{http_code}' '${url}')
        cat .covhub-resp
        rm -f .covhub-resp
        case "\$code" in
            2*) ;;
            *) echo "[covhub] hub 返回 HTTP \$code" >&2; exit 1 ;;
        esac
    """
    if (args.tokenCredentialsId) {
        String out = null
        withCredentials([string(credentialsId: args.tokenCredentialsId, variable: 'COVHUB_TOKEN')]) {
            out = sh(script: script, returnStdout: true)
        }
        return out
    }
    return sh(script: script, returnStdout: true)
}

/** 查询串转义：服务名、版本号、路径里可能出现的字符 */
private String enc(Object value) {
    return java.net.URLEncoder.encode(value as String, 'UTF-8')
}

/**
 * 把一个文件作为原始正文 POST 给 hub（--data-binary；-d 会吃掉换行，diff 就废了）。
 * uploadClasses / uploadSources / pushUnitCoverage / pushDiff 共用。failOnError=false 时非 2xx 只警告，
 * 返回 null。
 */
private String httpUpload(Map args, String path, String file, String what, boolean failOnError) {
    String onFail = failOnError ? 'exit 1' : 'exit 0'
    String script = """
        set -e
        code=\$(curl -sS -X POST -H "X-Covhub-Token: \${COVHUB_TOKEN:-}" \\
                 --data-binary '@${file}' \\
                 -o .covhub-resp -w '%{http_code}' '${hubUrl(args)}${path}')
        cat .covhub-resp
        rm -f .covhub-resp
        case "\$code" in
            2*) ;;
            *) echo "[covhub] ${what}失败，HTTP \$code" >&2; ${onFail} ;;
        esac
    """
    String out
    if (args.tokenCredentialsId) {
        withCredentials([string(credentialsId: args.tokenCredentialsId, variable: 'COVHUB_TOKEN')]) {
            out = sh(script: script, returnStdout: true)
        }
    } else {
        out = sh(script: script, returnStdout: true)
    }
    echo out
    return out
}

// --------------------------------------------------------------------------
// 步骤
// --------------------------------------------------------------------------

/**
 * 取该服务应注入的 -javaagent 参数串。
 * 用法：env.JAVA_TOOL_OPTIONS = covhub.agentOpts(service: 'my-service')
 */
String agentOpts(Map args) {
    assert args.service : 'agentOpts 需要 service'
    if (hubUrl(args)) {
        return http(args, 'GET', "/api/agent-opts?service=${enc(args.service)}&format=text").trim()
    }
    return sh(script: "${cli(args)} agent-opts ${args.service}", returnStdout: true).trim()
}

/**
 * 发版 / 重启前结算覆盖率。
 *
 * 必须在停服之前调用 —— 服务一停 agent 就没了，那段数据永久丢失。
 * 默认目标不可达时让流水线失败；确实允许跳过时传 allowMissing: true。
 */
void predeploy(Map args) {
    assert args.service : 'predeploy 需要 service'
    echo "[covhub] 结算 ${args.service} 版本 ${args.version ?: '(取配置)'} 的运行期覆盖率"
    if (hubUrl(args)) {
        String qs = "service=${enc(args.service)}"
        if (args.version) { qs += "&version=${enc(args.version)}" }
        if (args.allowMissing) { qs += '&allowMissing=1' }
        echo http(args, 'POST', "/api/predeploy?${qs}")
        return
    }
    String extra = ''
    if (args.version) { extra += " --version ${args.version}" }
    if (args.allowMissing) { extra += ' --allow-missing' }
    sh "${cli(args)} predeploy ${args.service}${extra}"
}

/** 拉一次快照（累加，不清零），用于流水线中途取样 */
void dump(Map args) {
    assert args.service : 'dump 需要 service'
    if (hubUrl(args)) {
        echo http(args, 'POST', "/api/dump?service=${enc(args.service)}")
        return
    }
    sh "${cli(args)} dump ${args.service}"
}

/** 打印目标连通性与最新覆盖率；部署后用它确认新实例的 agent 已就绪 */
void status(Map args = [:]) {
    if (hubUrl(args)) {
        String qs = args.service ? "?service=${enc(args.service)}" : ''
        echo http(args, 'GET', "/api/status${qs}")
        return
    }
    sh "${cli(args)} status${args.service ? ' ' + args.service : ''}"
}

/**
 * 判断目标 agent 是否可连通。部署后轮询用。
 */
boolean online(Map args) {
    assert args.service : 'online 需要 service'
    if (hubUrl(args)) {
        String out = http(args, 'GET', "/api/status?service=${enc(args.service)}")
        echo out
        return out.contains('"online": true')
    }
    String out = sh(script: "${cli(args)} status ${args.service}", returnStdout: true)
    echo out
    return out.readLines().any { line ->
        line.trim().startsWith(args.service as String) && line =~ /\bok\b/
    }
}

/**
 * 诊断 exec 与 class 产物是否对得上，返回结构化结果。
 *
 * 回答的是「报告为什么全红」——JaCoCo 按类的 CRC64 指纹匹配数据，class 对不上时
 * 报告只会显示「全部未覆盖」，**不会报错**。这一步把它变成可判定的数字。
 *
 * 返回的 Map 主要字段：matchRate（指纹匹配率，无执行数据时为 null）、
 * execClasses / classFileClasses / matched、verdict（判定文案）、breaks（断代记录）。
 */
Map diagnose(Map args) {
    assert args.service : 'diagnose 需要 service'
    String raw
    if (hubUrl(args)) {
        String qs = "service=${enc(args.service)}"
        if (args.version) { qs += "&version=${enc(args.version)}" }
        raw = http(args, 'GET', "/api/diagnose?${qs}")
    } else {
        String extra = args.version ? " --version '${args.version}'" : ''
        raw = sh(script: "${cli(args)} diagnose ${args.service}${extra} --json", returnStdout: true)
    }
    // readJSON 来自 Pipeline Utility Steps（节点前置条件里已经要求了），
    // 比 JsonSlurper 更适合流水线沙箱
    def parsed = readJSON(text: raw)
    Map d = (parsed.diagnose ?: parsed) as Map

    echo("[covhub] ${args.service}${args.version ? ' ' + args.version : ''}  " +
         "exec ${d.execFiles} 个快照 / ${d.execClasses} 个类，" +
         "classfiles ${d.classFileClasses} 个类，" +
         "指纹匹配 ${d.matchRate == null ? '不适用' : d.matchRate + '%'}\n" +
         "[covhub] 判定：${d.verdict}")
    return d
}

/**
 * 断言这个服务采到的数据是有效的，不达标就让流水线失败。
 *
 * 放在部署后的验证阶段：class 产物没跟着版本换（最容易漏的一步）会在这里当场
 * 暴露，而不是等一个月后才发现归档的全是废数据。
 *
 * min 默认 90（%）。刚起的服务还没有执行数据时 matchRate 是 null ——
 * 那不是「对不上」，只是「还没得可比」，此时告警而不失败。
 */
void requireMatch(Map args) {
    int min = (args.min ?: 90) as int
    Map d = diagnose(args)
    if (d.matchRate == null) {
        echo "[covhub] 警告：还没有执行数据，无法判断 class 是否对得上。${d.verdict}"
        return
    }
    if ((d.matchRate as BigDecimal) < min) {
        error("[covhub] ${args.service} 的 class 产物对不上：指纹匹配 ${d.matchRate}%，低于阈值 ${min}%。\n" +
              "${d.verdict}\n" +
              "多半是第 4 步没把新版本的 class 传给 hub，或 classfiles 还指着上一版。")
    }
    echo "[covhub] 指纹匹配 ${d.matchRate}%，class 产物对得上"
}

/**
 * 发版后更新 hub 的配置：版本号 + class 产物路径。
 *
 * 这一步最容易被漏掉。JaCoCo 按 CRC64 class id 匹配数据，class 产物没跟着换，
 * 新版本采到的 exec 会和旧 class 对不上，报告全是"未覆盖"。
 *
 * 注意 classfiles 是 **hub 那台机器上** 的路径 —— 报告是 hub 出的。
 */
void retarget(Map args) {
    assert args.service : 'retarget 需要 service'
    assert args.version : 'retarget 需要 version'
    List paths = (args.classfiles instanceof List) ? args.classfiles
                 : (args.classfiles ? [args.classfiles] : [])

    if (hubUrl(args)) {
        String qs = "service=${enc(args.service)}&version=${enc(args.version)}"
        if (paths) { qs += "&classfiles=${enc(paths.join(','))}" }
        echo http(args, 'POST', "/api/retarget?${qs}")
        return
    }
    String extra = paths ? ' --classfiles ' + paths.collect { "'${it}'" }.join(' ') : ''
    sh "${cli(args)} retarget ${args.service} --version '${args.version}'${extra}"
}

/**
 * 把该版本的 class 产物压缩包上传给 hub。
 *
 * 报告是 hub 出的，class 就必须在 hub 上 —— 有了这一步，发版节点和 hub 之间
 * 不需要共享目录、不需要 NFS，一条 HTTP 就够。
 * 传 retarget: true 则上传完顺手把配置指向这份产物（省掉单独一次 retarget）。
 */
String uploadClasses(Map args) {
    assert args.service : 'uploadClasses 需要 service'
    assert args.version : 'uploadClasses 需要 version'
    assert args.archive : 'uploadClasses 需要 archive（tar.gz / zip 路径）'
    assert hubUrl(args) : 'uploadClasses 需要 hub（或环境变量 COVHUB_URL）'

    String qs = "service=${enc(args.service)}&version=${enc(args.version)}"
    if (args.retarget) { qs += '&retarget=1' }
    // class 产物传不上去，新版本的 exec 就和旧 class 对不上 —— 必须卡住
    return httpUpload(args, "/api/upload-classes?${qs}", args.archive as String, '上传 class 产物', true)
}

/**
 * 把构建期的单测覆盖率报告（jacoco-aggregate 的 jacoco.xml）传给 hub。
 *   service   服务名（或 services: 'a,b'，一个仓库多个服务时一份报告落多个）
 *   version   版本标识，须与发版时 predeploy / retarget 用的一致
 *   xml       jacoco.xml 路径
 *   group     可选，聚合报告里只取这个模块（<group name=artifactId>）
 *   failOnError  默认 false：hub 停机不该卡住所有构建（这点和 predeploy 不同 ——
 *                单测报告下次构建还会有，exec 不会）
 */
String pushUnitCoverage(Map args) {
    assert (args.service || args.services) : 'pushUnitCoverage 需要 service'
    assert args.version : 'pushUnitCoverage 需要 version'
    assert args.xml : 'pushUnitCoverage 需要 xml（jacoco.xml 路径）'
    assert hubUrl(args) : 'pushUnitCoverage 需要 hub（或环境变量 COVHUB_URL）'
    String qs = (args.services ? "services=${enc(args.services)}" : "service=${enc(args.service)}") +
                "&version=${enc(args.version)}"
    if (args.group) { qs += "&group=${enc(args.group)}" }
    return httpUpload(args, "/api/unit-coverage?${qs}", args.xml as String, '推送单测覆盖率',
                      args.failOnError ? true : false)
}

/**
 * 这一版的 diff，之后每次采集都能算出「本版本新增代码」的覆盖率。两种来源：
 *
 *   fromSources: true   hub 比对该版本与基线版本经 uploadSources 传上来的源码（推荐；
 *                       uploadSources 默认已经做了，这里用于指定基线或重做）。
 *                       base 可选，是基线的**版本标识**，不给由 hub 自动定。
 *   file                流水线自己算的 git diff；base 必填，是上一版的 commit / tag
 *                       （建议 git rev-parse 后的 SHA），head 可选。推荐生成命令：
 *             git -c core.quotepath=false diff --no-color --no-ext-diff -M --unified=0 \
 *                 --diff-filter=AMR <base>..<head> -- '*.java' '*.kt' > covhub.diff
 *
 *   service / services、version 同上；failOnError 默认 false
 */
String pushDiff(Map args) {
    assert (args.service || args.services) : 'pushDiff 需要 service'
    assert args.version : 'pushDiff 需要 version'
    assert hubUrl(args) : 'pushDiff 需要 hub（或环境变量 COVHUB_URL）'
    String qs = (args.services ? "services=${enc(args.services)}" : "service=${enc(args.service)}") +
                "&version=${enc(args.version)}"
    if (args.fromSources) {
        if (args.base) { qs += "&base=${enc(args.base)}" }
        try {
            String out = http(args, 'POST', "/api/diff?${qs}&from=sources")
            echo out
            return out
        } catch (err) {
            if (args.failOnError) { throw err }
            echo "[covhub] 生成 diff 失败（不阻断构建）：${err}"
            return null
        }
    }
    assert args.base : 'pushDiff 需要 base（基线的 commit / tag）'
    assert args.file : 'pushDiff 需要 file（diff 文件路径）'
    qs += "&base=${enc(args.base)}"
    if (args.head) { qs += "&head=${enc(args.head)}" }
    return httpUpload(args, "/api/diff?${qs}", args.file as String, '推送 git diff',
                      args.failOnError ? true : false)
}

/**
 * 通知 Hub 拉取当前构建的提交。仓库与只读凭据由 Hub 配置。
 * service 或 services、version 必填。commit 默认取当前工作区的完整 HEAD。
 */
String syncSources(Map args) {
    assert (args.service || args.services) : 'syncSources 需要 service'
    assert args.version : 'syncSources 需要 version'
    assert hubUrl(args) : 'syncSources 需要 hub 或 COVHUB_URL'
    String commit = args.commit ?: sh(script: 'git rev-parse --verify HEAD', returnStdout: true).trim()
    String qs = (args.services ? "services=${enc(args.services)}" : "service=${enc(args.service)}") +
                "&version=${enc(args.version)}&commit=${enc(commit)}"
    if (args.base) { qs += "&base=${enc(args.base)}" }
    if (args.diff) { qs += "&diff=${enc(args.diff)}" }
    try {
        String out = http(args, 'POST', "/api/sync-sources?${qs}")
        echo out
        return out
    } catch (err) {
        if (args.failOnError != false) { throw err }
        echo "[covhub] Hub 同步源码失败，请检查仓库权限和构建提交"
        return null
    }
}

/**
 * 按版本把源码传给 hub：JaCoCo 报告下钻到行、看板「新增代码」看整个文件都靠它，
 * hub 上不用 checkout 源码，历史版本也对得上。存好之后 hub 顺带比对基线版本的源码生成
 * 这一版的 diff（新增代码覆盖率的依据）—— 构建节点不需要 git 历史，浅克隆、清过的
 * 工作区都无所谓。
 *   service / services、version 同上
 *   archive   可选，现成的源码包（tar.gz / zip，比如 *-sources.jar 以外自己打的）。
 *             不给就在当前工作区的 git 仓库里现打：受版本控制的 .java/.kt/.groovy/.scala，
 *             去掉 src/test/，路径相对仓库根
 *   base      可选，生成 diff 的基线版本标识；不给由 hub 自动定
 *             （服务当前 version → 最近结算的版本 → 最近上传过源码的版本）
 *   diff      可选，'skip' 则只存源码不生成 diff
 *   failOnError  默认 false：hub 停机不该卡住所有构建，下次构建还会有
 * hub 那边只收源码文件，配置文件之类即便混进包里也不落盘。
 */
String uploadSources(Map args) {
    assert (args.service || args.services) : 'uploadSources 需要 service'
    assert args.version : 'uploadSources 需要 version'
    assert hubUrl(args) : 'uploadSources 需要 hub（或环境变量 COVHUB_URL）'
    String archive = args.archive as String
    if (!archive) {
        archive = '.covhub-sources.tar.gz'
        sh '''
            set -e
            top=$(git rev-parse --show-toplevel)
            git -C "$top" -c core.quotepath=false ls-files -- '*.java' '*.kt' '*.groovy' '*.scala' \\
                | grep -v -e '^src/test/' -e '/src/test/' > .covhub-sources.lst || true
            [ -s .covhub-sources.lst ] || { echo "[covhub] 仓库里没有受版本控制的源码文件" >&2; exit 1; }
            tar czf .covhub-sources.tar.gz -C "$top" -T .covhub-sources.lst
            echo "[covhub] 打包 $(wc -l < .covhub-sources.lst | tr -d ' ') 个源码文件"
            rm -f .covhub-sources.lst
        '''
    }
    String qs = (args.services ? "services=${enc(args.services)}" : "service=${enc(args.service)}") +
                "&version=${enc(args.version)}"
    if (args.base) { qs += "&base=${enc(args.base)}" }
    if (args.diff) { qs += "&diff=${enc(args.diff)}" }
    try {
        return httpUpload(args, "/api/upload-sources?${qs}", archive, '上传源码',
                          args.failOnError ? true : false)
    } finally {
        if (!args.archive) { sh 'rm -f .covhub-sources.tar.gz' }
    }
}

/**
 * 问 hub「上一版是谁」：最近结算的版本及其 diff 的 head，流水线自己算 git diff 时用它定基线。
 * 让 hub 比对源码生成 diff（uploadSources 的默认行为）的话用不着。
 * 返回 Map（latest 为 null 表示还没结算过任何版本）。
 */
Map lastVersion(Map args) {
    assert args.service : 'lastVersion 需要 service'
    assert hubUrl(args) : 'lastVersion 需要 hub（或环境变量 COVHUB_URL）'
    String raw = http(args, 'GET', "/api/services/${enc(args.service)}/versions")
    return readJSON(text: raw)
}

/**
 * 从 hub 下载 jacocoagent.jar 到本节点。
 *
 * 有了它，被测服务所在的机器不必预先铺一份 agent，也不用跟 hub 共享目录 ——
 * 部署前 curl 一次即可。
 */
String fetchAgent(Map args) {
    String dest = args.dest ?: "${pwd()}/jacocoagent.jar"
    assert hubUrl(args) : 'fetchAgent 需要 hub（或环境变量 COVHUB_URL）'
    return fetchJar(args, '/api/agent.jar', dest)
}

/**
 * 从 hub 下载 covhub-agent.jar 到本节点。
 *
 * push 通道的薄 agent：与 jacocoagent.jar 并列挂在被测 JVM 上，负责连 hub、断线重连。
 * 只有 agentOpts() 返回的参数串里有两个 -javaagent 时才需要它（hub 配了 covhubAgent 的 push 服务），
 * 放到与 jacocoagent.jar 相同的目录即可（hub 配置里两项通常同目录）。
 */
String fetchCovhubAgent(Map args) {
    String dest = args.dest ?: "${pwd()}/covhub-agent.jar"
    assert hubUrl(args) : 'fetchCovhubAgent 需要 hub（或环境变量 COVHUB_URL）'
    return fetchJar(args, '/api/covhub-agent.jar', dest)
}

private String fetchJar(Map args, String path, String dest) {
    String script = """
        set -e
        curl -sSf -H "X-Covhub-Token: \${COVHUB_TOKEN:-}" -o '${dest}' '${hubUrl(args)}${path}'
    """
    if (args.tokenCredentialsId) {
        withCredentials([string(credentialsId: args.tokenCredentialsId, variable: 'COVHUB_TOKEN')]) {
            sh script
        }
    } else {
        sh script
    }
    echo "[covhub] ${path} 已下载到 ${dest}"
    return dest
}

/**
 * 从 hub 取回某个版本的 class 产物，解到 dest 目录，返回该目录。
 *
 * 用于在别处重出报告或做比对：必须是**采集时运行的那份 class**（JaCoCo 按
 * CRC64 class id 匹配，对不上就是 0%）。有了它，发版节点不必自己囤历史产物 ——
 * hub 上有 upload-classes 传上去的那一份，或结算时 manifest 记下的路径。
 */
String fetchClasses(Map args) {
    assert args.service : 'fetchClasses 需要 service'
    assert args.version : 'fetchClasses 需要 version'
    assert hubUrl(args) : 'fetchClasses 需要 hub（或环境变量 COVHUB_URL）'
    String dest = args.dest ?: "${pwd()}/.covhub-classes/${args.version}"
    String url = "${hubUrl(args)}/api/classes?service=${enc(args.service)}&version=${enc(args.version)}"
    String script = """
        set -e
        tmp=\$(mktemp)
        code=\$(curl -sS -H "X-Covhub-Token: \${COVHUB_TOKEN:-}" -o "\$tmp" -w '%{http_code}' '${url}')
        case "\$code" in
            2*) ;;
            *) cat "\$tmp" >&2; echo >&2
               echo "[covhub] 取 class 产物失败，HTTP \$code" >&2; rm -f "\$tmp"; exit 1 ;;
        esac
        rm -rf '${dest}' && mkdir -p '${dest}'
        tar xzf "\$tmp" -C '${dest}'
        rm -f "\$tmp"
    """
    if (args.tokenCredentialsId) {
        withCredentials([string(credentialsId: args.tokenCredentialsId, variable: 'COVHUB_TOKEN')]) {
            sh script
        }
    } else {
        sh script
    }
    echo "[covhub] ${args.service} ${args.version} 的 class 产物已解到 ${dest}"
    return dest
}

/**
 * 从 hub 下载某个已结算版本的 jacoco.xml（给别的工具消费）。
 * jacoco.xml 在 hub 的报告目录（dataDir）里，按路径直接取；该目录和 /api/* 一样受令牌门禁，
 * 所以和 fetchJar 一样带 X-Covhub-Token（tokenCredentialsId 或环境变量 COVHUB_TOKEN）。
 */
String fetchReport(Map args) {
    assert args.service : 'fetchReport 需要 service'
    assert args.version : 'fetchReport 需要 version'
    String dest = args.dest ?: "${pwd()}/jacoco-runtime.xml"
    assert hubUrl(args) : 'fetchReport 需要 hub（或环境变量 COVHUB_URL）'
    String script = """
        set -e
        curl -sSf -H "X-Covhub-Token: \${COVHUB_TOKEN:-}" -o '${dest}' \\
             '${hubUrl(args)}/${enc(args.service)}/versions/${enc(args.version)}/jacoco.xml'
    """
    if (args.tokenCredentialsId) {
        withCredentials([string(credentialsId: args.tokenCredentialsId, variable: 'COVHUB_TOKEN')]) {
            sh script
        }
    } else {
        sh script
    }
    echo "[covhub] ${args.service} ${args.version} 的报告已下载到 ${dest}"
    return dest
}

