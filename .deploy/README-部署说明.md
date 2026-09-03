# Research Assistant v3.7.4 — Docker 离线部署包（tumu 专用）

## 包内容

| 文件 | 说明 |
|------|------|
| `research-assistant-3.7.4-image.tar` | Docker 镜像（210MB，含应用 + 全部 Python 依赖，已在本机回环验证） |
| `deploy-tumu.sh` | 一键部署脚本（全部 user 身份，无需 root） |
| `README-部署说明.md` | 本文档 |

## 部署步骤（3 步，全部 user 身份）

### 1. 上传解压
WinSCP 把整个文件夹上传到 tumu 的 `~/` 下，然后：

```bash
# [user]
cd ~/research-assistant-docker-3.7.4
```

### 2. 填 API Key（可选，也可部署后再填）
脚本会自动生成 `.env` 模板。如想现在填：

```bash
# [user]
nano .env   # 把 LLM_API_KEY 改成真实 Key（模板默认 DeepSeek，tumu 已验证可连通）
```

### 3. 一键部署

```bash
# [user]
bash deploy-tumu.sh              # 默认宿主端口 8000
PORT=8001 bash deploy-tumu.sh    # 端口被占用时换端口（如 tumu 的 8000 已被 Hermes 网关占用）
```

脚本自动完成：端口预检 → 导入镜像 → 建工作区 → 清旧容器 → 启动 → 健康检查。
成功后访问 **http://10.88.112.46:<端口>**（本机需在 NetBird VPN 内）。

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
- **API Key**：`~/research-assistant/.env`（只读挂载进容器，改后 `docker restart`）。
- **局域网访问**：容器已注入 `RA_EXTRA_ORIGINS=10.88.112.46`（Origin 守卫白名单扩展，
  本次为此新增的代码改动，已回归测试）。若换域名/换 IP 访问，把它加进该变量并重启容器。
- **首次进入 Web UI**：设置页可图形化改模型配置；「测试连接」可验证 Key。
- **无 Python 环境要求**：镜像内自带 Python 3.11 + 全部依赖（pip --no-index 离线安装）。

## 故障排查

| 现象 | 排查 |
|------|------|
| 脚本报端口被占用 | `PORT=8001 bash deploy-tumu.sh` 换端口部署（访问地址同步变为 :8001） |
| 容器起不来 | `docker logs --tail 50 research-assistant` |
| 页面打不开 | `curl http://127.0.0.1:8000/api/status`（服务器本机测）→ 通则是网络/VPN 问题 |
| API 401 | `.env` 里 Key 没填或填错 → 改完 `docker restart research-assistant` |
| LLM 超时 | DeepSeek 应可连通；若换其他服务商确认 tumu 网络可达 |
| 磁盘占用 | `docker system df`；镜像 210MB / 运行约 740MB |
