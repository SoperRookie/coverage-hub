# 各部署形态的接入片段

接入一个服务只有两件事：

1. **把 agent 参数串塞进目标 JVM 的 `JAVA_TOOL_OPTIONS`**
2. **让 hub 拿到这一版的 class 产物** —— 由 agent 的 `classDumpDir` 在运行期落盘，
   起服务后传一次给 hub

**这些机器上不需要装 covhub。** 整套方案只有一个服务端，下面所有片段里的 covhub
操作都是发给它的 HTTP 请求 —— 本机只要有 curl：

```bash
export COVHUB_URL=http://covhub.internal:8900
export COVHUB_TOKEN=<hub 上配的 serve.token>
alias covhub='/opt/bin/covhub-client.sh'      # integration/covhub-client.sh，拷一份即可
```

> **参数串不要手写。** 一律用 `covhub agent-opts <服务名>` 生成 —— 它会按 hub 上的
> 配置带上 `includes`、`classdumpdir`、`sessionid`，以及正确的通道（pull 是 `tcpserver`；
> push 在 hub 配了 `covhubAgent` 时是 `output=none` 外加第二个 `-javaagent:covhub-agent.jar`，未配则退回 `output=tcpclient`）。手写最容易漏掉
> `classdumpdir`，那会让报告全红。

## 先选通道

| | 什么时候用 | agent 输出 | 端口 |
|---|---|---|---|
| **pull**（默认） | hub 能连到被测端 | `output=tcpserver` | 被测端开 6300，且要能被 hub 访问 |
| **push** | 不能开入站端口 / 容器只出不进 / 多副本自动扩缩 | `output=none` + `covhub-agent.jar`（hub 没配 `covhubAgent` 时是 `output=tcpclient`） | 被测端不开端口，连 hub 的 6400 |

通道在 hub 的配置里配（`channel: push`），被测端的注入方式两者完全一样。
下面以 pull 为例；改 push 只需去掉端口映射那几行，参数串由 `agent-opts` 自动切换。

push 通道要**多放一个 jar**：`covhub-agent.jar`（`covhub fetch-covhub-agent <路径>`，放到 hub 配置
`covhubAgent` 写的被测端路径，通常与 `jacocoagent.jar` 同目录）。它负责连 hub —— hub 不在时
被测服务照常启动，hub 重启后自己重连；JaCoCo 自带的 `output=tcpclient` 这两条都做不到。

## Docker（不改镜像）

```bash
# agent jar 从 hub 取，本机不必预先铺
mkdir -p /opt/jacoco-lib
covhub fetch-agent /opt/jacoco-lib/jacocoagent.jar
# push 通道再取一个：covhub fetch-covhub-agent /opt/jacoco-lib/covhub-agent.jar
AGENT_OPTS=$(covhub agent-opts my-service)

docker run -d --name my-service \
  -v /opt/jacoco-lib:/opt/jacoco:ro \
  -e JAVA_TOOL_OPTIONS="$AGENT_OPTS" \
  -p 8080:8080 \
  -p 6300:6300 \
  myrepo/my-service:1.4.2

# 起来之后把 agent 落盘的 class 传给 hub（路径取自配置里的 classDumpDir）
docker cp my-service:/tmp/covhub-classes/my-service ./cls
tar czf cls.tgz -C ./cls . && covhub upload-classes my-service 1.4.2 cls.tgz --retarget
rm -rf ./cls cls.tgz
```

三个容易错的点：

1. agent jar 要**挂进容器**，且 hub 配置里 `jacocoAgent`（push 通道还有 `covhubAgent`）
   要写**容器内路径**（`/opt/jacoco/jacocoagent.jar`）—— agent 是在容器里被加载的
2. `classDumpDir` 同理，写的是**容器内路径**，取的时候用 `docker cp`
3. pull 通道下 `bindAddress` 必须 `0.0.0.0` 且 **6300 要映射出来**，否则 hub 连不上；
   push 通道这两条都不需要

## docker compose

```yaml
services:
  my-service:
    image: myrepo/my-service:1.4.2
    environment:
      # 值用 covhub agent-opts my-service 生成后填进来
      JAVA_TOOL_OPTIONS: >-
        -javaagent:/opt/jacoco/jacocoagent.jar=output=tcpserver,address=0.0.0.0,port=6300,includes=com.example.*,classdumpdir=/tmp/covhub-classes/my-service,sessionid=1.4.2
    volumes:
      - /opt/jacoco-lib:/opt/jacoco:ro      # 先 covhub fetch-agent 下载到这里
    ports:
      - "8080:8080"
      - "6300:6300"                          # push 通道不需要这一行
```

## Kubernetes

agent jar 用 initContainer 从 hub 下载到共享 volume，避免改业务镜像，也不需要自己
维护一个带 jar 的镜像：

