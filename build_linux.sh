#!/bin/bash
# XiexieVPN Linux 客户端构建脚本
# 使用 Python 虚拟环境解决 externally-managed-environment 错误
set -euo pipefail

echo "=== 开始构建 Linux 客户端 ==="

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# 固定上游依赖版本与 SHA-256 校验值（严禁使用浮动标签下载）
XRAY_VERSION="25.3.6"
XRAY_URL="https://github.com/XTLS/Xray-core/releases/download/v${XRAY_VERSION}/Xray-linux-64.zip"
XRAY_SHA256="82d4be3a5ed8bd2621df9c9913c3a2761b86a42ae8485da836f7447ff2ec3d4d"

HYSTERIA_TAG="app/v2.14.0"
HYSTERIA_URL="https://github.com/HyNetworks/hysteria/releases/download/${HYSTERIA_TAG}/hysteria-linux-amd64"
HYSTERIA_SHA256="fc25edff9948708cb00a4ff01f3bccde677660aca050133bb1ad46c6860362d2"

verify_sha256() {
    local file_path="$1"
    local expected_sha="$2"
    if [ ! -f "$file_path" ]; then
        return 1
    fi
    local actual_sha
    actual_sha="$(sha256sum "$file_path" | awk '{print tolower($1)}')"
    local want_sha
    want_sha="$(echo "$expected_sha" | tr '[:upper:]' '[:lower:]')"
    [ "$actual_sha" = "$want_sha" ]
}

download_verified() {
    local url="$1"
    local out_path="$2"
    local expected_sha="$3"
    local tmp_path="${out_path}.tmp.$$"

    echo "下载并校验: $url -> $out_path"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL -o "$tmp_path" "$url"
    else
        wget -q -O "$tmp_path" "$url"
    fi

    if ! verify_sha256 "$tmp_path" "$expected_sha"; then
        local actual_sha
        actual_sha="$(sha256sum "$tmp_path" | awk '{print tolower($1)}')"
        rm -f "$tmp_path"
        echo "错误: SHA-256 校验失败 ($out_path)! Expected: $expected_sha, Actual: $actual_sha" >&2
        exit 1
    fi

    mv -f "$tmp_path" "$out_path"
    echo "SHA-256 校验通过 ($out_path): $expected_sha"
}

# 1. 创建并激活虚拟环境（仅在虚拟环境或 pyinstaller 缺失时安装系统与 Python 依赖）
VENV_DIR="$SCRIPT_DIR/.venv"
if [ ! -x "$VENV_DIR/bin/pyinstaller" ]; then
    if python3 -c "import tkinter, venv; from PIL import ImageTk" >/dev/null 2>&1 \
        && command -v unzip >/dev/null 2>&1 \
        && (command -v curl >/dev/null 2>&1 || command -v wget >/dev/null 2>&1); then
        echo "检测到系统依赖已就绪，跳过 apt-get 安装..."
    else
        echo "安装系统依赖..."
        if [ "$(id -u)" -eq 0 ]; then
            DEBIAN_FRONTEND=noninteractive apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv python3-tk python3-pil python3-pil.imagetk unzip curl
        else
            sudo DEBIAN_FRONTEND=noninteractive apt-get update && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv python3-tk python3-pil python3-pil.imagetk unzip curl
        fi
    fi

    if [ ! -d "$VENV_DIR" ]; then
        echo "创建虚拟环境..."
        python3 -m venv "$VENV_DIR" --system-site-packages
    fi
    # shellcheck disable=SC1091
    source "$VENV_DIR/bin/activate"

    echo "安装 Python 依赖..."
    pip install --upgrade pip
    if [ -f "$SCRIPT_DIR/requirements.txt" ]; then
        pip install -r "$SCRIPT_DIR/requirements.txt"
    else
        pip install pyinstaller requests pillow pysocks
    fi
else
    echo "检测到已有虚拟环境与 PyInstaller，直接激活..."
    # shellcheck disable=SC1091
    source "$VENV_DIR/bin/activate"
fi

# 2. 准备目录结构
echo "准备构建目录..."
mkdir -p build_work
cp main_linux.py build_work/
cp languages.json build_work/

# 复制图标文件 (优先 .ico, 其次 .png, 最后从 winclient 复制)
if [ -f "favicon.ico" ]; then
    cp favicon.ico build_work/
elif [ -f "favicon.png" ]; then
    cp favicon.png build_work/favicon.ico
elif [ -f "../winclient/favicon.ico" ]; then
    cp ../winclient/favicon.ico build_work/
else
    echo "警告: 未找到图标文件，创建空占位符"
    touch build_work/favicon.ico
fi

# 3. 下载并 SHA-256 校验固定版本 Linux 版 Xray 核心
if ! verify_sha256 "xray.zip" "$XRAY_SHA256"; then
    download_verified "$XRAY_URL" "xray.zip" "$XRAY_SHA256"
else
    echo "复查本地 xray.zip SHA-256 校验通过: $XRAY_SHA256"
fi
unzip -o xray.zip xray geoip.dat geosite.dat -d build_work/
chmod +x build_work/xray

# 4. 下载并 SHA-256 校验固定版本 Hysteria2 Core
if ! verify_sha256 "build_work/hysteria" "$HYSTERIA_SHA256"; then
    download_verified "$HYSTERIA_URL" "build_work/hysteria" "$HYSTERIA_SHA256"
else
    echo "复查本地 build_work/hysteria SHA-256 校验通过: $HYSTERIA_SHA256"
fi
chmod +x build_work/hysteria

# 5. 执行打包（显式禁用 UPX 避免误报与二进制篡改）
echo "正在打包..."
cd build_work

# 注意:
# --add-data 参数在 Linux 下分隔符是冒号 :
# --hidden-import PIL._tkinter_finder 解决 Pillow+Tkinter 打包问题
pyinstaller --onefile --windowed --clean --noupx \
    --name "xiexievpn_linux" \
    --add-data "languages.json:." \
    --add-data "favicon.ico:." \
    --add-data "xray:." \
    --add-data "hysteria:." \
    --add-data "geoip.dat:." \
    --add-data "geosite.dat:." \
    --hidden-import PIL._tkinter_finder \
    main_linux.py

# 6. 退出虚拟环境
deactivate

echo ""
echo "=== 构建完成 ==="
echo "最终文件: $SCRIPT_DIR/build_work/dist/xiexievpn_linux"
echo ""
echo "测试运行: ./build_work/dist/xiexievpn_linux"
