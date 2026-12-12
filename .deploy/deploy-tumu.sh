#!/usr/bin/env bash
# Research Assistant — tumu 服务器一键部署脚本
# 身份：全部命令以 **user** 身份执行（user 在 docker 组，无需 sudo/root）
# 用法：把本脚本与 research-assistant-${APP_VERSION}-image.tar 放在同一目录后执行
#       bash deploy-tumu.sh
#       宿主端口默认 8000，被占用时换端口：PORT=8001 bash deploy-tumu.sh
#       可选环境变量：APP_VERSION（默认 3.10.1）、HOST_IP（默认自动检测或 127.0.0.1）

set -euo pipefail

APP_NAME="research-assistant"
APP_VERSION="${APP_VERSION:-3.10.1}"
APP_TAG="${APP_TAG:-$APP_VERSION}"
IMAGE_TAR="${IMAGE_TAR:-research-assistant-${APP_VERSION}-image.tar}"
INSTALL_DIR="${INSTALL_DIR:-$HOME/research-assistant}"
# 宿主机映射端口（默认 8000；容器内固定 8000 不变，仅映射侧可换）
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
mkdir -p "$INSTALL_DIR/workspace" "$INSTALL_DIR/config"

if [ ! -f "$INSTALL_DIR/.env" ]; then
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

# ==== 可选：预算硬闸门与功能开关 ====
# RA_MAX_COST_USD=10
# RA_MAX_TOKENS=500000
# RA_MAX_TURNS=50
# RA_ENABLE_DYNAMIC_WORKFLOW=false
# RA_CUSTOM_MODEL_PRICES={"my-model":{"input":1.0,"output":3.0}}
ENVEOF
    echo "  已生成 $INSTALL_DIR/.env 模板 —— 请编辑填入真实 API Key！"
    echo "    nano $INSTALL_DIR/.env"
else
    echo "  已存在 .env，跳过模板生成"
fi

# [user] 3. 停止并移除旧容器（保留数据卷/工作区）
echo ""
echo "[3/5] 清理同名旧容器（工作区数据不受影响）..."
docker rm -f "$APP_NAME" 2>/dev/null && echo "  旧容器已移除" || echo "  无旧容器"

# [user] 4. 启动容器
echo ""
echo "[4/5] 启动容器..."
# RA_EXTRA_ORIGINS=${HOST_IP}：放行从指定/局域网 IP 访问 Web UI（Origin 守卫白名单扩展）
docker run -d \
    --name "$APP_NAME" \
    --restart unless-stopped \
    -p "${PORT}:8000" \
    --env-file "$INSTALL_DIR/.env" \
    -v "$INSTALL_DIR/workspace:/app/workspace" \
    -v "$INSTALL_DIR/config:/home/appuser/.research-assistant" \
    -e RA_EXTRA_ORIGINS="${RA_EXTRA_ORIGINS:-$HOST_IP}" \
    "${APP_NAME}:${APP_TAG}"

# [user] 5. 健康验证
echo ""
echo "[5/5] 等待启动并验证..."
sleep 8
for i in 1 2 3 4 5; do
    if curl -sf -o /dev/null --max-time 5 "http://127.0.0.1:${PORT}/healthz"; then
        echo ""
        echo "=============================================="
        echo " 部署成功！"
        echo "=============================================="
        echo " Web UI:      http://${HOST_IP}:${PORT}"
        echo "              （如走内网/VPN 请确保网络可达，或以 HOST_IP=... 指定）"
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
