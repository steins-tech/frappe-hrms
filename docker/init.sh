#!/bin/bash
#
# 一键初始化并启动 frappe bench（frappe + erpnext + hrms）。
#
# 设计原则：脚本本身不含任何硬编码的主机路径或密码，全部来自环境变量（docker/.env）。
# 源码按三级解析，缺哪级就用下一级：
#   1) APP_SRC_DIR/<app>   —— 仓库里已有的源码（子模块 / 只读挂载）
#   2) CACHE_DIR/<app>     —— 本机预置的克隆（可选，纯加速，没有也能跑）
#   3) *_REPO_URL          —— 现场克隆（可用 GIT_URL_PREFIX 指向镜像/代理）
#
# 只读检查：CHECK_ONLY=1 bash init.sh  —— 打印将要做什么，不做任何修改。
set -e

# ------------------------------------------------------------------ 配置
CACHE_DIR=${CACHE_DIR:-/cache}
APP_SRC_DIR=${APP_SRC_DIR:-}
STAGE_DIR=${STAGE_DIR:-/home/frappe/.bench-src}
BENCH_DIR=${BENCH_DIR:-/home/frappe/frappe-bench}

SITE_NAME=${SITE_NAME:-hrms.localhost}
DB_HOST=${DB_HOST:-mariadb}
DB_ROOT_USER=${DB_ROOT_USER:-root}
DB_ROOT_PASSWORD=${DB_ROOT_PASSWORD:-123}
ADMIN_PASSWORD=${ADMIN_PASSWORD:-admin}
REDIS_CACHE_URL=${REDIS_CACHE_URL:-redis://redis:6379}
REDIS_QUEUE_URL=${REDIS_QUEUE_URL:-redis://redis:6379}
REDIS_SOCKETIO_URL=${REDIS_SOCKETIO_URL:-redis://redis:6379}

NPM_REGISTRY=${NPM_REGISTRY:-https://registry.npmmirror.com}
PIP_MIRROR=${PIP_MIRROR:-https://mirrors.aliyun.com/pypi/simple/}

APPLICATIONS=${APPLICATIONS:-erpnext hrms}
INSTALL_APPS=${INSTALL_APPS:-hrms}
PRIMARY_APP=${PRIMARY_APP:-hrms}

GIT_URL_PREFIX=${GIT_URL_PREFIX:-}
GIT_DEPTH=${GIT_DEPTH:-1}
FRAPPE_REPO_URL=${FRAPPE_REPO_URL:-https://github.com/frappe/frappe}
FRAPPE_BRANCH=${FRAPPE_BRANCH:-}
ERPNEXT_REPO_URL=${ERPNEXT_REPO_URL:-https://github.com/frappe/erpnext}
ERPNEXT_BRANCH=${ERPNEXT_BRANCH:-}
HRMS_REPO_URL=${HRMS_REPO_URL:-https://github.com/frappe/hrms}
HRMS_BRANCH=${HRMS_BRANCH:-}
PYPIKA_REPO_URL=${PYPIKA_REPO_URL:-https://github.com/frappe/pypika}
PYPIKA_BRANCH=${PYPIKA_BRANCH:-}
GUNICORN_REPO_URL=${GUNICORN_REPO_URL:-https://github.com/frappe/gunicorn}
GUNICORN_BRANCH=${GUNICORN_BRANCH:-}

FORCE_RESYNC=${FORCE_RESYNC:-0}
DEVELOPER_MODE=${DEVELOPER_MODE:-1}
ENABLE_SCHEDULER=${ENABLE_SCHEDULER:-1}
POST_SETUP_SCRIPT=${POST_SETUP_SCRIPT:-}
START_BENCH=${START_BENCH:-1}
CHECK_ONLY=${CHECK_ONLY:-0}

stage_dir() { echo "$STAGE_DIR/$1"; }

url_for() {
    case "$1" in
        frappe)   echo "$FRAPPE_REPO_URL" ;;
        erpnext)  echo "$ERPNEXT_REPO_URL" ;;
        hrms)     echo "$HRMS_REPO_URL" ;;
        pypika)   echo "$PYPIKA_REPO_URL" ;;
        gunicorn) echo "$GUNICORN_REPO_URL" ;;
        *)        echo "" ;;
    esac
}

branch_for() {
    case "$1" in
        frappe)   echo "$FRAPPE_BRANCH" ;;
        erpnext)  echo "$ERPNEXT_BRANCH" ;;
        hrms)     echo "$HRMS_BRANCH" ;;
        pypika)   echo "$PYPIKA_BRANCH" ;;
        gunicorn) echo "$GUNICORN_BRANCH" ;;
        *)        echo "" ;;
    esac
}

