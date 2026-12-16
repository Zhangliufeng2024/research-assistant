#!/usr/bin/env bash
# Research Assistant — tumu 服务器一键部署脚本
# 身份：全部命令以 **user** 身份执行（user 在 docker 组，无需 sudo/root）
# 用法：把本脚本与 research-assistant-${APP_VERSION}-image.tar 放在同一目录后执行
#       bash deploy-tumu.sh
#       宿主端口默认 8000，被占用时换端口：PORT=8001 bash deploy-tumu.sh
#       可选环境变量：APP_VERSION（默认 3.10.6）、BIND_ADDR（默认 127.0.0.1）、
#                    HOST_IP（默认自动检测或 127.0.0.1）

set -euo pipefail

APP_NAME="research-assistant"
APP_VERSION="${APP_VERSION:-3.10.6}"
APP_TAG="${APP_TAG:-$APP_VERSION}"
IMAGE_TAR="${IMAGE_TAR:-research-assistant-${APP_VERSION}-image.tar}"
INSTALL_DIR="${INSTALL_DIR:-$HOME/research-assistant}"
# 宿主机映射地址与端口（默认仅绑定 127.0.0.1:8000；如需局域网暴露请显式设 BIND_ADDR=0.0.0.0 并配置反代鉴权）
BIND_ADDR="${BIND_ADDR:-127.0.0.1}"
PORT="${PORT:-8000}"
# 宿主机访问 IP（默认自动检测本机首 IP，可通过 HOST_IP=... 显式指定）
HOST_IP="${HOST_IP:-$(hostname -I 2>/dev/null | awk '{print $1}')}"
HOST_IP="${HOST_IP:-127.0.0.1}"

echo "=============================================="
echo " Research Assistant ${APP_VERSION} — tumu 部署"
echo "=============================================="

# [user] 0. 前置检查
command -v docker >/dev/null || { echo "ERROR: docker 命令不可用"; exit 1; }
[ -f "$IMAGE_TAR" ] || { echo "ERROR: 找不到 $IMAGE_TAR（请与本脚本放同一目录）"; exit 1; }
if ss -tln 2>/dev/null | grep -qE ":${PORT}[[:space:]]"; then
    echo "ERROR: 宿主端口 ${PORT} 已被占用，请换端口重跑：PORT=8001 bash deploy-tumu.sh"
    exit 1
fi

# [user] 1. 导入镜像
echo ""
echo "[1/5] 导入镜像（约 1-2 分钟）..."
docker load -i "$IMAGE_TAR"
docker image inspect "${APP_NAME}:${APP_TAG}" >/dev/null \
    || { echo "ERROR: 镜像导入失败"; exit 1; }
echo "  OK: ${APP_NAME}:${APP_TAG} 已导入"

# [user] 2. 准备工作区与配置
echo ""
echo "[2/5] 准备工作区 ${INSTALL_DIR}/ ..."
# 注意：镜像内以非 root 用户 appuser（UID 1000）运行；若宿主机当前用户不是 UID 1000，
# 需确保以下两个 bind-mount 目录对 UID 1000 可读写（如 chown -R 1000:1000 或调整目录权限）。
mkdir -p "$INSTALL_DIR/workspace" "$INSTALL_DIR/config"

if [ ! -f "$INSTALL_DIR/.env" ]; then
    (
        umask 077
        cat > "$INSTALL_DIR/.env" << 'ENVEOF'
# ==== 必填：写作模型（OpenAI 兼容接口，DeepSeek 已验证可连通）====
LLM_API_KEY=
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat

# ==== 可选：图像生成 ====
# IMAGE_API_KEY=
# IMAGE_BASE_URL=https://api.openai.com/v1
# IMAGE_MODEL=gpt-image-1

# ==== 可选：搜索/文献 ====
# PARALLEL_API_KEY=
# SEMANTIC_SCHOLAR_API_KEY=
# OPENALEX_EMAIL=

# ==== 可选：预算硬闸门与自定义定价（主线统一使用声明式工作流含 quick_zh_paper；动态工作流已归档至 archive/dynamic-workflow-v3.10.4） ====
# RA_MAX_COST_USD=10
# RA_MAX_TOKENS=500000
# RA_MAX_TURNS=50
# RA_CUSTOM_MODEL_PRICES={"my-model":{"input":1.0,"output":3.0}}
ENVEOF
    )
    chmod 600 "$INSTALL_DIR/.env"
    echo "  已生成 $INSTALL_DIR/.env 模板（权限已收紧为 600）—— 请编辑填入真实 API Key！"
    echo "    nano $INSTALL_DIR/.env"
else
    chmod 600 "$INSTALL_DIR/.env"
    echo "  已存在 .env，跳过模板生成（已确保权限为 600）"
