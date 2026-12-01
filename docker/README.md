# HRMS 本地开发环境（Docker）

一套可移植的 frappe/erpnext/hrms 开发环境。**脚本里没有任何硬编码的主机路径、密码或缓存依赖**，所有差异都通过环境变量表达。

## 目录里的文件

| 文件 | 作用 | 是否进 git |
| --- | --- | --- |
| `docker-compose.yml` | 通用编排（无宿主路径），服务的默认值都在这里 | 是 |
| `docker-compose.override.yml` | 本机专属挂载（缓存、仓库源码）；Compose 自动叠加 | 否（有 `.example` 模板） |
| `.env` | 本机差异项（端口、代理、缓存路径等） | 否 |
| `.env.example` | 上述配置的完整说明 | 是 |
| `init.sh` | 源码就位 → bench init → 建站 → 装 app → `bench start` | 是 |

## 起停

```bash
cd third-party/hrms/docker
docker compose up -d          # 首次会自动初始化，之后只是启动
docker compose logs -f frappe
docker compose stop           # 数据都在 docker_frappe-home 卷里
```

默认入口：<http://localhost:8000>，`admin` / `admin`；mariadb root `123`。都在 `.env` 里可改。

## 源码从哪来（三级解析）

`init.sh` 对每个 app（frappe、pypika、gunicorn、erpnext、hrms）按顺序找：

1. `APP_SRC_DIR/<app>` —— 仓库里的子模块源码（`docker-compose.override.yml` 把仓库根挂到 `/repo`）
2. `CACHE_DIR/<app>` —— 本机预置的克隆，**可选，纯加速**
3. `*_REPO_URL` —— 现场克隆，可用 `GIT_URL_PREFIX` 加镜像前缀

所以：

- **换一台干净机器**：把 `.env` 复制过去，不要放 `docker-compose.override.yml`（没有缓存也没有仓库挂载），直接 `docker compose up` 即可，脚本会自己 clone；
- **完全离线**：把仓库子模块放在 `APP_SRC_DIR` 指向的目录（已经有），frappe/pypika/gunicorn 三者也能放进去，就不需要网络；
- **改了子模块源码以后**：`FORCE_RESYNC=1 docker compose up -d` 重新同步。

## 预检（不启动、不改动）

```bash
docker compose run --rm -e CHECK_ONLY=1 frappe bash /workspace/init.sh
```

会打印当前各 app 的源码来源、bench 是否存在、镜像源等，不做任何修改。

## 中国网络的默认设置

- npm/yarn：`registry.npmmirror.com`，并且 `init.sh` 会**在 stage 副本**上把 `yarn.lock` 里写死的 `registry.yarnpkg.com` 地址改写成镜像源（yarn 1 会无视 registry 配置直接用 lockfile 里的地址，这是之前 install 卡住的根因）。
- pip：`mirrors.aliyun.com`。
- GitHub 克隆慢/不通时：设 `HTTP_PROXY_URL`（容器走宿主代理），或设 `GIT_URL_PREFIX`（如 `https://ghproxy.net/`）。

## 常见改动

```bash
# 换端口
echo 'WEB_PORT=8080' >> .env

# 换站点名/密码
echo 'SITE_NAME=hrms.lan' >> .env
echo 'ADMIN_PASSWORD=changeme' >> .env

# 重建 bench（会清掉应用与站点，数据卷 mariadb-data 保留）
docker compose down
docker run --rm -v docker_frappe-home:/h alpine sh -c 'rm -rf /h/frappe-bench /h/.bench-src'
docker compose up -d
```