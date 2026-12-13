# Docker 部署指南（离线镜像 · 适配内网/受限网络服务器）

> **适用版本**：v3.10.3
> **流程**：本地 Windows 构建镜像并导出 tar → 上传目标服务器 → `docker load` + 一键脚本部署。
> 受限网络服务器无法访问 Docker Hub / PyPI / GitHub，因此**不在服务器上构建**，镜像与依赖全部离线携带。

> ⚠️ **废弃说明**：仓库根目录的 `Dockerfile`、`docker-compose.yml`、`requirements.txt`、
> `scripts/docker-deploy.ps1` 与 `docs/DEPLOYMENT.md` 是早期"服务器在线构建"方案的产物，
> **已废弃勿用**（离线环境拉不到基础镜像与依赖）。标准流程以本文与 `.deploy/` 为准。

---

## 一、方案总览

| 环节 | 位置 | 要点 |
|------|------|------|
| 构建上下文 | 仓库 `.deploy/` | `Dockerfile.offline` + `requirements.txt` + `wheels/`（生成）+ `research_assistant/`、`.claude/`（源码副本） |
| 镜像构建 | 本地 Windows（Docker Desktop） | 基础镜像走 daocloud 镜像源；`--provenance=false --sbom=false` 兼容 Docker 20.10 |
| 本地验证 | 容器回环测试 | 4 断言：静态页 200 / API 200 / RA_EXTRA_ORIGINS 放行 200 / 恶意 Origin 403 |
| 交付物 | `dist-deploy/research-assistant-docker-3.10.3.tar.gz` | 镜像 tar（含 manifest.json）+ `deploy-tumu.sh` + `README-部署说明.md` |
| 服务器部署 | 目标服务器，全部 **user** 身份 | `bash deploy-tumu.sh` 一键完成 |

## 二、本地构建步骤（Windows）

### 1. 下载依赖 wheels（cp311 manylinux2014，安装阶段全程不访问外网）

```bash
cd .deploy
python -m pip download \
    --platform manylinux2014_x86_64 --implementation cp \
    --python-version 3.11 --only-binary=:all: \
    -r requirements.txt \
    -i https://pypi.tuna.tsinghua.edu.cn/simple -d wheels/
```

⚠️ **uvloop 陷阱**：`uvicorn[standard]` 的 extras 在批量下载时可能漏掉 uvloop，
下载后必须验证，缺了单独补：

```bash
ls wheels/ | grep -i uvloop || python -m pip download \
    --platform manylinux2014_x86_64 --implementation cp \
    --python-version 3.11 --only-binary=:all: \
    uvloop -i https://pypi.tuna.tsinghua.edu.cn/simple -d wheels/
```

### 2. 基础镜像（Docker Hub 直连不通，走 daocloud 镜像源后打 tag）

```bash
docker pull docker.m.daocloud.io/library/python:3.11-slim
docker tag docker.m.daocloud.io/library/python:3.11-slim python:3.11-slim
```

### 3. 同步源码与技能副本（构建上下文内的生成物，不入库）

```bash
rm -rf .deploy/research_assistant .deploy/.claude
cp -r research_assistant .deploy/research_assistant
cp -r .claude .deploy/.claude
find .deploy/research_assistant .deploy/.claude -name "__pycache__" -type d -exec rm -rf {} +
```

同步后用 `diff -rq` 与主源码树核对，并确认没有嵌套副本
（`.deploy/research_assistant/research_assistant/` 一旦出现即为死副本）。

### 4. 构建

```bash
docker build --provenance=false --sbom=false \
    --build-arg APP_VERSION=3.10.3 \
    -f .deploy/Dockerfile.offline -t research-assistant:3.10.3 .deploy
```

`--provenance=false --sbom=false`：新版构建器默认附加 attestation manifest，
会导致部分旧版 Docker（如 20.10）`docker load` 报错，必须关闭。

### 5. 导出镜像并本地回环验证

```bash
docker save research-assistant:3.10.3 -o .deploy/research-assistant-3.10.3-image.tar

# 启动验证容器（RA_EXTRA_ORIGINS 模拟局域网访问场景）
docker run -d --name ra-verify -p 18000:8000 \
    -e RA_EXTRA_ORIGINS=192.0.2.10 research-assistant:3.10.3

# 5 断言（git-bash 下 curl 用 -o <文件>，不要用 -o /dev/null——后者退出码恒 23）
# 默认启用每进程 API Token 鉴权：未带 Token 访问 /api/status 返回 401；
# 本机回环请求首页 GET / 会自动注入 window.__RA_API_TOKEN__，提取后通过 X-RA-Token 传入。
curl -s -o /tmp/a.html -w "%{http_code}" http://127.0.0.1:18000/                  # 200
curl -s -o /tmp/b0.json -w "%{http_code}" http://127.0.0.1:18000/api/status       # 401（无 Token 拒绝）
TOKEN=$(sed -n 's/.*window\.__RA_API_TOKEN__="\([^"]*\)".*/\1/p' /tmp/a.html)
curl -s -o /tmp/b.json -w "%{http_code}" \
    -H "X-RA-Token: $TOKEN" http://127.0.0.1:18000/api/status                   # 200（无 Origin + 有效 Token）
curl -s -o /tmp/c.json -w "%{http_code}" \
    -H "X-RA-Token: $TOKEN" -H "Origin: http://192.0.2.10:18000" \
    http://127.0.0.1:18000/api/status                                            # 200（白名单放行）
curl -s -o /tmp/d.json -w "%{http_code}" \
    -H "X-RA-Token: $TOKEN" -H "Origin: http://evil.example.com" \
    http://127.0.0.1:18000/api/status                                            # 403（恶意 Origin 拒绝）

# 若仅做 Origin 白名单验证且希望跳过 Token，可临时传 -e RA_DISABLE_API_TOKEN=1（勿用于生产）
```

