# Research Assistant v3.10.3 — Docker 离线部署包（tumu 专用）

## 包内容

| 文件 | 说明 |
|------|------|
| `research-assistant-3.10.3-image.tar` | Docker 镜像（含应用 + 全部 Python 依赖，版本号可通过 `APP_VERSION` 参数化） |
| `deploy-tumu.sh` | 一键部署脚本（全部 user 身份，无需 root） |
| `README-部署说明.md` | 本文档 |

## 部署步骤（3 步，全部 user 身份）

### 1. 上传解压
WinSCP 把整个文件夹上传到 tumu 的 `~/` 下，然后：

```bash
# [user]
cd ~/research-assistant-docker-3.10.3
```

### 2. 填 API Key（可选，也可部署后再填）
脚本会自动生成 `~/research-assistant/.env` 模板（`LLM_API_KEY=` 默认留空）。如想预先或部署后修改：

```bash
# [user]
nano ~/research-assistant/.env   # 把 LLM_API_KEY 改成真实 Key（模板默认 DeepSeek，tumu 已验证可连通）
```

### 3. 一键部署

```bash
# [user]
bash deploy-tumu.sh                                # 默认宿主端口 8000、APP_VERSION=3.10.3
PORT=8001 HOST_IP=<服务器IP> bash deploy-tumu.sh   # 端口被占用或需指定访问 IP 时传参
APP_VERSION=3.10.3 bash deploy-tumu.sh              # 显式指定镜像版本标签与 tar 包版本
```

脚本自动完成：端口预检 → 导入镜像 → 建工作区 → 清旧容器 → 启动 → 健康检查。
成功后访问 **http://<HOST_IP>:<端口>**（默认自动探测本机 IP，可通过 `HOST_IP` 覆盖；如通过内网/VPN 访问请确保网络可达）。

## 部署后常用命令（全部 user 身份）

```bash
docker logs -f research-assistant          # 看日志
docker restart research-assistant          # 改完 .env 后重启生效
docker stop research-assistant             # 停止
docker stats research-assistant            # 资源占用
```

## 关键说明

- **工作区（数据持久化）**：`~/research-assistant/workspace/`
  论文产物、会话历史、SQLite 平台库都落在这里，删容器不丢数据。
- **API Key**：`~/research-assistant/.env`（通过 `--env-file` 注入容器环境变量，不将密钥文件挂载进工作区，改后 `docker restart`）。
- **局域网访问**：容器通过 `RA_EXTRA_ORIGINS=${HOST_IP}` 扩展 Origin 守卫白名单。若换域名/换 IP 访问，可传 `HOST_IP=<新IP>` 或 `RA_EXTRA_ORIGINS=<域名或IP>` 重跑部署脚本。
- **首次进入 Web UI**：设置页可图形化改模型配置；「测试连接」可验证 Key。
- **无 Python 环境要求**：镜像内自带 Python 3.11 + 全部依赖（pip --no-index 离线安装）。
- **离线镜像可选组件（LibreOffice / Playwright）**：精简离线镜像**默认未预装** LibreOffice（仅用于 `.docx` → PDF 转换，核心 Word `.docx` 生成、OMML 公式与 Track Changes 导出不受影响）与 Playwright/Chromium（仅用于 `browser` 网页自动化工具，调用时会返回明确提示，不影响对话、文献检索、数据分析与写作）。如需启用，需在离线构建阶段自行扩展 `Dockerfile.offline`。
- **统一声明式工作流**：主线统一使用论文流水线与声明式工作流（含 `quick_zh_paper` 工程/职称论文一键快写）；实验性动态 Python 工作流已归档至 `archive/dynamic-workflow-v3.10.3` 分支。

## 故障排查

| 现象 | 排查 |
|------|------|
| 脚本报端口被占用 | `PORT=8001 bash deploy-tumu.sh` 换端口部署（访问地址同步变为 :8001） |
| 容器起不来 | `docker logs --tail 50 research-assistant` |
| 页面打不开 | `curl http://127.0.0.1:8000/healthz`（服务器本机测）→ 通则是网络/VPN 问题 |
| API 401 | `.env` 里 Key 没填或填错 → 改完 `docker restart research-assistant` |
| LLM 超时 | DeepSeek 应可连通；若换其他服务商确认 tumu 网络可达 |
| 磁盘占用 | `docker system df`；镜像约 210MB / 运行约 740MB |