# 源码查找：仓库优先（它是事实来源），其次本地缓存
resolve_source() {
    local name=$1 dir
    for dir in "$APP_SRC_DIR" "$CACHE_DIR"; do
        [ -n "$dir" ] || continue
        if [ -e "$dir/$name" ] && [ -n "$(ls -A "$dir/$name" 2>/dev/null)" ]; then
            echo "$dir/$name"
            return 0
        fi
    done
    return 1
}

# 把某个 app 的源码放到 STAGE_DIR（可写、已做过镜像改写），供 bench 使用
prepare_source() {
    local name=$1 dest src
    dest=$(stage_dir "$name")

    if [ -d "$dest" ] && [ "$FORCE_RESYNC" != "1" ]; then
        echo "[src] $name: 复用 $dest"
        return 0
    fi

    mkdir -p "$STAGE_DIR"
    rm -rf "$dest"

    if src=$(resolve_source "$name"); then
        echo "[src] $name <- $src"
        # 本地克隆（保留 git 历史、不依赖宿主 uid 权限）
        git clone --quiet "$src" "$dest" 2>/dev/null \
            || { rm -rf "$dest"; cp -a "$src" "$dest"; }
        return 0
    fi

    local url branch
    url="${GIT_URL_PREFIX}$(url_for "$name")"
    branch=$(branch_for "$name")
    echo "[src] $name <- clone $url ${branch:+（分支 $branch）}"
    if [ -z "$url" ]; then
        echo "ERROR: 找不到 $name 的源码，也没有配置 $(echo "$name" | tr '[:lower:]' '[:upper:]')_REPO_URL" >&2
        exit 1
    fi
    if [ -n "$branch" ]; then
        git clone ${GIT_DEPTH:+--depth "$GIT_DEPTH"} --branch "$branch" "$url" "$dest"
    else
        git clone ${GIT_DEPTH:+--depth "$GIT_DEPTH"} "$url" "$dest"
    fi
}

# yarn 1 会优先用 yarn.lock 里写死的 tarball 地址，registry 配置被绕过。
# 统一改写成 NPM_REGISTRY，幂等；在 stage 副本上改，所以不需要预置打过补丁的缓存。
mirror_lockfiles() {
    local lock base
    find "$STAGE_DIR" -name yarn.lock -not -path "*/node_modules/*" 2>/dev/null | while read -r lock; do
        grep -q "registry\.yarnpkg\.com\|registry\.npmjs\.org" "$lock" || continue
        sed -i \
            -e "s#https://registry\.yarnpkg\.com#${NPM_REGISTRY}#g" \
            -e "s#https://registry\.npmjs\.org#${NPM_REGISTRY}#g" \
            -e "s#http://registry\.npmjs\.org#${NPM_REGISTRY}#g" \
            "$lock"
        base=$(basename "$(dirname "$lock")")
        echo "[mirror] $base/yarn.lock -> ${NPM_REGISTRY}"
    done
}

report_config() {
    echo "[cfg] CACHE_DIR=$CACHE_DIR"
    echo "[cfg] APP_SRC_DIR=${APP_SRC_DIR:-<未设置>}"
    echo "[cfg] STAGE_DIR=$STAGE_DIR"
    echo "[cfg] BENCH_DIR=$BENCH_DIR"
    echo "[cfg] SITE_NAME=$SITE_NAME  DB_HOST=$DB_HOST  APPS=$APPLICATIONS  INSTALL=$INSTALL_APPS"
    echo "[cfg] NPM_REGISTRY=$NPM_REGISTRY"
    echo "[cfg] PIP_MIRROR=$PIP_MIRROR"
    echo "[cfg] GIT_URL_PREFIX=${GIT_URL_PREFIX:-<直连>}  GIT_DEPTH=$GIT_DEPTH"
}

# ------------------------------------------------------------------ 1. 预检
report_config

if [ -d "$BENCH_DIR/apps/frappe" ] && [ -f "$BENCH_DIR/sites/apps.txt" ]; then
    echo "[plan] bench 已存在，跳过 init（需要重建请删掉 $BENCH_DIR 或设 FORCE_RESYNC=1）"
fi

NEEDED="frappe pypika gunicorn $(echo "$APPLICATIONS" | tr ' ' '\n' | grep -v '^frappe$' | tr '\n' ' ')"
for name in $NEEDED; do
    if src=$(resolve_source "$name"); then
        echo "[plan] $name: 本地可用 <- $src"
    else
        echo "[plan] $name: 需克隆 <- ${GIT_URL_PREFIX}$(url_for "$name")"
    fi
done

if [ "$CHECK_ONLY" = "1" ]; then
    echo "[check] CHECK_ONLY=1，未做任何修改。"
    exit 0
fi

# ------------------------------------------------------------------ 2. 环境准备
# /cache 可能是宿主用户建的（uid 1001），容器里是 frappe（uid 1000）
git config --global --add safe.directory '*' || true

