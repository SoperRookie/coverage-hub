#!/bin/sh
# 在仓库根目录运行。只初始化本机目录，不覆盖已有配置、令牌或数据库。
set -eu
umask 077
test -f covhub.py && test -f docs/deploy/covhub.yaml.example || {
    echo "请在项目根目录执行 sh docs/deploy/bootstrap.sh" >&2
    exit 2
}
state=${1:-/var/lib/coverage-hub}
mkdir -p "$state" "$state/ssh"
if [ ! -f "$state/covhub.yaml" ]; then
    cp docs/deploy/covhub.yaml.example "$state/covhub.yaml"
fi
if [ ! -f "$state/hub.env" ]; then
    key=$(openssl rand -hex 32)
    cat > "$state/hub.env" <<ENV
COVHUB_TOKEN=$key
GIT_SSH_COMMAND="ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/var/lib/coverage-hub/ssh/known_hosts -i /var/lib/coverage-hub/ssh/id_ed25519 -o IdentitiesOnly=yes"
ENV
fi
echo "初始化完成。启动后用 $state/hub.env 中的 COVHUB_TOKEN 登录看板，进入系统设置。"