验证通过后 `docker rm -f ra-verify`。

### 6. 打包交付物

```bash
mkdir -p dist-deploy/research-assistant-docker-3.10.3
cp .deploy/research-assistant-3.10.3-image.tar .deploy/deploy-tumu.sh \
   ".deploy/README-部署说明.md" dist-deploy/research-assistant-docker-3.10.3/
tar czf dist-deploy/research-assistant-docker-3.10.3.tar.gz \
    -C dist-deploy research-assistant-docker-3.10.3
```

## 三、目标服务器部署（3 步，全部 **user** 身份）

1. 上传 `dist-deploy/research-assistant-docker-3.10.3.tar.gz` 到服务器 `~/` 后解压；
2. （可选）`nano .env` 预填 `LLM_API_KEY`（模板默认 DeepSeek）；
3. `bash deploy-tumu.sh` —— 自动：端口预检 → 导入镜像 → 建 `~/research-assistant/workspace` →
   生成 `.env` 模板 → 清旧容器 → `docker run`（注入 `RA_EXTRA_ORIGINS=${HOST_IP}`）→ 健康检查。
   宿主端口默认 8000，被占用时换端口：`PORT=8001 bash deploy-tumu.sh`（仅映射侧变更，
   容器内仍 8000）。

成功后访问 **http://<服务器IP>:<端口>**（如通过内网或 VPN 访问，请确保对应网段可达）。
详细说明见交付包内 `README-部署说明.md`。

## 四、镜像设计要点

- **wheels 单独一行 COPY**：`COPY wheels ./wheels/` 不能与其它源合并写成
  `COPY requirements.txt wheels/ ./`——否则 wheels 内容平铺进 /app，`pip --find-links` 找不到任何包。
- **源码树运行**：`ENV PYTHONPATH=/app` + uvicorn `--factory` 启动，不走 `pip install -e`
  （避免 hatchling 构建后端依赖，离线环境装不了）。
- **.claude 位置**：`COPY .claude/ ./.claude/` 放 `/app/.claude`——lifespan 以
  research_assistant 的**父目录**为 package_dir 查找技能目录。
- **工作区 = cwd**：`WORKDIR /app/workspace`（volume 挂载），运行时 `.ra/`、`writing_outputs/` 落在这里。
- **非 root**：镜像内 `appuser`（uid 1000），与服务器侧 user 拥有的 volume 权限对齐。
- **RA_EXTRA_ORIGINS**：`web/app.py` Origin 守卫的白名单扩展（默认不设置时仅回环，行为不变）；
  浏览器经服务器 IP 访问时 Origin 非回环，不放行则 API/WS 全部 403。
- **HEALTHCHECK 用 curl**：python:3.11-slim 无 curl，Dockerfile 内 apt 安装。
- **可选组件说明（LibreOffice 与 Playwright 均不预装）**：
  - **LibreOffice（可选，用于 `.docx` → PDF 转换）**：精简离线镜像未安装 LibreOffice，核心 Word (`.docx`) 生成、OMML 公式与 Track Changes 导出均不受影响；如服务器需要自动转 PDF，可在离线构建阶段自行扩展 `Dockerfile.offline` 安装 `libreoffice-writer`（及中文字体，镜像体积将增加约 400–600 MB）。
  - **Playwright / Chromium（可选，用于 `browser` 网页自动化工具）**：镜像注册了 `browser` 工具但未预装 Playwright 与浏览器内核，调用时会返回明确的提示（"浏览器自动化未安装"），不影响对话、学术检索、数据分析与论文写作功能；如需启用，需在构建机额外打包 `playwright` wheel 与浏览器二进制。
- **统一声明式工作流**：主线统一使用论文流水线与声明式工作流（含 `quick_zh_paper`）；实验性动态 Python 工作流已归档至 `archive/dynamic-workflow-v3.10.3` 分支。

## 五、构建侧故障排查

| 问题 | 处置 |
|------|------|
| `docker load` 在 Docker 20.10 报错 | 构建时必须 `--provenance=false --sbom=false` |
| 容器启动报 uvloop 缺失 | 见上文"uvloop 陷阱"，单独补下后重建 |
| git-bash curl 断言恒失败（退出码 23） | `-o /dev/null` 改为 `-o <文件> -w "%{http_code}"` |
| 容器启动 ModuleNotFoundError: research_assistant | 确认 `ENV PYTHONPATH=/app` 且 `.claude` 在 `/app/.claude` |
| 镜像内出现 `research_assistant/research_assistant/` 嵌套死副本 | 同步源码副本时上下文不干净所致；功能无害但应清理后重建（v3.7.4 交付物存在该副本，已验证无害） |

## 六、服务器运维速查（全部 **user** 身份）

```bash
docker logs -f research-assistant        # 实时日志
docker restart research-assistant        # 改 ~/research-assistant/.env 后重启生效
docker stop research-assistant           # 停止（start 恢复）
docker stats research-assistant          # 资源占用
docker exec -it research-assistant bash  # 进入容器调试
docker system df                         # 磁盘占用（镜像 210MB / 运行约 740MB）
```

升级新版本：重新走"本地构建 → 打包 → 上传"，`deploy-tumu.sh` 会自动 `docker rm -f`
旧容器并复用同一工作区与 `.env`，数据不丢。

---

*文档版本：v3.10.3（离线镜像流程） · 更新时间：2026-12-12*