npm config set registry "$NPM_REGISTRY"
yarn config set registry "$NPM_REGISTRY"
yarn config set network-timeout 600000
pip config set global.index-url "$PIP_MIRROR"

export PATH="${NVM_DIR}/versions/node/v${NODE_VERSION_DEVELOP}/bin/:${PATH}"

# ------------------------------------------------------------------ 3. 源码就位
prepare_source frappe
prepare_source pypika
prepare_source gunicorn
for app in $APPLICATIONS; do
    prepare_source "$app"
done
mirror_lockfiles

# frappe 的依赖里有 git+ 形式的 pypika / gunicorn，指向上游仓库；
# 统一重定向到本地 stage 副本，这样离线也能装、也不吃 GitHub 的网络。
git config --global url."file://$(stage_dir pypika)".insteadOf "$PYPIKA_REPO_URL"
git config --global url."file://$(stage_dir pypika)".insteadOf "https://github.com/frappe/pypika"
git config --global url."file://$(stage_dir gunicorn)".insteadOf "$GUNICORN_REPO_URL"
git config --global url."file://$(stage_dir gunicorn)".insteadOf "https://github.com/frappe/gunicorn"

# ------------------------------------------------------------------ 4. bench init
if [ ! -d "$BENCH_DIR/apps/frappe" ] || [ ! -f "$BENCH_DIR/sites/apps.txt" ]; then
    if [ -d "$BENCH_DIR" ]; then
        echo "[bench] 清理上次未完成的 bench"
        rm -rf "$BENCH_DIR"
    fi
    echo "[bench] bench init"
    bench init --skip-redis-config-generation --frappe-path "$(stage_dir frappe)" "$BENCH_DIR"
    cd "$BENCH_DIR"

    bench set-mariadb-host "$DB_HOST"
    bench set-redis-cache-host "$REDIS_CACHE_URL"
    bench set-redis-queue-host "$REDIS_QUEUE_URL"
    bench set-redis-socketio-host "$REDIS_SOCKETIO_URL"

    # 由 compose 负责起 redis，Procfile 里不要重复；开发时不跑 watch
    sed -i '/redis/d' ./Procfile
    sed -i '/watch/d' ./Procfile

    for app in $APPLICATIONS; do
        echo "[bench] get-app $app"
        bench get-app "$app" "$(stage_dir "$app")"
    done
else
    echo "[bench] 已存在，跳过 init"
    cd "$BENCH_DIR"
fi

# ------------------------------------------------------------------ 5. 站点
site_db_exists() {
    local conf="$BENCH_DIR/sites/$SITE_NAME/site_config.json"
    [ -f "$conf" ] || return 1
    local db
    db=$(sed -n 's/.*"db_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$conf")
    [ -n "$db" ] || return 1
    mariadb -h "$DB_HOST" -u"$DB_ROOT_USER" -p"$DB_ROOT_PASSWORD" -N \
        -e "SHOW DATABASES LIKE '$db'" 2>/dev/null | grep -q . || return 1
    # 被中断的 new-site 会留下空库（没有 tabSingles），不能当成功
    mariadb -h "$DB_HOST" -u"$DB_ROOT_USER" -p"$DB_ROOT_PASSWORD" -N -D "$db" \
        -e "SHOW TABLES LIKE 'tabSingles'" 2>/dev/null | grep -q .
}

if ! site_db_exists; then
    echo "[site] 创建 $SITE_NAME"
    rm -rf "$BENCH_DIR/sites/$SITE_NAME"
    bench new-site "$SITE_NAME" \
        --force \
        --mariadb-root-password "$DB_ROOT_PASSWORD" \
        --admin-password "$ADMIN_PASSWORD" \
        --no-mariadb-socket

    [ "$DEVELOPER_MODE" = "1" ] && bench --site "$SITE_NAME" set-config developer_mode 1
    [ "$ENABLE_SCHEDULER" = "1" ] && bench --site "$SITE_NAME" enable-scheduler
    bench use "$SITE_NAME"
else
    echo "[site] $SITE_NAME 已存在，跳过创建"
fi

# 幂等：重复执行只会打印 "already installed"
for app in $INSTALL_APPS; do
    echo "[site] install-app $app"
    bench --site "$SITE_NAME" install-app "$app"
done

if [ -n "$POST_SETUP_SCRIPT" ] && [ -f "$POST_SETUP_SCRIPT" ]; then
    echo "[site] 执行 $POST_SETUP_SCRIPT"
    bench --site "$SITE_NAME" execute \
        "exec(open('$POST_SETUP_SCRIPT').read(), globals())"
fi

bench --site "$SITE_NAME" clear-cache

# ------------------------------------------------------------------ 6. 启动
if [ "$START_BENCH" = "1" ]; then
    echo "[run] bench start"
    exec bench start
else
    echo "[run] START_BENCH=0，容器保持空闲"
    exec sleep infinity
fi