```yaml
spec:
  volumes:
    - name: jacoco
      emptyDir: {}
    - name: covclasses          # classdumpdir 落盘用，取完即弃
      emptyDir: {}
  initContainers:
    - name: fetch-agent
      image: curlimages/curl:latest
      # 两个 jar：JaCoCo agent + push 通道连 hub 用的 covhub-agent（pull 通道只要第一个）。
      # 下载接口和其他接口一样受 serve.token 门禁，不带令牌会 401
      command: ["sh","-c","curl -sSf -H 'X-Covhub-Token: $(COVHUB_TOKEN)' -o /shared/jacocoagent.jar http://covhub.internal:8900/api/agent.jar && curl -sSf -H 'X-Covhub-Token: $(COVHUB_TOKEN)' -o /shared/covhub-agent.jar http://covhub.internal:8900/api/covhub-agent.jar"]
      env:
        - name: COVHUB_TOKEN
          valueFrom: { secretKeyRef: { name: covhub, key: token } }
      volumeMounts:
        - { name: jacoco, mountPath: /shared }
  containers:
    - name: app
      image: myrepo/my-service:1.4.2
      env:
        - name: JAVA_TOOL_OPTIONS
          # 值用 covhub agent-opts my-service 生成：push 通道是空格隔开的两个 -javaagent
          value: "-javaagent:/opt/jacoco/jacocoagent.jar=output=none,includes=com.example.*,excludes=covhub.agent.*:org.jacoco.agent.rt.*,classdumpdir=/tmp/covhub-classes/my-service,sessionid=my-service -javaagent:/opt/jacoco/covhub-agent.jar=address=covhub.internal,port=6400,idle=900"
      ports:
        - { containerPort: 8080 }
      volumeMounts:
        - { name: jacoco,     mountPath: /opt/jacoco }
        - { name: covclasses, mountPath: /tmp/covhub-classes }
```

上面这份用的是 **push 通道**，这在 K8s 下通常更合适：

- Pod 不用暴露 6300，也不用 Service 固定地址
- hub 不在、hub 重启都不影响 Pod：`covhub-agent` 连不上就后台重试，断了自己连回来
- **多副本天然汇聚** —— 每个副本自己连回 hub，扩缩容不用改配置；
  用 pull 的话得给每个副本配一条

class 产物取一次即可（多副本是同一份产物，随便挑一个 Pod）：

```bash
POD=$(kubectl -n prod get pod -l app=my-service -o name | head -1)
kubectl -n prod cp "${POD#pod/}:/tmp/covhub-classes/my-service" ./cls
tar czf cls.tgz -C ./cls . && covhub upload-classes my-service 1.4.3 cls.tgz --retarget
```

**K8s 下发版尤其要注意**：滚动更新会直接杀掉旧 Pod，`preStop` 里来不及做完整的
dump + 归档。正确做法是在触发滚动更新**之前**，先跑
`covhub predeploy <service> <旧版本>`（一条 curl，不需要在流水线节点上装 covhub）。

> 漏跑了也不会静默累加：hub 每轮采集会比对 exec 里的会话启动时刻，发现进程换过就
> 自动结算上一周期。但**重启前最后一个轮询周期的数据仍然会丢**，能主动结算就还是
> 要主动结算。

## systemd（裸机 / 虚拟机）

用 drop-in 片段（`/etc/systemd/system/<unit>.d/covhub.conf`），原始 unit 文件不动，
撤下时删掉这个文件即可：

```ini
[Service]
# 值用 covhub agent-opts my-service 生成
Environment="JAVA_TOOL_OPTIONS=-javaagent:/opt/jacoco-lib/jacocoagent.jar=output=tcpserver,address=0.0.0.0,port=6300,includes=com.example.*,classdumpdir=/tmp/covhub-classes/my-service,sessionid=1.4.2"
Environment="COVHUB_URL=http://covhub.internal:8900"
Environment="COVHUB_TOKEN=<hub 上配的 serve.token>"   # hub 配了令牌时必填，否则 ExecStop 的结算会 401
# 停服前先结算。这里只是一条 curl —— 本机不需要 Python、java 和配置文件。
# 超时保护避免 hub 无响应时卡住重启。
ExecStop=/usr/bin/timeout 60 /opt/bin/covhub-client.sh predeploy my-service
```

`ExecStop` 只在 systemd 自己停服务时触发（`systemctl stop/restart`）。进程被
`kill -9`、机器掉电时不会执行 —— 那种情况下 hub 的断代检测会兜住（自动结算并记一笔），
但最后一个轮询周期的数据就是丢了。真正可靠的做法还是把结算放进部署脚本的第一步。

## 部署脚本里的正确顺序