fi

# [user] 3. 停止并移除旧容器（保留数据卷/工作区）
echo ""
echo "[3/5] 清理同名旧容器（工作区数据不受影响）..."
docker rm -f "$APP_NAME" 2>/dev/null && echo "  旧容器已移除" || echo "  无旧容器"

# [user] 4. 启动容器
echo ""
echo "[4/5] 启动容器..."
if [ "$BIND_ADDR" != "127.0.0.1" ] && [ "$BIND_ADDR" != "::1" ]; then
    echo "  [安全提示] 当前 BIND_ADDR=${BIND_ADDR} 非本机回环地址："
    echo "             1) 请前置 TLS 反向代理并配置身份鉴权，避免直接裸露到局域网/公网；"
    echo "             2) 非回环访问默认不会向首页自动注入 API Token（未开启 RA_ALLOW_REMOTE_TOKEN_INJECTION），"
    echo "                远端用户需手动输入 Token。"
fi
# RA_EXTRA_ORIGINS=${HOST_IP}：放行从指定/局域网 IP 访问 Web UI（Origin 守卫白名单扩展）
# 默认仅映射 127.0.0.1:${PORT}:8000，不开启远程免密 Token 注入（RA_ALLOW_REMOTE_TOKEN_INJECTION）。
# 配置优先级说明：--env-file "$INSTALL_DIR/.env" 仅作为容器启动时的环境变量初值；
# Web UI「设置」页保存的配置会持久化到 /home/appuser/.research-assistant/ResearchAssistant/.env
# （即宿主机 $INSTALL_DIR/config），并由 load_project_env(..., override=True) 覆盖环境变量，
# 且核心 LLM 四键（LLM_API_KEY/BASE_URL/MODEL/PROVIDER）以全局配置为终局裁决。
# 若需改回完全由 $INSTALL_DIR/.env 控制，需同步清理 $INSTALL_DIR/config 下对应的持久化键。
docker run -d \
    --name "$APP_NAME" \
    --restart unless-stopped \
    -p "${BIND_ADDR}:${PORT}:8000" \
    --env-file "$INSTALL_DIR/.env" \
    -v "$INSTALL_DIR/workspace:/app/workspace" \
    -v "$INSTALL_DIR/config:/home/appuser/.research-assistant" \
    -e RA_EXTRA_ORIGINS="${RA_EXTRA_ORIGINS:-$HOST_IP}" \
    "${APP_NAME}:${APP_TAG}"

# [user] 5. 健康验证
echo ""
echo "[5/5] 等待启动并验证..."
sleep 8
HEALTH_HOST="127.0.0.1"
if [ "$BIND_ADDR" != "0.0.0.0" ] && [ "$BIND_ADDR" != "::" ]; then
    if [[ "$BIND_ADDR" == *:* && "$BIND_ADDR" != \[*\] ]]; then
        HEALTH_HOST="[${BIND_ADDR}]"
    else
        HEALTH_HOST="$BIND_ADDR"
    fi
fi
for i in 1 2 3 4 5; do
    if curl -sf -o /dev/null --max-time 5 "http://${HEALTH_HOST}:${PORT}/healthz"; then
        echo ""
        echo "=============================================="
        echo " 部署成功！"
        echo "=============================================="
        if [ "$BIND_ADDR" = "127.0.0.1" ] || [ "$BIND_ADDR" = "::1" ]; then
            echo " Web UI:      http://127.0.0.1:${PORT}（默认仅本机回环可访问）"
            echo " 安全提示:    推荐通过 SSH 端口转发或带鉴权的 TLS 反向代理访问；"
            echo "              若需局域网暴露（BIND_ADDR=0.0.0.0），请务必配置反代鉴权并手动输入 Token，"
            echo "              不要开启远程免密 Token 注入。"
        else
            echo " Web UI:      http://${HOST_IP}:${PORT}（绑定地址: ${BIND_ADDR}）"
            echo " 安全提示:    局域网/公网暴露需配置反代鉴权与手动输入 Token（未开启远程免密 Token 注入）"
        fi
        echo " 配置文件:    $INSTALL_DIR/.env（权限 600）"
        echo " 工作区:      $INSTALL_DIR/workspace"
        echo " 日志:        docker logs -f $APP_NAME"
        echo " API Key 配置: nano $INSTALL_DIR/.env 后执行"
        echo "              docker restart $APP_NAME"
        echo "=============================================="
        exit 0
    fi
    echo "  等待应用就绪... ($i/5)"
    sleep 6
done

echo "WARNING: 健康检查未通过，查看日志排查："
echo "  docker logs --tail 50 $APP_NAME"
exit 1
