#!/usr/bin/env bash
# ==========================================
#  防守型量化选股系统 - macOS / Linux 一键安装
# ==========================================
set -euo pipefail

echo "[1/3] 检查 Python..."
PY=python3
command -v "$PY" >/dev/null 2>&1 || PY=python

echo "[2/3] 安装依赖..."
"$PY" -m pip install --upgrade pip >/dev/null
"$PY" -m pip install -r requirements.txt

echo "[3/3] 安装本包..."
"$PY" -m pip install .

if [ ! -f .env ]; then
    cp .env.example .env
    echo "    已生成 .env，请填入 MINIMAX_API_KEY 与 TUSHARE_TOKEN"
fi

echo
echo "安装完成。使用："
echo "  quant-picker llm-check              测试 LLM 连通性"
echo "  quant-picker live-check            实盘数据链路体检"
echo "  quant-picker screen --top 10       跑完整选股流程"
echo "  quant-picker web                   启动本地 Web 看板（127.0.0.1:8848）"
echo "  quant-picker mcp                   启动 MCP 服务器"
