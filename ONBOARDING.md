# 被测项目接入指南

从零把一个 Java 服务接入运行期覆盖率采集。全文按**真实操作顺序**组织，每一步都给出
「做什么 / 怎么验证 / 错了会怎样」。

| 章节 | 谁看 | 做几次 |
|---|---|---|
| [§0 先读这一页](#0-先读这一页) | 所有人 | —— |
| [§1 接入前的准备](#1-接入前的准备一次性) | 平台 / 运维 | 一次 |
| [§2 搭建 hub 与看板](#2-搭建-hub-与看板一次性) | 平台 / 运维 | 一次 |
| [§3 接入一个服务](#3-接入一个服务每个服务各做一遍) | 服务负责人 + 发版同学 | 每个服务一次 |
| [§4 完整实操记录](#4-一次完整的实操记录) | 第一次接入的人 | 照着敲一遍 |
| [§5 接发版流水线](#5-接发版流水线) | 发版同学 | 每个服务一次 |
| [§6 构建期覆盖率（可选）](#6-构建期覆盖率可选要改-pom) | 研发 | 可跳过 |
| [§7 验收清单](#7-接入验收清单) | 接入的人 | 每次接入 |
| [§8 日常运维](#8-日常运维day-2) | 运维 | 持续 |
| [§9 常见问题](#9-常见问题) | 出问题时 | —— |
| [§10 撤下监控](#10-撤下监控) | 不再需要时 | —— |

---

## 0. 先读这一页

### 一句话原理

被测 JVM 启动时挂上 JaCoCo 的 `jacocoagent.jar`（通过环境变量 `JAVA_TOOL_OPTIONS`
注入，**不改代码、不改 pom、不改镜像**）。agent 在内存里记录哪些指令被执行过；hub
定时连过去把这份记录（exec）拉回来，配上 agent 自己落盘的那份 class，出 JaCoCo
原生报告，并在看板上展示。发版前 hub 把这一版的数据结算归档，新版本从零开始。

hub 连不到被测端时（容器网络只出不进、多副本自动扩缩）方向可以反过来：被测 JVM 上再多挂一个
`covhub-agent.jar`，由它主动连回 hub（push 通道，Step 2）—— hub 不在时被测服务照常启动，
hub 重启后它自己重连。

构建流水线另外送两样东西给 hub（可选，各一条 curl）：`mvn verify` 产出的单测 jacoco.xml，
和这一版的源码（hub 拿它和上一版比对得出 diff）。有了它们，看板上每个服务就有四个数：运行时总覆盖、
运行时**新增代码**覆盖、单测总覆盖、单测新增代码覆盖。

接口文档在 hub 的 `/docs`（自带 Swagger UI），本机试玩可用 `tools/seed_demo.py` 灌一套演示数据。

### 谁装什么

**服务端全公司只有一个。** 每接一个服务，被测机器上多出来的东西只有一个
`jacocoagent.jar`（push 通道再加一个 `covhub-agent.jar`；都能从 hub 现下）；发版节点上一行 Python 都不需要装。

| 机器 | 需要什么 | 不需要什么 |
|---|---|---|
| **hub 那一台**（唯一的服务端） | Python 3.12、`java`（8+）、`git`（比对源码生成 diff）、本仓库（`pip install .`）、一个数据库（MySQL 8 / PostgreSQL；单机试用可用自带的 SQLite）、一份 hub 配置文件 | Node（前端产物已在仓库里，`web/dist`） |
| **看板那一台**（可以就是 hub 那台） | nginx 之类的静态服务器 + `web/dist` 的内容（模板见 `integration/nginx/covhub.conf`）。不想单独部署就配 `serve.webDir`，让 hub 一起托管 | Node、Python |
| **被测服务所在机器** | `jacocoagent.jar`（`covhub-client.sh fetch-agent` 下载）；push 通道再加 `covhub-agent.jar`（`fetch-covhub-agent`）；pull 通道要能被 hub 连上 agent 端口 | Python、covhub、配置文件 |
| **发版节点 / 流水线** | `curl`（用 `integration/covhub-client.sh` 包一层） | Python、java、配置文件、历史 class 产物 |
| **被测项目本身** | **什么都不用改** | 代码、pom、Dockerfile、启动脚本 |

### 角色分工

| 角色 | 负责 | 对应章节 |
|---|---|---|
| 平台 / 运维 | 搭 hub、规划端口与网络放行、分发客户端脚本、日常运维 | §1、§2、§8 |
| 服务负责人 | 在 hub 配置里加一条、决定 `includes` 范围、验证接入 | §3、§4、§7 |
| 发版同学 | 把 `predeploy` / `upload-classes` 排进发版流程 | §5 |
| 研发 | 只有想要构建期（单测）覆盖率时才参与 | §6 |

### 三条不能违背的规矩

后面会反复出现，先记住：

1. **`predeploy` 必须在停服之前。** 服务一停，agent 随进程消失，那段覆盖率**永久丢失**，没有任何补救手段。
2. **class 必须跟着版本换。** JaCoCo 按类的 CRC64 指纹匹配 exec 和 class，对不上时**不报错**，报告直接全红。
3. **`includes` 改了要重启服务；`reportExcludes` 改了只需重出报告。** 前者决定是否插桩，被排除的类连数据都不产生。

---

## 1. 接入前的准备（一次性）

### 1.1 版本与前提

| 项 | 要求 | 说明 |
|---|---|---|
| hub 的 Python | 3.12 | `pip install .` 装 FastAPI、SQLAlchemy、Alembic、pydantic、PyYAML、PyMySQL。内网机器提前准备 wheel |
| hub 的数据库 | MySQL 8（主验证）/ PostgreSQL | 存服务配置、覆盖率历史、归档元数据。exec / 报告 / class 产物仍在磁盘。单机试用可不配，用配置文件旁的 SQLite |
| hub 的 `java` | 8+ | 跑 `lib/jacococli.jar` 出报告。`java -version` 能出来即可，不需要 JDK |
| hub 的 `git` | 任意版本 | `upload-sources` 之后 hub 用 `git diff --no-index` 比对两版源码生成 diff；没装则 diff 生成不了（返回体 `diffReason` 说明），新增代码覆盖率出不来 |
| 被测服务的 JVM | 8+ | `lib/jacocoagent.jar` 的 manifest 写着 `Java-Version: 8`；`lib/covhub-agent.jar`（push 通道）同样是 Java 8 字节码 |
| JaCoCo 版本 | 0.8.16.1（`lib/` 自带） | 能插桩多高版本的 class 由它决定。被测服务用了比它更新的 Java，agent 启动时会报 `Unsupported class file major version`，届时按 `CLAUDE.md` 里的说明换 `lib/` 下 JaCoCo 的两个 jar（`covhub-agent.jar` 不绑定 JaCoCo 版本，不用换） |
| 被测机器 | 能改环境变量或 JVM 参数 | 这是唯一的硬要求。容器、systemd、K8s、裸 `java -jar` 都满足 |
| 发版节点 | `curl` | 就这一个 |

### 1.2 路径在哪台机器上 —— 先建立这个心智模型

配置文件里的路径分属两台机器，**这是接入时出错最多的地方**。规则只有一条：
**agent 用的路径在被测端，出报告用的路径在 hub。**

| 配置项 | 在哪台机器上 | 为什么 | 容器场景写什么 |
|---|---|---|---|
| `jacocoAgent` | **被测端** | 它只用来拼进 `-javaagent:` 参数串，jar 是被测 JVM 加载的 | 容器内路径，如 `/opt/jacoco/jacocoagent.jar` |
| `covhubAgent` | **被测端** | 同上，push 通道的第二个 `-javaagent:`（连 hub、断线重连） | 容器内路径，如 `/opt/jacoco/covhub-agent.jar` |
| `classDumpDir` | **被测端** | agent 把加载到的 class 落在这里 | 容器内路径，取的时候 `docker cp` / `kubectl cp` |
| `jacocoCli` | hub | hub 自己跑 `java -jar` 出报告 | hub 本机路径 |
| `dataDir` | hub | 采集产物全在这 | hub 本机路径 |
| `classfiles` | hub | 报告是 hub 出的，class 必须在 hub 上。用 `upload-classes --retarget` 会自动填 | hub 本机路径 |
| `sourcefiles` | hub | 兜底用：该版本没经 `upload-sources` 传过源码时才读，且只对当前版本生效 | hub 本机路径（独立部署一般不配） |
| `address` / `port` | 被测端的**对外**地址 | hub 连过去的目标。容器要写宿主机 IP + 映射出来的端口 | 宿主机 IP:映射端口 |
| `bindAddress` | 被测端的**监听**地址 | agent 在被测 JVM 里监听 | 一律 `0.0.0.0` |
| `collect.advertiseAddress` | **被测端能访问到的** hub 地址 | push 通道 agent 连回来用 | hub 的对外 IP / 域名，不是 `127.0.0.1` |

一个小验证：`jacocoAgent` 填的路径 hub 本机不存在也没关系 —— `agent-opts` 照样输出
正确的参数串，hub 自己只检查它要跑的 `jacocoCli`；只有 `fetch-agent`（从 hub 下载 agent）会因为找不到文件而 404。
`covhubAgent` 与 `fetch-covhub-agent` 同理。

### 1.3 网络放行清单

只有两条 TCP 连接需要打通，方向取决于通道：

| 通道 | 谁连谁 | 端口 | 谁开 | 认证 |
|---|---|---|---|---|
| **pull**（默认） | hub → 被测端 | 被测端的 agent 端口（默认 6300） | 被测端 | **无**，靠防火墙限制来源 |
| **push** | 被测端 → hub | hub 的收集端口（`collect.port`，默认 6400） | hub | **无**，靠防火墙限制来源 |
| 两者都要 | 发版节点 / 浏览器 → hub | hub 的 HTTP 端口（默认 8900） | hub | `serve.token` |
| 两者都要 | 被测端 → hub（可选） | 8900，`fetch-agent` / `fetch-covhub-agent` 下载 agent 用 | hub | `serve.token` |

**agent 端口和收集端口都没有认证**，谁连上都能拉数据、清零计数器。三条底线：

- 不暴露到公网
- 用安全组 / 防火墙把来源限定在 hub 与被测端所在网段
- 8900 一定配 `serve.token`（§2.3）

### 1.4 端口规划

**pull 通道下，一台宿主机上的多个服务必须用不同 agent 端口。** 提前定好，写进表里避免撞车：

| 服务 | 宿主机 | agent 端口 |
|---|---|---|
| order-service | 10.0.1.21 | 6300 |
| user-service | 10.0.1.21 | 6301 |
| pay-service | 10.0.1.22 | 6300 |

容器里的服务可以都用容器内 6300，映射到宿主机的不同端口即可（`-p 6301:6300`），
配置里 `port` 写宿主机那个。

push 通道不需要规划：所有服务都连 hub 的同一个 6400，靠 `sessionid`（= 服务名）区分。

### 1.5 命名规范：多环境、多服务

hub 里的服务名是所有东西的主键：配置项、`data/<service>/` 目录、API 的 `service=`
参数、push 通道的 `sessionid`、看板卡片。定了就别改 —— 改名等于换了一个服务，历史
数据留在旧目录里不再显示。

**一个 hub 管一个环境**是最省心的。要用一个 hub 管多个环境，用后缀区分：

```
order-service-sit
order-service-uat
```

两条配置各自独立，互不影响；发版流水线里传对应环境的名字即可。

服务名只用字母、数字、`-`、`_`、`.`，且不能以 `.` 或 `-` 开头 —— 它会出现在 URL 路径和目录名里。

---

## 2. 搭建 hub 与看板（一次性）

### 2.1 选一台机器

**只需要一台**，整个团队共用。要求：

- 能连到所有 pull 通道服务的 agent 端口；push 通道的被测端能连到它
- 装有 Python 3.12、java 8+ 和 git（hub 比对两版源码生成 diff 要用）
- 磁盘留出余量：`data/` 会持续增长（§8.2 有估算）

通常放测试环境的一台管理机。被测服务和发版节点都不在这台机器上跑任何 covhub
进程 —— 它们通过 HTTP 让这台机器干活。

**要部署的是两样东西**（2.3 起看板是独立交付物）：

| 交付物 | 是什么 | 装在哪 |
|---|---|---|
| **hub** | Python 包：控制 API + 定时采集 + push 收集端 + 报告目录 | 上面选的这台机器 |
| **看板前端** | 一堆静态文件（`web/dist`，已在版本库里，不用装 node） | nginx 之类的静态服务器；单机场景也可以让 hub 自己托管 |

两种摆法，步骤在 §2.5：

```
① 分离部署（默认）                      ② hub 自托管（单机够用）

  浏览器 → nginx ┬─ /            静态       浏览器 → hub:8900 ┬─ /        看板
                 └─ /api、/docs、报告 → hub                    └─ /api、报告
```

**不管哪种，浏览器看到的必须是同一个源。** 控制面的鉴权认 Cookie，hub 一个 CORS 头都不发 ——
把前端单独放到另一个域名下、让它跨域调 hub 的 API 是**不支持的**（浏览器会直接拦掉）。
要分域名就得把 hub 也反代到同一个域名下，nginx 模板就是这么写的。

### 2.2 部署 hub

```bash
sudo mkdir -p /opt/coverage-hub
sudo chown "$USER" /opt/coverage-hub
cd /opt/coverage-hub

git clone <本仓库> .                # covhub.py、covhub/、integration/、lib/ 下三个 jar、前端产物 web/dist 都在版本库里
python3 --version                   # 3.12
java -version                       # ≥ 8
pip3 install .                      # 依赖：FastAPI、uvicorn、SQLAlchemy、Alembic、pydantic、PyYAML、PyMySQL

python3 covhub.py init              # 生成 covhub.yaml 模板（--json 生成 JSON 版）
```

建一个空库（MySQL 8 为例；PostgreSQL 同理，驱动 `pip3 install '.[postgres]'`）：

```sql
CREATE DATABASE covhub CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE USER 'covhub'@'%' IDENTIFIED BY '<密码>';
GRANT ALL ON covhub.* TO 'covhub'@'%';
```

现成的脚本在 `docs/sql/`：`mysql-01-建库建用户.sql` 就是上面这几条；表默认由 hub 首次启动时自动建
（`database.autoUpgrade: true`）。公司里 DBA 不给应用账号 DDL 权限的话，用 `mysql-02-建表.sql` 手工建表、
账号只给 DML、配置里 `autoUpgrade: false`，详见 `docs/sql/README.md`。

`init` 生成的是带注释的模板，把 hub 级别的几项配好（**服务配置不在这个文件里**，它们在
数据库里，§3 用 `service add` 登记）：

```yaml
jacocoAgent: ./lib/jacocoagent.jar      # 被测端路径！容器场景改成容器内路径（§1.2）
covhubAgent: ./lib/covhub-agent.jar     # 同上。push 通道连 hub 用（Step 2）；不用 push 可以不管它
jacocoCli: ./lib/jacococli.jar
dataDir: ./data

database:
  url: mysql+pymysql://covhub:<密码>@<主机>:3306/covhub?charset=utf8mb4   # 也可用环境变量 COVHUB_DATABASE_URL
  autoUpgrade: true                     # 启动时自动建表 / 升级表结构

serve:
  port: 8900
  token: ""                             # 下一步填

watch:
  intervalSeconds: 300                  # 轮询间隔，也是断代时数据丢失的上界

collect:                                # 只有要用 push 通道才需要；不用就整段删掉
  port: 6400
  bindAddress: 0.0.0.0
  advertiseAddress: covhub.internal     # 被测端能访问到的 hub 地址
  dumpTimeoutSeconds: 20
```

相对路径一律相对配置文件所在目录解析，整个目录可以原样搬到别的机器。

> `jacocoAgent` 的默认值 `./lib/jacocoagent.jar` 只在「被测服务和 hub 同机、且工作
> 目录相同」时能用。绝大多数场景要改成被测端的绝对路径，例如
> `/opt/jacoco-lib/jacocoagent.jar`（裸机）或 `/opt/jacoco/jacocoagent.jar`（容器内）。
> 不同服务放在不同位置时，以多数为准，个别服务在注入时手工改参数串里的 jar 路径即可
> —— 参数串里只有这一项是可以手改的。`covhubAgent` 同理，通常和 `jacocoAgent` 放同一个目录。

`database.url` 留空则用配置文件旁边的 SQLite 文件 `covhub.db`——只适合单机试用。它故意
**不放在 `dataDir` 里**：那是看板的静态目录，放进去等于把整个库开放下载。

建表：

```bash
python3 covhub.py db upgrade
# 数据库结构已升到 0003（mysql+pymysql://covhub:***@10.0.0.6:3306/covhub?charset=utf8mb4）
```

`autoUpgrade: true` 时 `serve` 启动也会自动做这一步；关掉它则表结构不是最新时拒绝启动。

### 2.3 令牌

生成一串随机字符串，填进 `serve.token`：

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(24))"
```

这个令牌是 8900 的**唯一门禁**，控制 API 和静态报告目录都归它管。不配就是**任何能
连上 8900 的人都能拉数据、清零计数器、并下载 `data/` 底下的一切** —— 含 `artifacts/`
里线上跑的那份字节码（反编译即源码）、`exec/` 里不可再生的执行轨迹。启动日志里会
用一行 `[未设置 serve.token：写接口与 data/ 整个目录都对外敞开]` 提醒。

记下来，发版节点和浏览器都要用：

| 场景 | 怎么带 |
|---|---|
| 浏览器看看板 | 打开看板，在弹出的输入框里填一次。前端拿它调 `POST /api/login` 换一个 `HttpOnly` Cookie，之后点报告、翻历史版本都不必再带 |
| 直接分享报告链接 | 在地址后加 `?token=<令牌>`，hub 种下 Cookie 再 302 跳回干净地址（给没打开过看板的人发 `jacoco.xml` 链接时用） |
| `curl` / 流水线 | `-H "X-Covhub-Token: <令牌>"` |
| `covhub-client.sh` | 设环境变量 `COVHUB_TOKEN`，脚本自己加头 |

也可以不写进配置文件，改给 hub 进程设环境变量 `COVHUB_TOKEN` —— 配置文件要进配置
中心、不想让令牌落盘时用这种。

### 2.4 起服务

一个进程包含全部三件事：看板、控制 API、定时采集。**push 通道还额外要求收集端和
采集在同一进程**，所以一律带 `--with-watch`：

```bash
nohup python3 covhub.py serve --with-watch --port 8900 > covhub.log 2>&1 &
```

启动日志（走 stderr）应该长这样：

```
[10:00:01] 数据库：mysql+pymysql://covhub:***@10.0.0.6:3306/covhub?charset=utf8mb4
[10:00:01] push 收集端已监听 0.0.0.0:6400（等待被测端的 agent 连入）   ← 配了 collect.port 才有
[10:00:01] 采集线程已启动，每 300 秒轮询一次
[10:00:01] covhub 2.6.0 已启动： http://127.0.0.1:8900/  （根目录 /opt/coverage-hub/data）
[10:00:01] 控制 API： http://127.0.0.1:8900/api/health
[10:00:01] 看板： 由外部托管（未配 serve.webDir，本进程只发 API 与报告目录）
```

**最后一行说的就是看板归谁**（§2.5 那两种形态）：配了 `serve.webDir` 时它会变成
`看板： http://127.0.0.1:8900/  （serve.webDir=/opt/covhub/web）`；如果配了却指向一个
没有 `index.html` 的目录（拷贝漏了、路径写错），这里会是一行 `!` 开头的告警 ——
那种坏法很隐蔽：API 一切正常，只有看板 404。

第一行如果是 `sqlite:///…`，说明 `database.url` 没生效 —— 生产上忘配环境变量静默跑在
SQLite 上是常见事故。最后一行末尾如果多了 `[未设置 serve.token：……]`，回 §2.3。

**只能单进程**（uvicorn 单 worker，`serve` 已写死）：push 收集端握着长连接、采集线程和
API 共用一把进程锁，多 worker 就是多份收集端抢端口、多份采集重复取数。别用 gunicorn。

生产化做成一个 systemd unit：

```ini
# /etc/systemd/system/covhub.service
[Unit]
Description=covhub —— 覆盖率看板 / 控制 API / 采集
After=network.target

[Service]
WorkingDirectory=/opt/coverage-hub
ExecStart=/usr/bin/python3 /opt/coverage-hub/covhub.py serve --with-watch --port 8900
Restart=always
RestartSec=5
# 令牌不想写进配置文件就放这里
# Environment=COVHUB_TOKEN=xxxx

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now covhub
sudo journalctl -u covhub -f          # 看日志
```

> 采集轮询和 API 在同一个进程里，写操作会互相排队 —— 这正是要的：结算和轮询不会
> 打架。想拆成两个进程也行（`serve` 不带 `--with-watch`，另起一个 `watch`），但那样
> 就有两个进程在写同一份数据，且 **push 通道在这种拆法下不工作**（连接握在 `serve`
> 进程手上，`watch` 进程够不着）。只在你确定不用 push、且采集耗时确实拖慢了 API 时
> 才这么拆。

### 2.5 部署看板前端

前端产物**已经在版本库里**（`web/dist`，改前端的人在开发机构建好一起提交），所以这一步
不需要 node、不需要联网装依赖 —— 就是把一个目录放到能被 HTTP 服务到的地方。

#### 方式一：nginx（默认，推荐）

```bash
# 在 nginx 那台机器上
sudo mkdir -p /opt/covhub-web
sudo cp -r /opt/coverage-hub/web/dist/* /opt/covhub-web/      # 或者从别处 scp 过来
sudo cp /opt/coverage-hub/integration/nginx/covhub.conf /etc/nginx/conf.d/
```

模板放在 nginx 的 `http` 配置块内。访问日志使用不含查询参数和 Referer 的 `covhub` 格式。
如果日志目录不是 `/var/log/nginx/`，请调整 `access_log` 路径。再按部署环境修改域名与后端地址。

```nginx
server_name covhub.internal;          # ① 改成你的域名 / IP
...
proxy_pass http://127.0.0.1:8900;     # ② hub 不在同一台机器就改成 http://<hub 的内网地址>:8900
```

第 ② 处在模板里出现了四次（`/api/`、`/docs`、`/swagger/`、报告目录各一次），一起改。

```bash
sudo nginx -t && sudo systemctl reload nginx
```

模板里已经配好的四类路径，改的时候别漏（少一条看板就是半瘫）：

| 路径 | 归谁 | 说明 |
|---|---|---|
| `/`、`/assets/*` | nginx | 看板本身。`assets/` 带 hash，长缓存；`index.html` 不缓存 |
| `/api/*` | hub | 控制 API。`client_max_body_size 200m`（上传接口走原始正文）、`proxy_read_timeout 300s`（predeploy 要跑 jacococli） |
| `/docs`、`/swagger/*` | hub | 内置接口文档 |
| `/<服务>/(current\|versions\|unit\|artifacts\|diff)/` | hub | JaCoCo 报告、`jacoco.xml`、class 产物、diff |

三个**容易踩的坑**：

- **别在 nginx 层再加一套 basic auth。** hub 的令牌 Cookie 流程会被打断。访问控制统一用
  `serve.token`（§2.3）。
- **`location /` 不要回落 `index.html`。** 模板用的是 `try_files $uri $uri/ =404`：看板走
  hash 路由（`#/projects/xxx`），服务端只会收到 `/`，根本不需要 history 回落；而一旦回落，
  `covhub-client.sh`、Jenkins 库那些 `curl -sSf` 取报告的请求就会拿到 200 的 HTML 而不是失败信号。
- **hub 的 8900 不必对浏览器开放**，但**必须对发版节点和流水线开放** —— 它们直接打
  `/api/*`（`COVHUB_URL`），不经过 nginx。

#### 方式二：hub 自己托管（单机、懒得装 nginx）

把产物拷到 hub 机器上，配置里指过去，一个端口全包：

```bash
sudo mkdir -p /opt/covhub/web
sudo cp -r /opt/coverage-hub/web/dist/* /opt/covhub/web/
```

```yaml
serve:
  port: 8900
  token: "<令牌>"
  webDir: /opt/covhub/web      # 相对路径按 covhub.yaml 所在目录解析
```

**不用重启** —— 静态路由每个请求都重读配置文件，改完刷新浏览器就生效（`serve.port` 那种
才需要重启）。这就回到 covhub 2.2 及以前的形态：`http://<hub>:8900/` 就是看板，报告、API
全在同一个端口下。

> 留空 `webDir` 就是纯后端形态 —— 打开 `http://<hub>:8900/` 会看到一页说明（告诉你 API 和
> 文档在哪），**那是对的，不是部署坏了**。

#### 以后怎么换版本

前端是纯静态文件，**换版本就是覆盖一遍目录，不用重启 hub**：

```bash
cd /opt/coverage-hub && git pull
sudo cp -r web/dist/* /opt/covhub-web/        # 或 /opt/covhub/web
```

文件名带 hash，浏览器不会拿到半新半旧的缓存；`index.html` 本身配的是不缓存。

### 2.6 验证

**第一步：hub 本身**（在 hub 那台机器上，直连 8900，不经过 nginx）

```bash
curl -s http://127.0.0.1:8900/api/health
# {"ok": true, "version": "2.6.0", "services": [...]}

curl -s http://127.0.0.1:8900/order-service/current/jacoco.xml
# {"ok": false, "error": "..."}  ← 401，说明令牌生效了；返回 404 或文件内容都说明没生效

curl -s -H "X-Covhub-Token: <令牌>" http://127.0.0.1:8900/api/status
# {"ok": true, "services": []}

curl -s -o /dev/null -w '%{http_code}
' http://127.0.0.1:8900/docs
# 200 —— 接口文档不要令牌，资源在 Python 包里，不依赖前端

python3 covhub.py status
# 服务                   连通     指令%     分支%     版本       最后更新
# ------------------------------------------------------------------------------
```

**第二步：看板**（从浏览器能到的地址打，分离部署就是 nginx 的地址）

```bash
HUB=http://covhub.internal        # 自托管形态就写 http://<hub>:8900

curl -s $HUB/ | grep -o '<title>.*</title>'
# <title>coverage-hub 覆盖率看板</title>   ← 出现「covhub」说明页 = 前端没部署好（见下表）

curl -s -o /dev/null -w '%{http_code}
' $HUB/api/health
# 200 —— 反代通了。404 说明 nginx 少了 /api/ 那条 location

curl -si -X POST -H "X-Covhub-Token: <令牌>" $HUB/api/login | grep -i set-cookie
# set-cookie: covhub_token=...; HttpOnly; Path=/; SameSite=lax
```

**第三步：浏览器**。打开看板应能看到一个空面板；配了令牌的话会弹输入框，填一次
（前端拿它调 `POST /api/login`）换到 Cookie，之后 API 和报告链接都放行。

对不上时照这张表查：

| 现象 | 多半是 |
|---|---|
| 打开是一页写着「covhub」的说明 | 你打的是 hub 的 8900，而它没配 `webDir`（纯后端形态）。看板在 nginx 那边 |
| 404 / 白屏 | `web/dist` 没拷到 nginx 的 `root` 目录，或 `root` 写错 |
| 看板出来了，但每块数据都报错 | nginx 少了 `/api/` 的 location，或 `proxy_pass` 的 hub 地址不通 |
| 数据正常，点「JaCoCo 报告」404 | 少了报告目录那条 `location ~ ^/[^/]+/(current\|versions\|unit\|artifacts\|diff)/` |
| 填了令牌还是一直弹输入框 | Cookie 没种上：检查是不是跨域访问的（前端和 hub 不同源），或 nginx 吞了 `Set-Cookie` |
| 上传单测 XML 报 413 | nginx 的 `client_max_body_size` 没调大（模板里是 200m） |

### 2.7 把客户端脚本发给各团队

```bash
# 发版节点 / 被测机器上，只要这一个脚本 + curl
sudo cp integration/covhub-client.sh /opt/bin/covhub-client.sh
sudo chmod +x /opt/bin/covhub-client.sh
```

用之前设两个环境变量：

```bash
export COVHUB_URL=http://<hub>:8900
export COVHUB_TOKEN=<serve.token>
/opt/bin/covhub-client.sh health
# {"ok": true, ...}
```

脚本是 POSIX `sh`，任何 Linux 都能跑。它的每个子命令都对应 hub 的一个 HTTP 接口，
**hub 返回非 2xx 时一律非零码退出** —— 放进 `set -e` 的部署脚本里，出错就会停下来。

子命令一览（`covhub-client.sh` 不带参数也会打印）：

```
health                                         存活探测
status [service]                               连通性与最新覆盖率
agent-opts <service>                           打印 -javaagent 参数串（push 通道是空格隔开的两个）
fetch-agent [目标路径]                          下载 jacocoagent.jar（默认存到 ./jacocoagent.jar）
fetch-covhub-agent [目标路径]                   下载 covhub-agent.jar（push 通道用，默认存到 ./covhub-agent.jar）
dump <service>                                 拉一次快照（累加）
predeploy <service> [version] [--allow-missing] 结算归档，停服之前调
report <service>                               用已有 exec 重出报告
diagnose <service> [version]                   exec 与 class 指纹是否对得上
retarget <service> <version> [classfiles,...]  改配置里的版本与 class 路径
upload-classes <service> <version> <包> [--retarget]  上传 class 产物
upload-sources <service> <version> [包] [--base <基线版本>] [--no-diff]
                                               上传该版本源码（不给包就在当前 git 仓库里打），hub 顺带比对基线版本生成 diff
fetch-classes <service> <version> <目标目录>     取回某版本的 class 产物
wait-online <service> [超时秒数，默认 120]       等新实例的 agent 就绪
unit-coverage <service> <version> <jacoco.xml> [--group 模块]   构建流水线：送单测报告
diff <service> <version> --from-sources [--base <基线版本>]   让 hub 比对两版已上传的源码生成 diff（指定基线 / 重做）
diff <service> <version> <diff文件> --base <基线commit> [--head <本次>]   送流水线自己算的 git diff
last-version <service> [--plain]               上一次结算的版本与其 diff 的 head（自己算 git diff 时定基线）
recompute <service> [version]                  按已有 diff 重算新增代码覆盖
```

环境变量除 `COVHUB_URL` / `COVHUB_TOKEN` 外还有 `COVHUB_TIMEOUT`（单次请求最长秒数，默认 600，
predeploy 大服务要几分钟）、`COVHUB_CONNECT_TIMEOUT`（默认 10）和 `COVHUB_POLL_INTERVAL`（`wait-online` 的轮询
间隔秒数，默认 5）。退出码：0 成功、1 hub 返回非 2xx（业务失败，响应体的 `log` 里有原因）或 `wait-online` 超时、2 连不上 hub 或参数错。只有 GET 会自动重试，`dump` / `predeploy`
这类会改状态的不重试。

---

## 3. 接入一个服务（每个服务各做一遍）

下面以 `order-service` 为例，按**实际能执行的顺序**走：先在 hub 配置里登记 → 被测端
取 agent 和参数串 → 注入并启动 → 把 class 送回 hub → 验证。

### Step 1 · 确认前提

三个条件，缺一个就接不了：

- [ ] 服务是 JVM 应用，且**能设置环境变量或 JVM 参数**
- [ ] 网络能通：pull 通道 hub 能连到被测端的 agent 端口；连不通就改 push 让被测端连回来（Step 2）
- [ ] 能在被测机器上执行一条命令（打包一个目录并 curl 上传）

**不需要拿到构建产物。** v1.1.0 起 class 由 agent 自己落盘（`classDumpDir`），出报告用的
就是运行时那一份 —— 指纹必然匹配，不需要被测项目的构建流水线配合。

只有一种情况还要构建侧配合：想在报告里**下钻到源码行**、在看板上看新增代码的整个文件，
得让流水线按版本把源码传给 hub（Step 8，一条命令）。只看类和方法级别的覆盖数字则不需要。

### Step 2 · 选通道

| | pull（默认） | push |
|---|---|---|
| 方向 | hub 主动连 agent | agent 主动连回 hub |
| agent 输出 | `output=tcpserver` | `output=none` + `covhub-agent.jar`（两个 `-javaagent`） |
| 被测端要开端口 | 要（6300） | 不要 |
| hub 不在 / 重启时 | 被测服务不受影响，hub 回来后接着拉 | 被测服务不受影响，`covhub-agent` 后台重连 |
| 多副本 | 每个副本要配一条 | 天然汇聚，扩缩容不用改配置 |
| 断代检测抓的是 | 进程重启（自动结算上一周期） | 混版本（只告警不结算） |
| CLI 单独跑 `status` | 能看到 | 看不到（显示 `?`，要看 API 或看板） |
| 适合 | 单实例、裸机、hub 能访问被测端 | K8s、容器网络只出不进、跨防火墙只有单向可达、多副本自动扩缩 |

拿不准就用 pull；K8s 多副本直接用 push。**通道只在 hub 配置里定**（`channel:`），
被测端的注入方式两者完全一样，参数串由 `agent-opts` 自动切换。

> **push 通道多一个 jar。** JaCoCo 自带的 `output=tcpclient` 启动时连不上 hub 会让被测 JVM 直接
> 起不来，hub 重启后也不会重连。所以 hub 配了 `covhubAgent`（`init` 的模板默认带）时，push 服务的
> 参数串是两个 `-javaagent`：JaCoCo 只插桩（`output=none`），`covhub-agent.jar` 负责连 hub ——
> 连不上就后台重试，断了自己连回来，任何失败都不影响被测应用。被测端要多放这一个 jar
> （`fetch-covhub-agent`）。删掉 `covhubAgent` 那一行则退回 `output=tcpclient`。

### Step 3 · 在 hub 上登记这个服务

服务配置在数据库里，用 CLI 登记（在 hub 本机；也可以用 `POST /api/services`，字段名一样）。
先建项目（可选，看板按它分组），再登记服务。项目也可以在看板「项目总览 → 新建项目」里建，
服务归入哪个项目可以事后在项目面板「添加服务」里勾选 —— 登记时不给 `--project` 的服务会进「未分组」
（已属于别的项目的服务要先移出，`service update <svc> --no-project` 或面板里「移出」，再归入新项目）：

```bash
python3 covhub.py project add shop --title "商城"

python3 covhub.py service add order-service \
    --project shop \
    --version 1.4.2 \
    --address 10.0.1.21 --port 6300 --bind-address 0.0.0.0 \
    --includes 'com.example.order.*' \
    --class-dump-dir /tmp/covhub-classes/order-service \
    --classfiles ./data/order-service/artifacts/1.4.2 \
    --report-excludes 'com/example/order/**/dto/**' 'com/example/order/*/mapper/**'
```

字段多的话写成一个 YAML 文件再 `--from-file`（`python3 covhub.py service template` 打印模板，
仓库里的 `service.example.yaml` 是同一份）：

```yaml
name: order-service
project: shop
version: "1.4.2"          # 版本号一律加引号，裸写的 1.4 会被读成数字
channel: pull
address: 10.0.1.21        # pull：hub 连过去的地址（被测服务所在主机的对外地址）
port: 6300                # pull：agent 端口（容器场景是映射到宿主机的那个）
bindAddress: 0.0.0.0      # pull：agent 在被测端监听的地址
includes:
  - com.example.order.*
classDumpDir: /tmp/covhub-classes/order-service     # 被测端路径
classfiles:               # 可以先不填（或随便填一个），Step 7 upload-classes --retarget 会自动改
  - ./data/order-service/artifacts/1.4.2
reportExcludes:
  - com/example/order/**/dto/**
```

```bash
python3 covhub.py service add order-service --from-file order-service.yaml
python3 covhub.py service show order-service        # 看入库结果
python3 covhub.py service update order-service --version 1.4.3   # 改单个字段
```

push 通道去掉 `address` / `port` / `bindAddress`（hub 配置里要有 `collect` 段）：

```bash
python3 covhub.py service add order-service --channel push --includes 'com.example.order.*' \
    --class-dump-dir /tmp/covhub-classes/order-service --classfiles ./data/order-service/artifacts/1.4.2
```

拼错的字段名会直接报错（不会像 YAML 那样静默失效）；pull 通道不给 `address` / `port` 也会报错。

**配置每次请求、每轮轮询都重读**，改完不用重启 hub。

#### 字段逐项说明

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | 是 | 主键，见 §1.5。`api`、`assets`、`index.html`、`favicon.ico`、`agent.jar`、`docs`、`swagger` 是保留名（不区分大小写） |
| `project` | 否 | 所属项目名，看板按它分组；先 `project add` |
| `version` | 建议 | 当前在线版本。`predeploy` 不带版本号时用它做归档目录名；pull 通道还会作为 agent 的 `sessionid`。发版流水线里的 `retarget` / `upload-classes --retarget` 会自动更新它 |
| `channel` | 否 | `pull`（默认）或 `push` |
| `address` / `port` | pull 必填 | hub 连过去的目标。push 不需要 |
| `bindAddress` | 否 | agent 监听地址，默认 `0.0.0.0`。容器 / 跨机**必须** `0.0.0.0`；只有 hub 与服务同机时才可以 `127.0.0.1` |
| `includes` | 强烈建议 | 传给 agent，决定**哪些类插桩**。类名用 `.` 分隔，`*` 匹配任意字符（含 `.`），`?` 匹配一个字符。多项工具会用 `:` 拼起来。**不配就插桩所有类**，把 Spring、MyBatis 全插一遍，启动慢几倍还撑大 exec |
| `excludes` | 否 | 同上，反向。被排除的类连数据都不产生，**事后找不回**，改了要重启服务 |
| `classDumpDir` | 强烈建议 | **被测端**路径。agent 把加载到的每个 class 落在这里，文件名自带指纹（`OrderService.3f2a91c4e8b70d15.class`）。不配就得靠构建期归档 class，见 §6 |
| `classfiles` | 否（出报告前必须有） | **hub 上**出报告用的 class 目录（可多个），必须是运行中那一份产物。登记时可以不填，走 `upload-classes --retarget` 会自动填成 `data/order-service/artifacts/<版本>/` |
| `sourcefiles` | 否 | **hub 本机**的源码根目录（`src/main/java` 那一级）。只在该版本没 `upload-sources` 时兜底，且只对当前版本生效；独立部署用 Step 8 的上传即可 |
| `reportExcludes` | 否 | 报告端过滤，Ant 路径风格用 `/`：`**` 跨目录、`*` 不跨目录。只影响统计口径，改了跑一次 `report` 即可 |
| `sourceEncoding` | 否 | 默认 `UTF-8`。源码页乱码时看这里 |
| `dumpRetry` | 否 | 默认 3。传给 `jacococli dump --retry`，服务刚起来端口还没监听时多试几次 |

#### `includes` 怎么定

原则：**只插桩自己写的业务代码**。看被测服务的顶层包名：

```bash
# 从 jar 里看包结构，取最短的公共前缀
unzip -l order-service.jar | grep 'BOOT-INF/classes/com/' | awk '{print $4}' | cut -d/ -f3-5 | sort -u | head
# com/example/order/
```

写成 `com.example.order.*`。多个顶层包就写多条：

```yaml
includes:
  - com.example.order.*
  - com.example.common.*
```

范围开太大的代价不只是启动慢：exec 变大、每轮采集变慢、报告分母被框架类撑大。
范围开太小则漏掉的类**事后补不回来**。宁可稍大，再用 `reportExcludes` 收口径。

#### `excludes` 与 `reportExcludes` 的区别

| | `excludes` | `reportExcludes` |
|---|---|---|
| 作用点 | agent，采集阶段 | hub，出报告阶段 |
| 效果 | 不插桩，**数据根本不产生** | 只从统计里剔除 |
| 改了之后 | 重启服务才生效 | `covhub-client.sh report <svc>` 重出即可 |
| 语法 | 类名，`.` 分隔，`com.example.order.dto.*` | Ant 路径，`/` 分隔，`com/example/order/**/dto/**` |
| 典型用途 | 排除第三方库、生成代码（`*.protobuf.*`） | 排除 dto / mapper / config 这类不想算进覆盖率的 |

拿不准就先只配 `reportExcludes` —— 采集时全都要，统计口径事后再调。

### Step 4 · 被测机器上取 agent 和参数串

**这台机器不需要装 covhub**，只需要 `covhub-client.sh` + curl：

```bash
export COVHUB_URL=http://<hub>:8900
export COVHUB_TOKEN=<serve.token>

sudo mkdir -p /opt/jacoco-lib
covhub-client.sh fetch-agent /opt/jacoco-lib/jacocoagent.jar
# [covhub] 已下载 agent -> /opt/jacoco-lib/jacocoagent.jar

covhub-client.sh agent-opts order-service
# -javaagent:/opt/jacoco-lib/jacocoagent.jar=output=tcpserver,address=0.0.0.0,port=6300,includes=com.example.order.*,classdumpdir=/tmp/covhub-classes/order-service,sessionid=1.4.2
```

push 通道的服务（hub 配了 `covhubAgent`）要多取一个 jar，参数串是**空格隔开的两个** `-javaagent`，
整串一起塞进 `JAVA_TOOL_OPTIONS`：

```bash
covhub-client.sh fetch-covhub-agent /opt/jacoco-lib/covhub-agent.jar
# [covhub] 已下载 covhub-agent -> /opt/jacoco-lib/covhub-agent.jar

covhub-client.sh agent-opts order-service
# -javaagent:/opt/jacoco-lib/jacocoagent.jar=output=none,includes=com.example.order.*,excludes=covhub.agent.*:org.jacoco.agent.rt.*,classdumpdir=/tmp/covhub-classes/order-service,sessionid=order-service -javaagent:/opt/jacoco-lib/covhub-agent.jar=address=covhub.internal,port=6400,idle=900
```

参数串里各段的含义：

| 段 | 来自配置 | 说明 |
|---|---|---|
| `-javaagent:<路径>` | `jacocoAgent` | 被测端的 jar 路径。不对就改配置，或**只改这一段** |
| `output=tcpserver` / `none` / `tcpclient` | `channel` | 通道。pull 是 `tcpserver`；push 是 `none`（连 hub 交给第二个 agent），没配 `covhubAgent` 时是 `tcpclient` |
| `address` / `port` | pull：`bindAddress` / `port`；push：`collect.advertiseAddress` / `collect.port` | 两个通道里含义相反：pull 是自己监听在哪，push 是连去哪（push 下这两项在第二个 `-javaagent` 里） |
| 第二个 `-javaagent:<路径>` | `covhubAgent` | 只有 push 通道有。被测端的 `covhub-agent.jar` 路径 |
| `idle` | `watch.intervalSeconds` × 3，不低于 180 | 只有 push 通道有。这么多秒没收到 hub 的指令就当连接已死、重连 |
| `includes` / `excludes` | 同名 | 多项用 `:` 拼。push 下 `excludes` 末尾会自动追加两条（`covhub.agent.*`、`org.jacoco.agent.rt.*`），免得 agent 自己被算进覆盖率 |
| `classdumpdir` | `classDumpDir` | 落盘目录 |
| `sessionid` | pull：`version`；push：`name` | push 通道靠它认领连接，**不能手改** |

> **参数串不要手写。** 手写最容易漏掉 `classdumpdir`（报告全红）或改错 `sessionid`
> （push 认领失败）。一律 `agent-opts` 生成，只有 jar 路径那一段允许按被测端实际位置改。

### Step 5 · 注入 agent

按部署方式选一种。**共同点只有一条：把参数串设成目标 JVM 的 `JAVA_TOOL_OPTIONS`。**
JVM 启动时会自动读这个环境变量，`java -jar`、Spring Boot、Tomcat、`run-java.sh`、
K8s 都认，不用关心服务是怎么启动的。

#### A. 裸机 / systemd

用 drop-in 片段，原始 unit 文件不动，撤下时删掉这个文件即可：

```bash
sudo mkdir -p /etc/systemd/system/order-service.service.d
sudo tee /etc/systemd/system/order-service.service.d/covhub.conf <<EOF
[Service]
Environment="JAVA_TOOL_OPTIONS=$(covhub-client.sh agent-opts order-service)"
EOF
sudo systemctl daemon-reload
sudo systemctl restart order-service
```

#### B. Docker

```bash
docker run -d --name order-service \
  -v /opt/jacoco-lib:/opt/jacoco:ro \
  -e JAVA_TOOL_OPTIONS="$(covhub-client.sh agent-opts order-service)" \
  -p 8080:8080 \
  -p 6300:6300 \
  myrepo/order-service:1.4.2
```

三个必须注意的点：

1. agent jar 要**挂进容器**，且 hub 配置里 `jacocoAgent` 要写**容器内路径**（`/opt/jacoco/jacocoagent.jar`）—— agent 是在容器里被加载的。push 通道的 `covhubAgent` 同理，两个 jar 放同一个目录一起挂进去
2. `classDumpDir` 同理是容器内路径，取的时候 `docker cp`
3. pull 通道下 `bindAddress` 必须 `0.0.0.0`，且 **6300 要映射出来**；push 通道这两条都不需要

#### C. docker compose

不改原始 compose 文件，加一个 override：

```yaml
# docker-compose.covhub.yml
services:
  order-service:
    environment:
      # 值用 covhub-client.sh agent-opts order-service 生成后贴进来
      JAVA_TOOL_OPTIONS: >-
        -javaagent:/opt/jacoco/jacocoagent.jar=output=tcpserver,address=0.0.0.0,port=6300,includes=com.example.order.*,classdumpdir=/tmp/covhub-classes/order-service,sessionid=1.4.2
    volumes:
      - /opt/jacoco-lib:/opt/jacoco:ro
    ports:
      - "6300:6300"                # push 通道不需要这一行
```

```bash
docker compose -f docker-compose.yml -f docker-compose.covhub.yml up -d order-service
```

#### D. Kubernetes

先给 Deployment 加 initContainer 把 agent jar 拷进共享卷（一次性改造，不必自己维护
带 jar 的镜像）：

```yaml
spec:
  template:
    spec:
      volumes:
        - name: jacoco
          emptyDir: {}
        - name: covclasses               # classdumpdir 落盘用，取完即弃
          emptyDir: {}
      initContainers:
        - name: fetch-agent
          image: curlimages/curl:latest
          # 两个 jar：JaCoCo agent + push 通道连 hub 用的 covhub-agent（pull 通道只要第一个）
          command: ["sh","-c","curl -sSf -H 'X-Covhub-Token: $(COVHUB_TOKEN)' -o /shared/jacocoagent.jar http://covhub.internal:8900/api/agent.jar && curl -sSf -H 'X-Covhub-Token: $(COVHUB_TOKEN)' -o /shared/covhub-agent.jar http://covhub.internal:8900/api/covhub-agent.jar"]
          env:
            - name: COVHUB_TOKEN
              valueFrom: { secretKeyRef: { name: covhub, key: token } }
          volumeMounts:
            - { name: jacoco, mountPath: /shared }
      containers:
        - name: order-service
          volumeMounts:
            - { name: jacoco,     mountPath: /opt/jacoco }
            - { name: covclasses, mountPath: /tmp/covhub-classes }
          ports:
            - { containerPort: 8080 }
```

之后注入环境变量（K8s 下推荐 push 通道，不用暴露 6300、不用 Service 固定地址、多副本天然汇聚；
hub 不在时 Pod 照常启动，hub 重启后各副本自己连回来）：

```bash
kubectl -n prod set env deployment/order-service \
  JAVA_TOOL_OPTIONS="$(covhub-client.sh agent-opts order-service)"
kubectl -n prod rollout status deployment/order-service
```

push 通道的参数串里有空格（两个 `-javaagent`），上面的双引号不能省。

坚持用 pull 的话，每个 Pod 是独立采集目标，需要 Service 暴露到固定地址，或干脆固定单副本。

#### E. 直接 `java -jar` / 启动脚本 / Tomcat

```bash
export JAVA_TOOL_OPTIONS="$(covhub-client.sh agent-opts order-service)"
java -jar order-service.jar               # 或 ./start.sh、catalina.sh run，都认这个变量
```

Tomcat 部署 WAR 时也一样，环境变量放在 `setenv.sh` 或调用 `catalina.sh` 的 shell 里
即可，不必动 `CATALINA_OPTS`。

#### 已有 `JAVA_TOOL_OPTIONS` 或其他 `-javaagent` 怎么办

`JAVA_TOOL_OPTIONS` 里可以放多个参数，空格分隔；多个 `-javaagent` 也可以共存
（SkyWalking、Arthas、Pinpoint 之类都常见）：

```bash
export JAVA_TOOL_OPTIONS="-javaagent:/opt/skywalking/skywalking-agent.jar $(covhub-client.sh agent-opts order-service) -Xmx2g"
```

两点注意：

- pull 通道的参数串里没有空格；**push 通道是空格隔开的两个 `-javaagent`**。两种都一样：整个变量值用双引号包住，
  别拆开、别调换顺序（`jacocoagent.jar` 在前，`covhub-agent.jar` 在后）
- 另一个 agent 如果也会改写字节码（APM 类基本都会），把 JaCoCo 的 `-javaagent` 放在**它前面**，
  让 JaCoCo 先插桩原始 class；否则 JaCoCo 看到的是被 APM 改过的 class，指纹会和 classdumpdir
  里落盘的对不上。`covhub-agent.jar` 不改字节码，它和 APM agent 谁先谁后无所谓

### Step 6 · 起服务后：确认 agent 挂上了

在被测机器上做三个检查，**每一个都能在 hub 那边看到数据之前定位问题**：

```bash
# 1. JVM 认到了环境变量 —— 启动日志（stderr）第一行会多出这个
docker logs order-service 2>&1 | head -1       # 或 journalctl -u order-service | head
# Picked up JAVA_TOOL_OPTIONS: -javaagent:/opt/jacoco/jacocoagent.jar=output=tcpserver,...

# 2. pull 通道：agent 端口在监听
ss -lnt | grep 6300                            # 容器里：docker exec order-service sh -c 'cat /proc/net/tcp' 看 189C（=6300 的十六进制）
# LISTEN 0 50 *:6300 *:*

# 2'. push 通道：covhub-agent 连上 hub 了（它的日志是英文的，前缀固定）
docker logs order-service 2>&1 | grep '\[covhub-agent\]'
# [covhub-agent] started (1.0), collector covhub.internal:6400
# [covhub-agent] connected to covhub.internal:6400
#   只有 cannot reach ... retrying in background 而没有 connected to：hub 没起或地址不通，
#   应用本身不受影响，通了会自己连上（§9 排障表）

# 3. classDumpDir 有文件了（包名目录 + 带指纹的文件名）
ls /tmp/covhub-classes/order-service/com/example/order | head -3
# OrderApplication.a3f9c2e1b7d04568.class
# OrderApplication$Config.9b1e4d7f2c3a8056.class
```

三个检查都过了才进下一步。任何一个不过，看 §9 对应的条目。

> `Picked up JAVA_TOOL_OPTIONS:` 这一行是 JVM 打到 stderr 的，某些日志采集规则会把它当
> 错误告警 —— 提前跟运维说一声。

### Step 7 · 把 class 送到 hub

出报告要有 class，而且必须是**产生这批 exec 的那一份**。agent 已经把它们落在
`classDumpDir` 里了，打包传给 hub：

```bash
# 裸机 / systemd
tar czf cls.tgz -C /tmp/covhub-classes/order-service .

# Docker
docker cp order-service:/tmp/covhub-classes/order-service ./cls && tar czf cls.tgz -C ./cls .

# K8s（多副本是同一份产物，随便挑一个 Pod）
POD=$(kubectl -n prod get pod -l app=order-service -o name | head -1)
kubectl -n prod cp "${POD#pod/}:/tmp/covhub-classes/order-service" ./cls && tar czf cls.tgz -C ./cls .

covhub-client.sh upload-classes order-service 1.4.2 cls.tgz --retarget
# {"ok": true, "service": "order-service", "version": "1.4.2", "path": "/opt/coverage-hub/data/order-service/artifacts/1.4.2", "classes": 1832, "retarget": "[10:20:11] order-service -> version=1.4.2 classfiles=['/opt/coverage-hub/data/order-service/artifacts/1.4.2']\n"}

rm -rf cls cls.tgz
```

`--retarget` 会顺手把 hub 配置里该服务的 `version` 和 `classfiles` 指向这份产物 ——
Step 3 里 `classfiles` 随便填的那个值到这里被自动纠正。两台机器之间不需要 NFS、
不需要 scp 免密。

几个要点：

- **什么时候传**：服务起来、**主要的类都加载过之后**。JaCoCo 是在类加载时落盘，服务刚
  起来只加载了启动路径上的类，冷门业务类要等第一次被调到才落盘。**但这不影响正确性**：
  没落盘的类 exec 里也没有它的数据，报告里只是不出现。发版流水线里在 `wait-online`
  之后传一次即可；想让报告分母更完整，跑一遍冒烟测试再传
- **换了版本必须重新传**（`predeploy` → 部署 → `upload-classes --retarget`，§5）
- **传完就删被测端那份**，别让它一直占磁盘。用 `includes` 收窄范围后，典型服务在几十 MB 量级
- 包里的**顶层目录会自动剥掉**：`tar czf cls.tgz cls/` 和 `tar czf cls.tgz -C cls .` 两种打法都行
- 支持 `tar.gz` 和 `zip`；返回体里 `"classes": 0` 说明打包方式不对（hub 日志里会有「包里一个 .class 都没有」），检查包里是不是真有 `.class`
- **动态生成的类也在里面** —— Spring AOP、MyBatis 代理这类构建产物里根本没有的类，只有 agent 见过

> **仍然想走构建期归档？** 也支持：构建流水线打包 `target/classes` 后同样用
> `upload-classes` 传上来即可（`Jenkinsfile.build` 里有现成的一步）。两份传的是同一个
> `artifacts/<版本>/` 目录，**后传的整份覆盖先传的**，hub 不会自动挑；想以 classdumpdir 那份
> 为准（它才是运行时真相），就让它最后传。

日后要在别处用某个版本的 class（重出报告、比对）时，从 hub 取回来即可，本机不必囤：

```bash
covhub-client.sh fetch-classes order-service 1.4.2 ./classes-1.4.2
```

### Step 8 · 可选：让报告能下钻到源码行

hub 上没有源码时，报告到方法级别为止，类页面显示「Source file ... was not found」；看板的
「新增代码」也只有行号。hub 是独立部署的，**不去拉代码仓库** —— 由构建流水线按版本把源码传上来。
在构建这一版的同一个 checkout 里（行号才对得上）：

```bash
covhub-client.sh upload-sources order-service 1.4.2
```

它在当前 git 仓库里打包受版本控制的 `.java/.kt/.groovy/.scala`（去掉 `src/test/`，路径相对仓库根）
再 POST 给 hub；也可以给一个现成的 tar.gz / zip 作第三个参数。Jenkins 里是
`covhub.uploadSources(service:, version:)`（`Jenkinsfile.build` 的 `Push to covhub` 阶段已带上）。
存好之后 hub 顺带拿基线版本的源码和它比对，生成这一版的 diff（§5.6）。

hub 存到 `data/order-service/sources/1.4.2/`，按每个文件的 `package` 声明识别源码根 ——
多模块、非标准目录、sources.jar 平铺都不用另外配置。之后：

- 出报告时按服务当前 `version` 找源码，类页面有逐行红绿标记。HTML 生成时就把源码内嵌进去，
  归档报告不依赖这个目录；
- 看板「新增代码」点开能「展开全文」，服务发了新版本之后旧版本的也照样对得上；
- 该版本已有 diff 时，新增行附近的片段顺手补进 `incremental.json`。

几点要知道：

- **版本串要和服务的 `version` 一致**（同 §5.6）。先传源码、后 `retarget` 是常态：返回体的
  `matchesCurrentVersion: false` 只是说「retarget 到这一版后才会用上」。
- 已经在跑的周期传完源码后，下一轮采集自然带上；要立即看到就 `covhub-client.sh report <svc>`。
- hub **只收源码文件**，配置文件之类即便混进包里也不落盘；`sources/` 目录不经静态路径外发，
  只通过报告与源码视图接口出去（都要令牌）。
- 源码是 Lombok 生成的 getter/setter 这类，报告里会标在 `@Data` 那一行，属正常。

**兜底：hub 本机的源码目录。** 老的 `sourcefiles` 配置仍然有效：某个版本没传过源码时，出报告和
看源码会去读它。但它是一个会跟着发版改掉的目录，所以**只对服务当前的 `version` 生效** —— 拿它去
对旧版本的行号只会错位。本机已经 checkout 好的，也可以用 hub 上的 CLI 转成按版本存：
`python covhub.py upload-sources order-service 1.4.2 /opt/src/order-service`。

### Step 9 · 验证接入

在任意一台能访问 hub 的机器上（不需要是 hub 本机）：

```bash
export COVHUB_URL=http://<hub>:8900
export COVHUB_TOKEN=<serve.token>

# 1. 连通性
covhub-client.sh status order-service
# {"ok": true, "services": [{"name": "order-service", "channel": "pull", "online": true, ...}]}
#   pull：online 是端口连得通；push：是当前有实例连着（instances 里能看到每个副本的 peer）

# 2. 拉一次快照
covhub-client.sh dump order-service
# {"ok": true, "log": "[10:23:41] order-service：dump\n[10:23:42]   class 过滤：保留 1790，按 reportExcludes 剔除 42\n[10:23:44]   指令 1.3%（412/31680）  分支 0.4%  触达类 1103/1790\n..."}
#   触达类不为 0 就说明 exec 和 class 对上了

# 3. 诊断：确认 exec 与 class 对得上
covhub-client.sh diagnose order-service
# {"ok": true, "diagnose": {"matchRate": 100.0, "verdict": "正常", ...}}

# 4. 看板
#   打开看板（分离部署是 nginx 的地址，配了 serve.webDir 则是 http://<hub>:8900/），在弹窗里填令牌；
#   在所属项目的卡片里（没配 project 就在「未分组」）应看到 order-service
```

刚启动的服务覆盖率通常在 1% 左右、触达类却有六七成 —— 这是正常的：Spring 把 Bean
都实例化了（构造器算覆盖），但业务方法一个没调。**手工点几下页面再 dump，数字应该
明显上涨** —— 涨了就说明整条链路通了。

之后不用再手工 dump：hub 每 `watch.intervalSeconds`（默认 300 秒）自动采一轮，项目总览与项目面板
每 60 秒自动刷新（服务详情页不自动刷新，手动刷新或点「立即采集」）。测试同学跑完一轮用例想立刻看数，不用找运维敲命令 —— 服务详情页右上角的
**「立即采集」**就是这条 `dump`，点完 hub 的执行日志会弹出来。

---

## 4. 一次完整的实操记录

第一次接入的人照着敲一遍，每步都有预期输出。场景：hub 在 `10.0.0.5`，被测服务
`order-service` 是个 Spring Boot jar，跑在 `10.0.1.21` 的 systemd 下，pull 通道。

**hub 上**（`10.0.0.5`）：

```bash
$ cd /opt/coverage-hub
$ python3 covhub.py service add order-service --version 1.4.2 \
    --address 10.0.1.21 --port 6300 --bind-address 0.0.0.0 \
    --includes 'com.example.order.*' \
    --class-dump-dir /tmp/covhub-classes/order-service \
    --classfiles ./data/order-service/artifacts/1.4.2 \
    --report-excludes 'com/example/order/**/dto/**'
[10:14:02]   classfiles 里的相对路径 ./data/order-service/artifacts/1.4.2 将相对 /opt/coverage-hub 解析
[10:14:02] 已登记服务 order-service（pull）
{ ...入库后的整条配置（JSON，stdout）... }
$ grep jacocoAgent covhub.yaml
jacocoAgent: /opt/jacoco-lib/jacocoagent.jar        # 已按被测端路径改过

$ python3 covhub.py status
服务                   连通     指令%     分支%     版本       最后更新
------------------------------------------------------------------------------
order-service          --       -         -         1.4.2      从未采集
```

`--` 是对的：服务还没挂 agent。

**被测机器上**（`10.0.1.21`）：

```bash
$ export COVHUB_URL=http://10.0.0.5:8900 COVHUB_TOKEN=xxxx
$ sudo mkdir -p /opt/jacoco-lib
$ covhub-client.sh fetch-agent /opt/jacoco-lib/jacocoagent.jar
[covhub] 已下载 agent -> /opt/jacoco-lib/jacocoagent.jar

$ covhub-client.sh agent-opts order-service
-javaagent:/opt/jacoco-lib/jacocoagent.jar=output=tcpserver,address=0.0.0.0,port=6300,includes=com.example.order.*,classdumpdir=/tmp/covhub-classes/order-service,sessionid=1.4.2

$ sudo mkdir -p /etc/systemd/system/order-service.service.d
$ sudo tee /etc/systemd/system/order-service.service.d/covhub.conf <<EOF
[Service]
Environment="JAVA_TOOL_OPTIONS=$(covhub-client.sh agent-opts order-service)"
EOF
$ sudo systemctl daemon-reload && sudo systemctl restart order-service

$ journalctl -u order-service -n 200 | grep 'Picked up'
Picked up JAVA_TOOL_OPTIONS: -javaagent:/opt/jacoco-lib/jacocoagent.jar=output=tcpserver,...
$ ss -lnt | grep 6300
LISTEN 0      50           *:6300            *:*
$ ls /tmp/covhub-classes/order-service/com/example/order | head -2
OrderApplication.a3f9c2e1b7d04568.class
OrderApplication$Config.9b1e4d7f2c3a8056.class

$ curl -s localhost:8080/api/orders/1 > /dev/null      # 随便调几个接口，让业务类加载

$ tar czf cls.tgz -C /tmp/covhub-classes/order-service .
$ covhub-client.sh upload-classes order-service 1.4.2 cls.tgz --retarget
{"ok": true, "service": "order-service", "version": "1.4.2", "path": "/opt/coverage-hub/data/order-service/artifacts/1.4.2", "classes": 1832, "retarget": "[10:20:11] order-service -> version=1.4.2 classfiles=['/opt/coverage-hub/data/order-service/artifacts/1.4.2']\n"}
$ rm -f cls.tgz
```

**回到 hub**（或任何能访问 hub 的机器）：

```bash
$ python3 covhub.py status
服务                   连通     指令%     分支%     版本       最后更新
------------------------------------------------------------------------------
order-service          ok       -         -         1.4.2      从未采集

$ python3 covhub.py dump order-service
[10:23:41] order-service：dump
[10:23:42]   class 过滤：保留 1790，按 reportExcludes 剔除 42
[10:23:44]   指令 2.1%（665/31680）  分支 0.6%  触达类 1103/1790

$ python3 covhub.py diagnose order-service
服务        order-service
exec        1 个快照 · 1103 个类
            会话 "1.4.2"  启动于 Fri Sep 11 10:15:02 CST 2026
classfiles  /opt/coverage-hub/data/order-service/artifacts/1.4.2
            1832 个类

指纹匹配    1103 / 1103  (100.0%)
判定        正常
```

浏览器打开看板（分离部署是 nginx 的地址；配了 `serve.webDir` 让 hub 自托管的话就是 `http://10.0.0.5:8900/`），
在弹窗里填令牌，在项目 `shop` 的卡片里看到 `order-service`，
点进去是服务详情（四个环形指标、趋势图），右上角「JaCoCo 报告」是原生报告。再去页面上点几个
功能，点「立即采集」（或等一个轮询周期），覆盖率应该涨。**到这里接入完成**，接下来把 §5 排进发版流程。

---

## 5. 接发版流水线

### 5.1 顺序

```
1. predeploy       结算旧版本覆盖率              ← 必须在停服之前
2. deploy          停 → 部署 → 起（agent 经 JAVA_TOOL_OPTIONS 注入）
3. wait-online     确认新实例 agent 就绪
4. upload-classes  把新版本的 class 传给 hub 并指过去（--retarget）
5. diagnose        体检：确认这一版的 class 真的对得上
```

全是发给 hub 的 HTTP 请求，**发版节点只要有 curl**。

- **第 1 步一旦跑到停服之后，那段数据就永久丢失。** 所以 `predeploy` 在目标不可达时
  **故意报错退出**（HTTP 409），让部署流程停下来，而不是静默丢数据。确实要跳过时
  才加 `--allow-missing`
- **第 4 步最容易漏。** class 产物必须跟着版本换，否则新采的 exec 和旧 class 对不上，
  报告全红且不报错。第 5 步就是为了兜住它

### 5.2 裸 shell 版

```bash
#!/bin/sh
set -e
export COVHUB_URL=http://covhub.internal:8900
export COVHUB_TOKEN=...
SVC=order-service
OLD=$1; NEW=$2

# 1. 结算旧版本 —— 必须在停服之前
covhub-client.sh predeploy "$SVC" "$OLD"

# 2. 你自己的部署
deploy.sh "$NEW"

# 3. 等新实例的 agent 起来
covhub-client.sh wait-online "$SVC" 180

# 4. 新版本的 class 传给 hub 并指过去
tar czf cls.tgz -C /tmp/covhub-classes/$SVC .
covhub-client.sh upload-classes "$SVC" "$NEW" cls.tgz --retarget
rm -rf cls.tgz /tmp/covhub-classes/$SVC

# 5. 体检
covhub-client.sh diagnose "$SVC"
```

任何一步非 2xx 都会因 `set -e` 中断。各部署形态（docker / compose / k8s / systemd）
对应的第 2 步写法见 `integration/deployment-snippets.md`。

### 5.3 Jenkins 版

装好 Shared Library 后（`integration/jenkins/README.md`），`Jenkinsfile.deploy` 是同一思路的模板，但 class 的来源不同：
它的五个阶段是结算 → 从构建任务（`BUILD_JOB`，需要 Copy Artifact 插件，且 `Jenkinsfile.build` 保留了「Archive for runtime coverage」
那一步）取**构建期归档的 class 包** → 部署 → `uploadClasses` 并 retarget → 等在线、打一次基线 `dump`、按 `DIAGNOSE_MIN_MATCH`
（默认 90，填 0 不校验）校验匹配率，低于它流水线失败。要像上面这样用 classDumpDir，就按 §5.2 把第 2、4 步换成在被测端打包上传。
`DEPLOY_MODE` 参数选部署方式。

### 5.4 手工发版 / 没有流水线

最低限度只要记住一件事：**重启前先跑一条 `predeploy`**。

```bash
covhub-client.sh predeploy order-service 1.4.2      # 然后再 systemctl restart
```

没有命令行也行：服务详情页「更多 → 结算归档」就是这一条，弹窗里填版本号。一样的规矩 ——
**在停服之前点**。

结算过的版本不会从看板上消失：详情页右上角的版本下拉能切回任一历史版本，看它结算时的
总覆盖、新增代码明细乃至逐行源码（源码片段在结算那一刻就存进了归档，之后源码目录换成
新版也不影响）。项目面板上的「报表」则按时间范围把项目下所有服务的结算版本、单测报告
列在一页，可导出 CSV 或打印成 PDF 交差。

漏了也不会静默累加：hub 每轮采集会比对 exec 里的会话启动时刻，发现进程换过就自动
结算上一周期，并在看板和 `diagnose` 的「断代记录」里记一笔。但**重启前最后一个轮询
周期的数据仍然会丢**（上界 = `watch.intervalSeconds`），能主动结算就还是要主动结算。

换了版本记得重传 class（Step 7）；只是同版本重启则不用。

### 5.5 K8s 滚动更新

滚动更新会直接杀掉旧 Pod，`preStop` 钩子里来不及做完整的 dump + 归档。正确做法是在
触发滚动更新**之前**先跑 `predeploy`，即流水线第 1 步 —— 别依赖 Pod 生命周期钩子。

push 通道下滚动发版中途新旧副本同时在线，hub 会检出「混版本」并告警（不自动封存）。
发版流程里第 1 步先把旧版本结算掉，就不会出现这条告警。

---

### 5.6 构建流水线：单测覆盖率与新增代码覆盖率

这两个数不需要被测服务做任何事，只要构建流水线在 `mvn verify` 之后多两条 curl：

```bash
# 1. 单测报告（要先加聚合模块，见 §6；没有的话跳过这一条）
covhub-client.sh unit-coverage order-service "$VERSION" \
    coverage-report/target/site/jacoco-aggregate/jacoco.xml

# 2. 这一版的源码（Step 8 那一条）。hub 存好后拿基线版本的源码和它比对，生成这一版的 diff
covhub-client.sh upload-sources order-service "$VERSION"
```

diff **不在构建节点上算**：以前要 `git diff <上一版>..HEAD`，Jenkins `cleanWs` 过的工作区、浅克隆、
只拉一个 tag 都会让 `rev-parse` 找不到上一版的 commit，diff 静默变空。hub 手里按版本存着源码，两棵树
一比就是 diff（`git diff --no-index -M`，识别重命名，挪代码不算新代码），所以 **hub 机器要装 git**，
构建节点只要能打包当前 checkout。基线由 hub 自动定：服务当前 `version`（线上跑着的那版）→ 最近结算的
版本 → 最近上传过源码的版本，取第一个传过源码的；`--base 1.4.1` 可以指定。第一次接入还没有基线，
源码照收、diff 为空（返回体 `diffReason` 说明原因），下一版就有了。

`Jenkinsfile.build` 里的 `Push to covhub` 阶段就是这两步（`covhub.pushUnitCoverage` /
`covhub.uploadSources`，hub 停机时只警告不卡构建 —— 下次构建还会有，这点和 `predeploy` 不同）。
仍想自己算 git diff 的项目：`covhub-client.sh diff <svc> <ver> covhub.diff --base <commit>`
（groovy `covhub.pushDiff(file:, base:)`）还在，而且人工上传的优先，不会被自动生成的覆盖；想换回 hub 比对
的结果就 `covhub-client.sh diff <svc> <ver> --from-sources`。

三件事要知道：

- **版本串必须一致。** 构建时给的 `$VERSION`、发版时 `predeploy` / `retarget` 用的版本、
  服务配置里的 `version` 得是同一个字符串，hub 才能把 diff 和运行时快照对上。
  `upload-sources` / `diff` 的返回体里 `matchesCurrentVersion: false` 就是在提醒这件事。
- **分母只算 JaCoCo 有探针的行。** 空行、注释、import、纯声明不参与；一次全文件格式化会让
  整个文件算成新增。没有可覆盖的新增行时看板显示「无新增」。
- **顺序不限。** 源码（diff）、单测 XML、运行时快照哪个先到都行，晚到的会把已有的重算一遍，已归档
  的版本也会回写。

## 6. 构建期覆盖率（可选，要改 pom）

> 这一节统计的是**单元测试**跑到了哪些代码，和运行期是两条独立的线。如果你们的底线
> 是不改研发的任何东西，整节跳过 —— 运行期覆盖率完全不依赖它。

把 `integration/maven-aggregate-module/pom.xml` 拷进项目，建议放在 `coverage-report/` 目录：

1. 改 `<parent>` 指向项目的父 pom
2. 在 `<dependencies>` 里列出所有要统计的模块
3. 父 pom 的 `<modules>` **末尾**加一行（必须最后，确保其他模块已构建）：

```xml
<modules>
  <module>order-api</module>
  <module>order-core</module>
  <module>coverage-report</module>   <!-- 放最后 -->
</modules>
```

验证：

```bash
mvn clean verify                      # 不能加 -DskipTests，否则没有 exec，聚合报告是空的
ls coverage-report/target/site/jacoco-aggregate/jacoco.xml   # 应存在
```

这份 XML 就是 §5.6 里 `unit-coverage` 推给 hub 的那个文件。

---

## 7. 接入验收清单

- [ ] 被测端启动日志有 `Picked up JAVA_TOOL_OPTIONS:` 且内容与 `agent-opts` 输出一致
- [ ] `covhub-client.sh status <service>` 里 `"online": true`（push：`instances` 数量等于副本数）
- [ ] push：被测端日志有 `[covhub-agent] connected to <hub>:6400`；参数串是两个 `-javaagent`（只有一个且是 `output=tcpclient` 说明 hub 没配 `covhubAgent`）
- [ ] `covhub-client.sh dump <service>` 能出数字，触达类不为 0
- [ ] 手工操作几个页面后再 dump，覆盖率**有明显上涨**
- [ ] `covhub-client.sh diagnose <service>` 指纹匹配接近 100%、判定为「正常」
- [ ] 看板上所属项目（或「未分组」）里能看到该服务；流水线传过源码（`upload-sources`）的话 JaCoCo 报告里能看到绿色行标记
- [ ] class 产物已传到 hub，配置里 `classfiles` 指向 `data/<service>/artifacts/<版本>/`
- [ ] 被测端的 `classDumpDir` 传完已清理
- [ ] 发版流水线里 `predeploy` 排在停服之前，`upload-classes --retarget` 排在起服之后
- [ ] agent 端口没有和同机其他服务撞车
- [ ] agent 端口 / 收集端口**没有暴露到公网**（无认证）
- [ ] hub 配了 `serve.token`，且 8900 也没有暴露到公网
- [ ] 不带令牌访问 `http://<hub>:8900/<service>/current/jacoco.xml` 返回 401
- [ ] 运维知道 stderr 会多一行 `Picked up JAVA_TOOL_OPTIONS`，不会当成告警
- [ ] 看板上能找到该服务，详情页四个环形指标里至少「运行时 · 总覆盖」有值
- [ ] （要单测 / 新增代码覆盖率的话）构建流水线已加 `unit-coverage` 与 `upload-sources` 两步（diff 由 hub 比对源码生成），详情页「新增代码明细」有文件列表
- [ ] （要看源码的话）构建流水线已加 `upload-sources`，新增代码点开能「展开全文」

### 看板每一块数据从哪来

只做完 §3 的话，看板上只有「运行时 · 总覆盖」一个数。要把详情页、报表上的每一块都填满，对照这张表补：

| 看板上的东西 | 数据来源 | 要做到的事 |
|---|---|---|
| 运行时 · 总覆盖、趋势图、在线状态 | hub 轮询 agent | §3 接入 + hub 带 `--with-watch` 起 |
| 运行时 · 新增代码、「新增代码」页签 | 运行时报告 ∩ 这一版的 diff（hub 比对两版源码得出） | 构建流水线 `upload-sources`（§5.6），**版本串与服务的 `version` 一致** |
| 「新增代码」里点开看源码、展开全文 | 按版本上传的源码 | Step 8 流水线 `upload-sources`（历史版本同样按它；早于上传的归档用结算时存下的片段） |
| 单测 · 总覆盖、「单测覆盖率」页签 | 构建流水线推的 jacoco.xml | §6 加聚合模块 + §5.6 推 `unit-coverage` |
| 单测 · 新增代码 | 单测 XML ∩ 这一版的 diff | 上面两条都做 |
| 已结算版本、版本下拉（历史版本） | 每次 `predeploy` 的归档 | 发版流程排进 `predeploy`（§5），每发一版多一条 |
| 历史对比 | 两个归档 / 当前周期的 jacoco.xml | 至少结算过一版；比对的是运行时指令覆盖 |
| 触达类、指纹匹配率、`diagnose` | exec 与 class 指纹 | Step 7 `upload-classes --retarget`（或 `classDumpDir`） |
| JaCoCo 原生报告下钻到行 | 按版本上传的源码（兜底：`sourcefiles`） | Step 8 |
| 项目卡片、项目报表、侧栏项目 | 服务归属项目 | Step 3 `--project` 或看板里「添加服务」 |
| 报表里的「期间结算版本 / 单测报告」 | archives / unit_reports 表 | 同上两行：有 `predeploy`、有 `unit-coverage` |
| 断代记录 | hub 自动检测 | 不用做，pull 通道自动；push 只告警混版本 |

一句话：**运行时靠接入，新增代码靠 diff，单测靠 XML，历史靠 predeploy，源码靠 upload-sources，分组靠 project**。
前三样以外都是可选的，缺哪块看板就在哪块显示「—」，不会报错。

---

## 8. 日常运维（Day-2）

### 8.1 日志在哪

| 什么 | 在哪 |
|---|---|
| hub 的采集 / API 日志 | `serve` 进程的 stderr：`nohup … 2>&1` 方式是 `covhub.log`，systemd 方式是 `journalctl -u covhub` |
| 每次 API 调用的执行日志 | 也在返回体的 `log` 字段里，流水线输出中直接能看 |
| agent 自己的错误 | 被测 JVM 的 stderr。agent 启动失败（jar 路径错、class 版本不支持）会在 `Picked up` 那行之后紧跟一段异常 |
| 看板的状态徽章 | 离线 / 采集停了（超过 3 个轮询周期、且不少于 15 分钟没新数据）/ 有断代 / 混版本 / 未知。在线状态由采集线程每轮写入，没带 `--with-watch` 的 hub 上永远是「未知」 |

`/api/health` 的请求不进日志（它会被反复轮询）。

### 8.2 磁盘：`data/` 会长多大

每轮采集在 `data/<service>/exec/` 落一个 exec 文件，大小和插桩的类数成正比，典型
服务在几百 KB 到几 MB。默认 300 秒一轮就是每天 288 个；`predeploy` 时整个目录搬进
`versions/<版本>/` 并清空，所以 `exec/` 的大小取决于**两次发版之间隔多久**。

估算：`每轮 exec 大小 × (86400 / intervalSeconds) × 版本周期天数 × 服务数`。
2 MB × 288 × 14 天 × 10 个服务 ≈ 80 GB —— 服务多、发版慢的团队要留意。

两条对策：

- 把 `watch.intervalSeconds` 调大（代价是断代时数据丢失的上界变大）
- 定期把 `versions/` 下老版本的归档搬到对象存储 / 制品库。**归档里的 exec 是不可
  再生的执行轨迹**，搬走可以，别直接删

**别把 `data/` 当缓存删。** 尤其手工测试采的那些 exec，删了重跑也回不来。

### 8.3 备份

要备份的是三样：配置文件、数据库、`data/`。数据库里是服务配置、覆盖率历史、归档元数据
（用 `mysqldump` 之类常规手段）；`data/` 里最值钱的是 `versions/<版本>/`（报告 + 全部 exec +
`manifest.json`）—— manifest 记录了该 exec 对应哪份 class，是日后重新出报告的唯一依据。
`artifacts/` 也一起备，否则 exec 有了 class 没了。另外定期 `python3 covhub.py export --out covhub-services.yaml`
（或 `GET /api/export`）把项目与服务配置导成文件一起备。库丢了而 `data/` 还在时，`covhub import covhub-services.yaml`
先重建项目与服务配置，再从每个服务的 `versions/*/manifest.json` 把归档记录重建出来（快照历史重建不了；
`import` 只认文件里列出的服务，所以没有 export 过的话配置得重新登记）。

### 8.4 改了配置要不要重启

服务配置用 `service update`（或 `PATCH /api/services/<name>`）改，hub 配置文件手改：

| 改了什么 | 要做什么 |
|---|---|
| `reportExcludes` / `sourcefiles` / `sourceEncoding`，或刚 `upload-sources` | 不用重启任何东西，`covhub-client.sh report <svc>` 重出报告（不跑也行，下一轮采集自然带上） |
| `includes` / `excludes` / `classDumpDir` / `bindAddress` / `port` | 重新取 `agent-opts`，**重启被测服务**。改了 `includes` 之后 class 集合变了，记得重传 class |
| `covhubAgent` / `collect.advertiseAddress` / `collect.port`（影响 push 服务的参数串） | 重新取 `agent-opts`，**重启被测服务**才换上（`collect.port` 还要重启 hub）。已经在跑的实例按旧参数继续工作 |
| `address` / `version` / `classfiles` / `project` | 不用重启，下一轮采集 / 下一次刷新看板生效 |
| `serve.token` / `serve.webDir` | 不用重启，下一次请求就生效（配置文件每个请求重读）。令牌走环境变量 `COVHUB_TOKEN` 的话要重启进程 |
| `serve.port` / `watch.intervalSeconds` / `collect.port` / `collect.bindAddress` / `database.*` | **重启 hub**（这几项在启动时读一次）。`collect.dumpTimeoutSeconds` 不用重启，下一轮取数即生效 |
| 加 / 删一条 service | 不用重启 hub。删的话先跑一次 `predeploy` 把数据结算掉；`service remove` 只删配置，`data/<service>/` 和库里的历史不动 |

### 8.5 换令牌

改 `serve.token` → **不用重启**（下一个请求就换过来，旧令牌当场失效）→ 更新发版节点的
`COVHUB_TOKEN` 与 Jenkins 凭据 → 浏览器里重新填一次令牌。K8s 用 initContainer 下载 agent
的话，Secret 也要换。

令牌是给 hub 进程设的环境变量 `COVHUB_TOKEN` 时例外 —— 那个改了要重启进程。
换令牌是个**断流的操作**：所有还没更新凭据的流水线会立刻 401，安排在没有发版的窗口做。

### 8.6 升级 covhub

```bash
cd /opt/coverage-hub && git pull && sudo systemctl restart covhub
sudo cp -r web/dist/* /opt/covhub-web/        # 分离部署时把前端也同步过去（§2.5）
```

**两个交付物要一起更新**：只重启 hub 不换前端，看板可能调到一个还不存在的新接口；
只换前端不重启 hub 同理。升级窗口里两步连着做。

**重启 hub 对被测服务的影响**：pull 通道没有 —— hub 回来后接着拉。push 通道挂 `covhub-agent` 的实例
会在 hub 回来后自己连上（退避重试，最长 30 秒一次），看板上的在线实例数随之恢复，hub 停着的那段时间
被测端的计数器照常累加、不丢。**还在用 `output=tcpclient` 的实例不会回来**，要等被测服务各自重启 ——
hub 启动日志里有「未配置 covhubAgent」的提醒就是这种情况，按 README「从 2.5 及更早升级到 2.6」换上即可。

配置文件、数据库、`data/` 都不在版本库里，`git pull` 不会碰它们。依赖有变化时重跑
`pip3 install .`；表结构有变化时 `serve` 启动会自动升级（`autoUpgrade: true`），或手工
`python3 covhub.py db upgrade`。前端产物随仓库更新（`web/dist`），hub 机器不需要 Node；
分离部署时记得把新产物同步到 nginx 那台：`scp -r web/dist/* nginx机器:/opt/covhub-web/`。

### 8.7 升级 JaCoCo

被测服务升到了 agent 不支持的 Java 版本时才需要。换 `lib/` 下 JaCoCo 的两个 jar
（`jacocoagent.jar` / `jacococli.jar`，取法见 `CLAUDE.md`），重启 hub；**被测端的 agent jar 也要换**
（重新 `fetch-agent` 并重启服务）。两边版本不一致时 exec 格式通常仍兼容，但别指望，换就一起换。
`covhub-agent.jar` 不用跟着换：它对 JaCoCo 只走公开入口、用反射调用，不绑定 JaCoCo 版本。

### 8.8 hub 迁移

整个 `/opt/coverage-hub`（含 `data/`）打包搬过去，数据库照常导出导入。相对路径相对配置
文件解析，但 `upload-classes --retarget` 写进库里的 `classfiles` 是绝对路径，搬家后目录不同要
`service update --classfiles` 改一下。然后改所有发版节点的 `COVHUB_URL`；push 通道还要改
`collect.advertiseAddress` 并重启被测服务（参数串里带着旧地址）。`advertiseAddress` 写的是域名、
搬家只是换了解析的话不用重启被测服务：`covhub-agent` 每次重连都重新解析地址。

---

## 9. 常见问题

**任何覆盖率数字不对劲，先跑 `covhub-client.sh diagnose <service>`** —— 指纹匹配率、
会话数、断代记录三样能定位下面绝大多数情况。

### 接入阶段

| 现象 | 怎么查 | 原因 |
|---|---|---|
| 启动日志没有 `Picked up JAVA_TOOL_OPTIONS` | `docker inspect` / `systemctl show -p Environment` 看变量到底有没有传到进程 | 环境变量没设到目标 JVM：compose override 没生效、drop-in 文件名不是 `.conf`、K8s `set env` 打到了别的容器 |
| `Picked up` 后面跟着 `Error opening zip file or JAR manifest missing` | 到被测端看参数串里的 jar 路径存不存在 | `jacocoAgent` 配的路径在被测端不存在，或容器没挂进去 |
| `Picked up` 后面跟着 `Unsupported class file major version` | `java -version` | 被测服务的 Java 比 `lib/` 里的 JaCoCo 新，换 jar（§8.7） |
| 服务起来了但 `ss -lnt` 没有 6300 | 看启动日志有没有 agent 异常；确认 `output=tcpserver` | 参数串是 push 的（`output=none` / `tcpclient`）却按 pull 配；端口被占；agent 没起来 |
| `classDumpDir` 是空的 | 等服务完全起来再看；确认参数串里有 `classdumpdir=` | 手写参数串漏了；目录没写权限；`includes` 写错了什么都没匹配上 |
| `status` 里 `"online": false` / 连通列是 `--` | 从 hub 上 `nc -zv <address> <port>` | 服务没起；`bindAddress` 绑了 `127.0.0.1` 但要跨机访问；容器端口没映射；防火墙；`address` 写成了容器 IP |
| push：被测服务起不来，启动日志里有 JaCoCo 的 `ConnectException` | 看参数串是不是 `output=tcpclient` | 用的是 JaCoCo 自带的 tcpclient，启动时连不上 hub 就拒绝启动。hub 配上 `covhubAgent`，重新取 `agent-opts`（§Step 2） |
| push：hub 重启后实例数掉到 0 再没回来 | hub 启动日志有没有「未配置 covhubAgent」告警；被测端日志有没有 `[covhub-agent]` | 同上：tcpclient 断了不重连。换成 `covhub-agent` 之前只能重启被测服务 |
| push：被测端日志 `[covhub-agent] not started: JaCoCo agent not found` | 看参数串是不是两个 `-javaagent` 都在 | 只挂了 `covhub-agent.jar`，没挂 `jacocoagent.jar`（手工拆过参数串） |
| push：被测端日志 `[covhub-agent] cannot reach ...` 之后一直没有 `connected to` | 被测端 `nc -zv <advertiseAddress> 6400` | hub 没起、收集端没配（`collect.port`）、地址不可达。应用本身不受影响，通了会自己连上 |
| push：日志说「匹配不到任何服务」 | 比对参数串里的 `sessionid` 和配置里的 `name` | 手工改了 `sessionid`。用 `agent-opts` 生成就不会错 |
| push：实例连上了但没数据 | hub 启动日志有没有「没带 --with-watch」告警 | hub 没带 `--with-watch`，收集端起了但没人取数 |
| push：`status` 显示 `?` | 改用 API 或看板 | 你在**另一个进程**里跑的 CLI，看不到收集端手上的连接 —— 那是「不知道」不是「离线」 |
| push：被测端日志反复出现 `connected to` / `reconnecting` | 被测端 `nc -zv <advertiseAddress> 6400` | `advertiseAddress` 配成了 hub 自己的监听地址（`0.0.0.0` / `127.0.0.1`）或容器外不可达的地址 |
| 客户端报 `HTTP 401` | —— | `COVHUB_TOKEN` 没设或和 `serve.token` 对不上 |
| 客户端报「连不上 hub」 | `curl -v $COVHUB_URL/api/health` | `COVHUB_URL` 写错；hub 没起；8900 被防火墙挡了 |
| `fetch-agent` / `fetch-covhub-agent` 报 404 | hub 上看 `jacocoAgent` / `covhubAgent` 指的文件在不在 | 配的是被测端路径，hub 本机不存在这个文件（或 `covhubAgent` 根本没配）。改回 `./lib/` 下的默认值下载一次，或直接从版本库 `lib/` 拷 |
| `upload-classes` 返回体里 `"classes": 0` | `tar tzf cls.tgz \| head` | 包里没有 `.class`：打错了目录，或服务还没加载任何匹配 `includes` 的类 |

### 数据阶段

| 现象 | 怎么查 | 原因 |
|---|---|---|
| dump 成功但覆盖率恒为 0、触达类为 0 | `diagnose` 看 exec 里的类数 | `includes` 写错（用了 `/` 而不是 `.`，或包名拼错），agent 什么都没插桩 |
| 报告满屏全红，触达类为 0 | `diagnose` 匹配率 | `classfiles` 与运行中的版本对不上 —— 最常见的坑。重传 class 并 `--retarget` |
| 匹配率 50% 上下 | `diagnose` 的会话数 | 两个版本的 exec 混在同一周期：发版没跑 `predeploy`，或 push 下滚动发版中途 |
| 部分类始终 0 | 看 `excludes` | 采集阶段就没插桩，改配置并**重启服务** |
| 报告分母比预期大很多 | 看报告的包列表 | `reportExcludes` 没配，dto / mapper / config 都算进去了；或 `includes` 开太大把框架类也算了 |
| 报告里有些类根本不出现 | `ls classDumpDir` 里有没有它 | 传 class 时那个类还没被加载过。调一次相关功能后重传 |
| 源码页显示「Source file ... was not found」 | 看板详情页有没有「该版本没传源码」提示 | 这一版没跑 `upload-sources`，或上传的版本串和服务的 `version` 不一致；传完跑一次 `report` 立即生效 |
| 源码页乱码 | —— | `sourceEncoding` 没设成 `UTF-8` |
| 源码页绿色标记打在错误的行上 | 上传源码时用的版本串 / commit | 源码版本和线上的不一致：`upload-sources` 要在构建这一版的同一个 checkout 里跑 |
| 覆盖率只涨不跌，跨了好几个版本 | `diagnose` 的会话数和断代记录 | 发版时没跑 `predeploy`。hub 会自动检测重启并结算，但重启前最后一个轮询周期的数据丢了 |
| 看板上莫名多出一个版本归档 | `diagnose` 的「断代记录」 | 自动断代：hub 发现被测进程重启过（手工重启、OOM、驱逐），替你结算了上一周期 |
| 归档目录名带 `-2` 后缀 | —— | 同一版本号结算了两次。归档不可覆盖，宁可多一个目录 |
| push：看板报「在线实例跑着两份不同的 class」 | —— | 滚动发版正在进行，新旧副本同时在线。发版流程里补一次 `predeploy` |
| push：某个副本的数据突然不见了 | hub 日志找「已断开（timed out）」 | 取数超时（默认 20 秒）后该实例的连接被 hub 丢弃。挂 `covhub-agent` 的实例随后自己连回来，计数器一直在 JVM 里，下一轮照常取到（只是这一轮少一份快照）；用 `output=tcpclient` 的实例不会回来，直到被测服务重启，期间的覆盖率取不到 |
| `predeploy` 报 409 | —— | 目标已不可达。服务已经停了？那这段数据已经丢了。确实要跳过用 `--allow-missing` |
| `predeploy` 日志「指纹匹配率只有 x%」但仍归档 | `diagnose <svc> <版本>` | 这是有意的：exec 不可再生，对不上也先留下。把 class 对上后可以重出这一版的报告 |
| 看板「新增代码」一直是「—」 | `diff` 命令返回体里的 `matchesCurrentVersion` | 没传这一版的 diff，或 diff 的版本串和服务当前 `version` 不一致。对上版本串后 `covhub-client.sh recompute <svc> [版本]`（hub 本机也可 `python3 covhub.py recompute <svc> --version <版本>`） |
| 新增代码显示「无新增」 | 看 `data/<svc>/diff/<版本>.lines.json` | diff 里的新增行没有一行是 JaCoCo 有探针的（只改了注释 / 配置 / 测试代码），合法 |
| 详情页提示「N 个新增的源码文件在报告里找不到」 | 对照 `includes` / `excludes` | 这些文件的类没被插桩（`excludes` 排掉、`includes` 没覆盖到），或 class 不在 `classfiles` 里。它们不进分母，数字会偏高 |
| 单测那一列一直是「—」 | 构建流水线日志里 `unit-coverage` 那一步 | 没传单测报告；或 hub 停机时上传失败（默认只警告不卡构建） |

### 运行阶段

| 现象 | 怎么查 | 原因 |
|---|---|---|
| 服务启动明显变慢 | 看 `includes` | 范围太大，把框架类也插桩了。收窄到自己的业务包 |
| 上传单测 XML 返回 413 | nginx 日志 | 反代的 `client_max_body_size` 默认 1m，聚合 XML 有几十 MB，调大 |
| hub 启动日志第一行是 `sqlite:///…` | —— | `database.url` 没配或环境变量没传到进程，跑在了单机试用的 SQLite 上 |
| 看板卡片提示「采集可能已经停了」 | hub 日志 | 超过 3 个轮询周期（且不少于 15 分钟）没新数据：hub 进程挂了、`--with-watch` 没带、或服务下线了 |
| 浏览器打开看板弹「需要访问令牌」 | —— | 配了 `serve.token`。填一次换到 Cookie，之后不再问 |
| 打开 hub 的 `/` 看到一页说明而不是看板 | —— | 正常：前后端分离时看板在 nginx 那边。要让 hub 自己托管就配 `serve.webDir` |
| 打开看板是 404 / 白屏 | nginx 日志 | `web/dist` 没同步到 nginx 的 root 目录，或 root 配错；产物换版本后要整个目录覆盖 |
| 看板能开但所有数据都报错 | 浏览器控制台 | nginx 没把 `/api/` 反代给 hub（照 `integration/nginx/covhub.conf` 补齐 `/api/`、`/docs`、报告目录三条 location） |
| 看板本来能开，某天开始要令牌 | —— | hub 加了 `serve.token`。令牌同时管着静态目录 |
| 日志采集把 `Picked up JAVA_TOOL_OPTIONS` 当错误告警 | —— | 那是 JVM 打到 stderr 的正常提示，加个过滤规则 |
| APM agent 与 JaCoCo 同时挂，匹配率异常 | 调整 `-javaagent` 顺序 | JaCoCo 要放在会改字节码的 agent **前面** |

---

## 10. 撤下监控

去掉注入即可，被测项目自始至终没被改过：

| 方式 | 操作 |
|---|---|
| systemd | 删掉 `/etc/systemd/system/<unit>.d/covhub.conf` 后 `daemon-reload` + 重启 |
| Docker | 去掉 `-e JAVA_TOOL_OPTIONS` 重新起容器 |
| compose | 不再传 `-f docker-compose.covhub.yml` |
| k8s | `kubectl set env deployment/X JAVA_TOOL_OPTIONS-`（末尾减号表示删除该变量） |
| 直接 `java -jar` | `unset JAVA_TOOL_OPTIONS` |

撤之前先跑一次 `predeploy` 把最后一段数据结算掉。push 通道的服务撤下时，被测进程
一停连接自然断开，hub 侧无需操作。

被测机器上再删掉 `/opt/jacoco-lib/` 下的 jar（`jacocoagent.jar`，push 通道还有
`covhub-agent.jar`）和 `classDumpDir` 指向的目录就干净了 —— 从头到尾这台机器上就只多过这一两个文件。

hub 配置里那条 service 可以留着（看板上会显示离线），也可以删掉；`data/<service>/`
里的归档不会自动删，需要的话手工搬走。

构建期的聚合模块留着无害 —— 它只在 `verify` 阶段多生成一份报告。