```bash
set -e
export COVHUB_URL=http://covhub.internal:8900
export COVHUB_TOKEN=...

# 1. 结算旧版本 —— 必须在停服之前
covhub predeploy my-service "$OLD_VERSION"

# 2. 停服、部署、启服
deploy.sh "$NEW_VERSION"

# 3. 把新版本的 class 产物传给 hub，并让配置指向它
#    产物来自 agent 的 classdumpdir，不需要构建流水线配合
tar czf cls.tgz -C /tmp/covhub-classes/my-service .
covhub upload-classes my-service "$NEW_VERSION" cls.tgz --retarget
rm -rf cls.tgz /tmp/covhub-classes/my-service

# 4. 确认新实例的 agent 已就绪
covhub wait-online my-service

# 5. 打一个基线快照：刚结算过的新周期还没有 exec，不先 dump 的话 diagnose 只会说「还没有任何 exec 数据」
covhub dump my-service

# 6. 体检：确认这一版的 class 真的对得上（只打印结果、不会让脚本失败，匹配率要人看；
#    想自动卡住用 Jenkins 库的 covhub.requireMatch）
covhub diagnose my-service
```

源码在构建期由 Hub 同步。构建节点执行 `covhub-client.sh sync-sources my-service "$NEW_VERSION" "$GIT_COMMIT"`，
提交 SHA 取构建前检出的 HEAD。详见 [Git 仓库绑定](../README.md#git-sources)。

整个脚本没有一行 Python —— 六步都是发给 hub 的 HTTP 请求，前五步任何一步非 2xx 都会因
`set -e` 中断部署（`diagnose` 总是 200，它的结果要人看）。

第 3 步是最容易被漏掉的：**class 产物必须跟着版本一起换**，否则新版本的 exec 会和旧
class 对不上，报告全是"未覆盖"**且不会报错**。第 6 步就是为了兜住它 —— 匹配率低会
当场看出来，而不是等一个月后才发现归档的全是废数据。

（`predeploy` 自己也会在归档前做一次同样的体检，匹配率低时告警但**不阻断结算** ——
exec 不可再生，因为对不上就拒绝归档只会两头落空。）

## 前后端分离部署（nginx）

2.3 起看板是独立交付物：产物在版本库的 `web/dist`，不再随 Python 包分发。**前端由 nginx 发，
`/api/*`、`/docs` 与报告目录反代给 hub**，完整模板见 `integration/nginx/covhub.conf`，
一步步的部署步骤与排障对照表见 **ONBOARDING §2.5 / §2.6**。

```sh
scp -r web/dist/* nginx机器:/opt/covhub-web/     # 换版本就是覆盖一遍，不用重启 hub
```

```nginx
root /opt/covhub-web;
location / { try_files $uri $uri/ =404; }        # hash 路由，不要回落 index.html
location /api/ {
    proxy_pass http://127.0.0.1:8900;
    client_max_body_size 200m;                   # 上传接口走原始正文，默认 1m 不够
    proxy_read_timeout 300s;                     # predeploy 要跑 jacococli，几分钟是正常的
}
location = /docs   { proxy_pass http://127.0.0.1:8900; }
location /swagger/ { proxy_pass http://127.0.0.1:8900; }
location ~ ^/[^/]+/(current|versions|unit|artifacts|diff)/ { proxy_pass http://127.0.0.1:8900; }
```

三件要注意的事：

- **前端和 hub 必须在同一个源下。** 控制面的鉴权认 Cookie，hub 一个 CORS 头都不发 ——
  开跨域等于让任意页面替已登录的浏览器调写接口。把前端放到另一个域名就得连 hub 一起反代过去。
- **看板前端免令牌，`/api/*` 与报告目录仍要令牌**，别在 nginx 层再加一套 basic auth
  （hub 的 Cookie 流程会被打断）。第一次打开看板会弹令牌输入框，它调 `POST /api/login`
  换一个 `HttpOnly` Cookie，之后报告链接也一起放行。
- **`COVHUB_URL` 是 hub 的 API 地址，不是看板地址。** `covhub-client.sh` 只打 `/api/*`；Jenkins 共享库
  除 `fetchReport` 取 `/<服务>/versions/<版本>/jacoco.xml` 外也只打 `/api/*`（指 nginx 时这条路径由报告目录那条
  location 反代，同样可用）。指 nginx（`http://covhub.internal`）或直连 hub（`http://hub:8900`）都行；
  直连能少一跳，也不受 nginx 超时限制。

### 不想装 nginx

单机、就一个看板的场景，让 hub 自己托管：把 `web/dist` 拷到 hub 机器上，配置里写

```yaml
serve:
  port: 8900
  token: "..."
  webDir: /opt/covhub/web       # 相对路径按配置文件所在目录解析
```

这就回到 2.2 及以前的形态 —— 一个端口、一个进程，看板和 API 同源，什么都不用反代。

