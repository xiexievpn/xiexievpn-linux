try:
    import tkinter as tk
    from tkinter import messagebox, Menu, ttk
except ImportError:
    tk = None
    messagebox = None
    Menu = None
    ttk = None
import subprocess, os, sys
import hashlib
import hmac
import re
import shlex
import requests
from requests.adapters import HTTPAdapter
import json
import urllib.parse
import threading
import time
import fcntl
import stat
import shutil
import glob
import socket
import concurrent.futures
import base64
import random
import tempfile
import atexit
import signal
from pathlib import Path
try:
    import socks                   # pysocks：HY2 测速 SOCKS5 代理依赖
    import urllib3.contrib.socks    # requests SOCKS 代理底层支持
except ImportError:
    socks = None

VALID_LINUX_USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
ALLOWED_UPDATE_HOSTS = frozenset({
    "xiexievpn.com",
    "www.xiexievpn.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
ALLOWED_GITHUB_OWNER = "xiexievpn"
SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")

# ================= 自动降权 (Root Auto-Demotion) =================

def is_valid_linux_username(username):
    """验证目标桌面用户名符合安全 POSIX 用户名规范且非 root。"""
    if not isinstance(username, str) or not username or username == "root":
        return False
    return bool(VALID_LINUX_USERNAME_RE.fullmatch(username))


def build_demotion_command(target_user, display, script_dir, program_argv, home_dir=None):
    """构造参数安全转义的降权启动命令 (argv 形式，所有参数经 shlex.quote 严格转义)。"""
    if not is_valid_linux_username(target_user):
        raise ValueError(f"Unsafe target desktop username: {target_user!r}")
    if not program_argv or not isinstance(program_argv, (list, tuple)):
        raise ValueError("program_argv must be a non-empty list")

    resolved_home = home_dir
    if not resolved_home:
        try:
            import pwd
            resolved_home = pwd.getpwnam(target_user).pw_dir
        except Exception:
            resolved_home = f"/home/{target_user}"

    safe_display = display if isinstance(display, str) and display else ":0"
    quoted_cmd = " ".join(shlex.quote(str(arg)) for arg in program_argv)
    inner_cmd = "\n".join([
        f"export DISPLAY={shlex.quote(safe_display)}",
        "export XDG_CURRENT_DESKTOP='GNOME'",
        "export XDG_SESSION_TYPE='x11'",
        f"export HOME={shlex.quote(str(resolved_home))}",
        f"cd -- {shlex.quote(str(script_dir))}",
        "if command -v dbus-launch >/dev/null 2>&1; then",
        f"    exec dbus-launch --exit-with-session {quoted_cmd}",
        "elif command -v dbus-run-session >/dev/null 2>&1; then",
        f"    exec dbus-run-session -- {quoted_cmd}",
        "else",
        f"    exec {quoted_cmd}",
        "fi",
    ])
    return ["su", "-", target_user, "-s", "/bin/sh", "-c", inner_cmd]


def detect_desktop_user():
    """
    检测控制当前 GNOME 桌面会话的原始用户。
    返回用户名，如果无法检测则返回 None。
    """
    # 方法1: 检查 SUDO_USER (如果是通过 sudo 运行的)
    sudo_user = os.environ.get('SUDO_USER')
    if is_valid_linux_username(sudo_user):
        return sudo_user

    # 方法2: 检查 LOGNAME / USER 环境变量（某些 su 场景）
    for var in ['LOGNAME', 'USER']:
        user = os.environ.get(var)
        if is_valid_linux_username(user):
            return user

    # 方法3: 查找 gnome-session / Xorg 进程的所有者
    try:
        result = subprocess.run(
            ['ps', '-eo', 'user,comm'],
            capture_output=True, text=True, timeout=5
        )
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                user, comm = parts[0], parts[1]
                if is_valid_linux_username(user) and comm in ('gnome-session', 'gnome-shell', 'Xorg', 'Xwayland'):
                    return user
    except Exception:
        pass

    # 方法4: 检查 DISPLAY 对应的 X 服务器
    display = os.environ.get('DISPLAY', ':0')
    display_num = display.replace(':', '').split('.')[0] or '0'
    try:
        # 检查 /tmp/.X11-unix/X{n} 的所有者
        x_socket = f'/tmp/.X11-unix/X{display_num}'
        if os.path.exists(x_socket):
            import pwd
            uid = os.stat(x_socket).st_uid
            user = pwd.getpwuid(uid).pw_name
            if is_valid_linux_username(user):
                return user
    except Exception:
        pass

    # 方法5: 检查 /home 下有 .config 目录的用户
    try:
        for entry in os.listdir('/home'):
            home_path = f'/home/{entry}'
            if is_valid_linux_username(entry) and os.path.isdir(home_path) and os.path.isdir(f'{home_path}/.config'):
                return entry
    except Exception:
        pass

    return None

def auto_demotion():
    """
    如果以 root 身份运行，自动降权到桌面用户。
    这个函数必须在程序最开始调用，在任何 Tkinter 初始化之前。
    """
    if os.geteuid() != 0:
        return  # 非 root，无需降权

    target_user = detect_desktop_user()
    if not target_user or not is_valid_linux_username(target_user):
        # 无法检测到桌面用户，打印错误并退出
        print("错误: 以 root 身份运行，但无法检测到桌面用户。", file=sys.stderr)
        print("Error: Running as root, but cannot detect desktop user.", file=sys.stderr)
        print("请使用普通用户运行此程序。", file=sys.stderr)
        sys.exit(1)

    print(f"检测到桌面用户: {target_user}")
    print(f"正在以 {target_user} 身份重新启动...")

    # 获取当前 DISPLAY
    display = os.environ.get('DISPLAY', ':0')

    # 1. 仅向目标桌面用户授予最小权限 X11 访问（禁止全局放宽权限）
    try:
        subprocess.run(
            ['xhost', f'+SI:localuser:{target_user}'],
            stderr=subprocess.DEVNULL,
            timeout=5
        )
    except Exception:
        pass

    # 2. 确定程序 argv 列表（避免未转义字符串拼接）
    if getattr(sys, 'frozen', False):
        program_argv = [os.path.realpath(sys.executable)] + list(sys.argv[1:])
    else:
        python_exe = sys.executable or 'python3'
        program_argv = [python_exe, os.path.abspath(__file__)] + list(sys.argv[1:])

    # 3. 构造严格转义的 su 命令并以 argv 方式执行
    script_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
    su_argv = build_demotion_command(
        target_user=target_user,
        display=display,
        script_dir=script_dir,
        program_argv=program_argv,
    )
    os.execvp(su_argv[0], su_argv)

# ================= 配置与常量 =================
CURRENT_VERSION = "2.1.7" 
APP_NAME = "xiexievpn"
SUB_DOMAIN = "sub.xiexievpn.com"
API_ENDPOINTS = [
    "https://payapi.xiexievpn.com",
    "https://vvv.xiexievpn.com"
]

# Linux 配置路径遵循 XDG 标准: ~/.config/xiexievpn
CONFIG_DIR = Path.home() / ".config" / APP_NAME
CONFIG_DIR.mkdir(parents=True, exist_ok=True)

CONFIG_FILE = CONFIG_DIR / "config.json"       # Xray (VLESS) 配置
HY2_CONFIG_FILE = CONFIG_DIR / "hy2_config.json" # Hysteria2 配置
UUID_FILE = CONFIG_DIR / "uuid.txt"
AUTOSTART_FILE = CONFIG_DIR / "autostart_state.txt"
AUTO_LOGIN_FILE = CONFIG_DIR / "auto_login.txt"  # 标记是否自动登录
XRAY_BIN = CONFIG_DIR / "xray"
HY2_BIN = CONFIG_DIR / "hysteria"

# 区域代码映射
REGION_TO_FLAG = {
    "us-west-2": "us", "ap-northeast-2": "jp", "ap-northeast-1": "jj",
    "ap-southeast-1": "si", "ap-southeast-2": "au", "ap-south-1": "in",
    "ca-central-1": "ca", "eu-central-1": "ge", "eu-west-1": "ir",
    "eu-west-2": "ki", "eu-west-3": "fr", "eu-north-1": "sw"
}

# 全局状态
proxy_state = 0            
pending_autostart = False
current_region = None
current_uuid = None
current_protocol = None     # 当前使用的协议: "vless" / "hy2"
window = None
config_ready = False
proxy_process = None        # 统一的代理进程引用 (Xray 或 Hysteria)
lock_file_handle = None
region_label = None
protocol_label = None       # UI: 显示当前协议和延迟

# UDP 阻断惩罚降级机制
penalized_protocol = None
penalty_until = 0
current_node_url = None  # 防死循环：记录当前运行的节点 URL
is_updating = False      # 防止重复触发更新弹窗
_cleanup_lock = threading.RLock()
_shutdown_cleanup_done = False

# 尝试引入 Pillow 处理图标
try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# ================= 基础工具 =================

def resource_path(relative_path):
    """资源路径处理 (适配 PyInstaller)"""
    if hasattr(sys, '_MEIPASS'):
        base_path = sys._MEIPASS
    else:
        base_path = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_path, relative_path)

def get_system_language():
    lang_env = os.environ.get('LANG', 'en_US')
    if any(tag in lang_env for tag in ('zh_CN', 'zh_SG', 'zh_TW', 'zh_HK')) or lang_env.startswith('zh'):
        return 'zh'
    return 'en'


# 加载语言包
lang_data = {}
def load_language():
    global lang_data
    try:
        with open(resource_path("languages.json"), "r", encoding="utf-8") as f:
            languages = json.load(f)
        if get_system_language() == 'zh':
            lang_data = languages.get('zh', languages['en'])
        else:
            lang_data = languages.get('en', languages['en'])
    except Exception:
        lang_data = {"app_title": "Xiexie VPN", "messages": {}}

    # 确保协议及安全更新相关文本存在（兼容未更新的 languages.json）
    if "protocol_label" not in lang_data:
        lang_data["protocol_label"] = "Protocol"
    msgs = lang_data.get("messages", {})
    default_msgs = {
        "speed_testing": "Speed testing...",
        "speed_test_failed": "Speed test failed",
        "degrading": "Network blocked, smart fallback...",
        "update_available": "Update Available",
        "update_required": "Update Required",
        "force_update_msg": "You must update to the latest version to continue.\nClick Yes to download now, or No to exit.",
        "optional_update_msg": "A new version is available. Update now?",
        "updating": "Updating...",
        "download_failed": "Download failed",
        "update_blocked_url": "Untrusted update download URL. Please download manually from https://xiexievpn.com.",
        "version_label": "Version",
    }
    for k, v in default_msgs.items():
        if k not in msgs:
            msgs[k] = v
    lang_data["messages"] = msgs

def get_text(key): return lang_data.get(key, key)
def get_message(key): return lang_data.get("messages", {}).get(key, key)

def check_single_instance():
    """防止重复运行"""
    global lock_file_handle
    lock_path = os.path.join(os.path.sep, 'tmp', 'xiexievpn.lock')
    try:
        lock_file_handle = open(lock_path, 'w')
        fcntl.lockf(lock_file_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except IOError:
        print("Already running")
        sys.exit(0)

def check_environment():
    """
    验证运行环境，确保程序能正常工作。
    必须满足：1) 图形会话  2) DBus 会话可用
    注意：root 检查已由 auto_demotion() 在入口点处理
    """
    errors = []
    warnings = []
    
    # 1. 检查 DISPLAY 环境变量（图形会话）
    display = os.environ.get('DISPLAY')
    if not display:
        errors.append(get_message("err_no_display"))
    
    # 2. 检查 DBUS_SESSION_BUS_ADDRESS（gsettings 依赖，改为警告而非致命错误）
    dbus_addr = os.environ.get('DBUS_SESSION_BUS_ADDRESS')
    if not dbus_addr:
        # 尝试从文件恢复（某些桌面环境可能未正确导出）
        dbus_files = glob.glob(str(Path.home() / ".dbus" / "session-bus" / "*"))
        if not dbus_files:
            # 改为警告，程序仍可运行（Xray 代理可用，但系统代理设置可能不生效）
            warnings.append(get_message("warn_no_dbus"))
    
    # 3. 检查桌面环境类型（警告，非致命）
    desktop = os.environ.get('XDG_CURRENT_DESKTOP', '').lower()
    session = os.environ.get('DESKTOP_SESSION', '').lower()
    
    gnome_like = any(x in desktop or x in session for x in ['gnome', 'unity', 'ubuntu', 'budgie', 'cinnamon'])
    
    if not gnome_like:
        desktop_name = desktop or session or 'Unknown'
        warnings.append(get_message("warn_non_gnome").replace("{desktop}", desktop_name))
    
    # 显示错误（致命）
    if errors:
        # 尝试用 Tkinter 显示，如果失败则用 stderr
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(get_message("env_check_title"), "\n\n".join(errors))
            root.destroy()
        except:
            print("=" * 60, file=sys.stderr)
            print(get_message("env_check_title"), file=sys.stderr)
            print("=" * 60, file=sys.stderr)
            for e in errors:
                print(e, file=sys.stderr)
        sys.exit(1)
    
    # 显示警告（非致命，继续运行）
    if warnings:
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            messagebox.showwarning(get_message("env_notice_title"), "\n\n".join(warnings))
            root.destroy()
        except:
            for w in warnings:
                print(f"[Warning] {w}", file=sys.stderr)

# ================= 核心：系统代理设置 (Ubuntu 24.04 优化) =================

def _gsettings_get(schema, key):
    try:
        res = subprocess.run(
            ["gsettings", "get", schema, key],
            capture_output=True,
            text=True,
            timeout=3,
            env=os.environ.copy()
        )
        if res.returncode == 0:
            return res.stdout.strip().strip("'\"")
    except Exception:
        pass
    return ""

def has_linux_proxy_residue(host="127.0.0.1", port="1080", socks_port="10809"):
    """检测 GNOME 系统代理是否停留在指向本客户端端口的 manual 状态"""
    mode = _gsettings_get("org.gnome.system.proxy", "mode")
    if mode != "manual":
        return False
    http_host = _gsettings_get("org.gnome.system.proxy.http", "host")
    http_port = _gsettings_get("org.gnome.system.proxy.http", "port")
    if http_host == host and http_port == str(port):
        return True
    socks_host = _gsettings_get("org.gnome.system.proxy.socks", "host")
    socks_p = _gsettings_get("org.gnome.system.proxy.socks", "port")
    if socks_host == host and socks_p == str(socks_port):
        return True
    return False

def has_linux_core_process():
    """仅检测本客户端目录 (~/.config/xiexievpn/) 下的残留代理核心进程"""
    if proxy_process is not None and proxy_process.poll() is None:
        return True
    for bin_path in (str(XRAY_BIN), str(HY2_BIN)):
        try:
            res = subprocess.run(
                ["pgrep", "-f", bin_path],
                capture_output=True,
                text=True,
                timeout=3
            )
            if res.returncode == 0 and res.stdout.strip():
                return True
        except Exception:
            pass
    return False

def set_linux_proxy(enable, host="127.0.0.1", port="1080", socks_port="10809", only_if_ours=False):
    """
    使用 gsettings 设置 GNOME 代理。
    必须同时设置 HTTP, HTTPS 和 SOCKS 才能保证浏览器正常工作。
    """
    env = os.environ.copy()
    
    try:
        if enable:
            # 1. 设置忽略主机 (非常重要，否则本地服务会挂)
            subprocess.run(["gsettings", "set", "org.gnome.system.proxy", "ignore-hosts", "['localhost', '127.0.0.0/8', '::1']"], env=env)
            
            # 2. 设置 HTTP/HTTPS
            subprocess.run(["gsettings", "set", "org.gnome.system.proxy.http", "host", host], env=env)
            subprocess.run(["gsettings", "set", "org.gnome.system.proxy.http", "port", str(port)], env=env)
            subprocess.run(["gsettings", "set", "org.gnome.system.proxy.https", "host", host], env=env)
            subprocess.run(["gsettings", "set", "org.gnome.system.proxy.https", "port", str(port)], env=env)
            
            # 3. 设置 SOCKS (关键修复：Ubuntu 24.04 很多应用依赖这个)
            subprocess.run(["gsettings", "set", "org.gnome.system.proxy.socks", "host", host], env=env)
            subprocess.run(["gsettings", "set", "org.gnome.system.proxy.socks", "port", str(socks_port)], env=env)
            
            # 4. 最后启用手动模式
            subprocess.run(["gsettings", "set", "org.gnome.system.proxy", "mode", "manual"], env=env)
        else:
            # 关闭代理（按需模式仅清理本客户端代理，不误伤用户自有代理）
            if only_if_ours and not has_linux_proxy_residue(host=host, port=port, socks_port=socks_port):
                return
            subprocess.run(["gsettings", "set", "org.gnome.system.proxy", "mode", "none"], env=env)
            
    except Exception as e:
        print(f"Proxy Error: {e}")

# ================= 代理核心进程管理 (多协议) =================

def ensure_xray_binary():
    """确保 xray 存在并有执行权限"""
    src = resource_path("xray")
    if not XRAY_BIN.exists() or (os.path.exists(src) and os.stat(src).st_size != XRAY_BIN.stat().st_size):
        try: shutil.copy(src, XRAY_BIN)
        except: pass
    
    # 强制赋予 +x 权限 (解决 Permission denied 问题)
    if XRAY_BIN.exists():
        st = os.stat(XRAY_BIN)
        os.chmod(XRAY_BIN, st.st_mode | stat.S_IEXEC)
        
    # 确保 dat 文件存在
    for dat in ["geoip.dat", "geosite.dat"]:
        dat_src = resource_path(dat)
        dat_dst = CONFIG_DIR / dat
        if os.path.exists(dat_src) and not dat_dst.exists():
            try: shutil.copy(dat_src, dat_dst)
            except: pass

def ensure_hy2_binary():
    """确保 hysteria 二进制存在并有执行权限"""
    src = resource_path("hysteria")
    if not HY2_BIN.exists() or (os.path.exists(src) and os.stat(src).st_size != HY2_BIN.stat().st_size):
        try: shutil.copy(src, HY2_BIN)
        except: pass
    
    if HY2_BIN.exists():
        st = os.stat(HY2_BIN)
        os.chmod(HY2_BIN, st.st_mode | stat.S_IEXEC)

def manage_proxy_process(action, ready_port=1080, timeout=8.0):
    """统一的代理进程管理：根据 current_protocol 启动对应核心并探测监听就绪
    (Hysteria2 需先完成 QUIC 握手才开监听，弱网下可能需数秒；早退由 poll() 立即发现)"""
    global proxy_process
    if action == "start":
        manage_proxy_process("stop")
        try:
            if current_protocol == "hy2":
                ensure_hy2_binary()
                if not HY2_BIN.exists():
                    return False
                proxy_process = subprocess.Popen(
                    [str(HY2_BIN), "-c", str(HY2_CONFIG_FILE)],
                    cwd=str(CONFIG_DIR),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                )
            else:
                ensure_xray_binary()
                if not XRAY_BIN.exists():
                    return False
                proxy_process = subprocess.Popen(
                    [str(XRAY_BIN), "run", "-c", str(CONFIG_FILE)],
                    cwd=str(CONFIG_DIR),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                )
            # 循环探测本地监听端口就绪，并确认进程未提前崩溃
            deadline = time.time() + timeout
            ready = False
            while time.time() < deadline:
                if proxy_process.poll() is not None:
                    break
                try:
                    with socket.create_connection(("127.0.0.1", int(ready_port)), timeout=0.2):
                        time.sleep(0.05)
                        if proxy_process.poll() is None:
                            ready = True
                        break
                except Exception:
                    time.sleep(0.1)
            if not ready:
                manage_proxy_process("stop")
                return False
            return True
        except Exception as e:
            print(f"Start proxy failed: {e}")
            manage_proxy_process("stop")
            return False
    elif action == "stop":
        if proxy_process:
            try:
                if proxy_process.poll() is None:
                    proxy_process.terminate()
                    try:
                        proxy_process.wait(timeout=1.5)
                    except Exception:
                        proxy_process.kill()
                        try:
                            proxy_process.wait(timeout=1.0)
                        except Exception:
                            pass
            except Exception:
                pass
            proxy_process = None
        # 严格按本客户端全路径杀掉残留进程，不误伤宿主机其他服务
        subprocess.run(["pkill", "-f", str(XRAY_BIN)], stderr=subprocess.DEVNULL)
        subprocess.run(["pkill", "-f", str(HY2_BIN)], stderr=subprocess.DEVNULL)
        # 关键：给内核时间回收端口，避免 "Address already in use"
        time.sleep(0.2)

def ensure_clean_network_before_login():
    """启动前按需检测并清理本客户端残留的 GNOME 代理和核心进程"""
    if has_linux_proxy_residue():
        set_linux_proxy(False, only_if_ours=True)
    if has_linux_core_process():
        manage_proxy_process("stop")
    return True

def cleanup_proxy_silent(final=False):
    """幂等静默退出清理，供 WM_DELETE_WINDOW / SIGTERM / SIGINT / atexit 共用"""
    global proxy_state, lock_file_handle, _shutdown_cleanup_done
    with _cleanup_lock:
        if final and _shutdown_cleanup_done:
            return
        if final:
            _shutdown_cleanup_done = True
        if proxy_state == 1 or has_linux_proxy_residue():
            set_linux_proxy(False, only_if_ours=True)
        if proxy_state == 1 or has_linux_core_process():
            manage_proxy_process("stop")
        proxy_state = 0
        if final and lock_file_handle:
            try:
                fcntl.lockf(lock_file_handle, fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                lock_file_handle.close()
            except Exception:
                pass
            lock_file_handle = None

def _signal_exit_handler(signum, frame):
    cleanup_proxy_silent(final=True)
    os._exit(0)

def register_exit_handlers():
    atexit.register(cleanup_proxy_silent, True)
    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _signal_exit_handler)
            except Exception:
                pass

# ================= 自动更新逻辑 =================

def compare_versions(v1, v2):
    try:
        p1 = [int(x) for x in v1.split('.')]
        p2 = [int(x) for x in v2.split('.')]
        max_len = max(len(p1), len(p2))
        p1.extend([0] * (max_len - len(p1)))
        p2.extend([0] * (max_len - len(p2)))
        return (p1 > p2) - (p1 < p2)
    except Exception:
        return 0

def is_allowed_update_url(url):
    """Strictly validate update URLs against the trusted HTTPS domain/prefix allowlist."""
    if not isinstance(url, str) or not url:
        return False
    if url != url.strip():
        return False
    if "\\" in url or any(ord(ch) <= 32 or ord(ch) == 127 for ch in url):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
    except Exception:
        return False

    if parsed.scheme.lower() != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port not in (None, 443):
        return False

    host = (parsed.hostname or "").lower()
    if not host or host.endswith("."):
        return False

    raw_path = parsed.path or ""
    if not raw_path.startswith("/") or len(raw_path) <= 1:
        return False
    unquoted_path = urllib.parse.unquote(raw_path)
    if "\\" in unquoted_path or any(ord(ch) <= 31 or ord(ch) == 127 for ch in unquoted_path):
        return False

    raw_segments = [seg for seg in raw_path.split("/") if seg]
    decoded_segments = [seg for seg in unquoted_path.split("/") if seg]
    if any(seg in (".", "..") for seg in raw_segments) or any(seg in (".", "..") for seg in decoded_segments):
        return False

    if host in ALLOWED_UPDATE_HOSTS:
        return True
    if host == "github.com":
        return (
            len(raw_segments) >= 2
            and len(decoded_segments) >= 2
            and raw_segments[0].lower() == ALLOWED_GITHUB_OWNER
            and decoded_segments[0].lower() == ALLOWED_GITHUB_OWNER
        )
    return False


def resolve_allowed_redirect(current_url, location):
    """Resolve an HTTP redirect Location header and verify it stays within the allowlist."""
    if not isinstance(location, str) or not location.strip():
        return None
    next_url = urllib.parse.urljoin(current_url, location.strip())
    if not is_allowed_update_url(next_url):
        return None
    return next_url


def is_valid_sha256_hex(value):
    return isinstance(value, str) and bool(SHA256_HEX_RE.fullmatch(value.strip()))


def compute_file_sha256(local_path):
    digest = hashlib.sha256()
    with open(local_path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


def verify_file_sha256(local_path, expected_sha256):
    """Verify SHA-256 digest of a downloaded file; fails closed on missing/malformed/mismatched hash."""
    if not is_valid_sha256_hex(expected_sha256):
        return False, "missing_or_invalid_sha256", ""
    if not local_path or not os.path.isfile(local_path):
        return False, "file_missing", ""
    try:
        actual = compute_file_sha256(local_path)
    except Exception:
        return False, "read_error", ""
    expected = expected_sha256.strip().lower()
    if hmac.compare_digest(actual, expected):
        return True, "ok", actual
    return False, "sha256_mismatch", actual


def _validate_elf_file(local_path, expected_size=None):
    try:
        if not os.path.exists(local_path):
            return False
        actual_size = os.path.getsize(local_path)
        if expected_size and actual_size != expected_size:
            return False
        if actual_size < 64 * 1024:
            return False
        with open(local_path, 'rb') as f:
            return f.read(4) == b'\x7fELF'
    except Exception:
        return False


def _resolve_download_url(session, start_url, no_proxy, max_redirects=5):
    """Follow HTTP redirects manually, enforcing the HTTPS allowlist at every hop."""
    if not is_allowed_update_url(start_url):
        return None
    current_url = start_url
    for _ in range(max_redirects):
        with session.get(
            current_url,
            headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"},
            stream=True,
            timeout=(8, 15),
            proxies=no_proxy,
            allow_redirects=False
        ) as resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                next_url = resolve_allowed_redirect(current_url, resp.headers.get("Location"))
                if not next_url:
                    return None
                current_url = next_url
                continue
            return current_url
    return None


def download_file(url, local_path, progress_callback=None, expected_sha256=None):
    if not is_allowed_update_url(url):
        return False
    if expected_sha256 is not None and not is_valid_sha256_hex(expected_sha256):
        return False

    no_proxy = {"http": None, "https": None}
    chunk_span = 2 * 1024 * 1024
    read_block = 65536
    max_workers = 6

    session = requests.Session()
    session.trust_env = False
    adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
    session.mount("https://", adapter)

    def _cleanup_partial():
        try:
            if os.path.exists(local_path):
                os.remove(local_path)
        except Exception:
            pass

    def _post_verify(expected_size=None):
        if not _validate_elf_file(local_path, expected_size=expected_size):
            _cleanup_partial()
            return False
        if expected_sha256 is not None:
            ok_hash, _, _ = verify_file_sha256(local_path, expected_sha256)
            if not ok_hash:
                _cleanup_partial()
                return False
        return True

    try:
        resolved_url = _resolve_download_url(session, url, no_proxy)
        if not resolved_url or not is_allowed_update_url(resolved_url):
            return False

        total_size = 0
        supports_range = False
        try:
            with session.get(
                resolved_url,
                headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"},
                stream=True,
                timeout=(8, 15),
                proxies=no_proxy,
                allow_redirects=False
            ) as probe:
                if probe.status_code == 206:
                    cr = probe.headers.get("Content-Range", "")
                    if "/" in cr:
                        total_part = cr.split("/")[-1].strip()
                        if total_part.isdigit():
                            total_size = int(total_part)
                            supports_range = total_size > chunk_span
        except Exception:
            pass

        if supports_range and total_size > 0:
            try:
                if progress_callback:
                    progress_callback(0, total_size)
                ranges = [
                    (start, min(start + chunk_span - 1, total_size - 1))
                    for start in range(0, total_size, chunk_span)
                ]
                lock = threading.Lock()
                cancel_event = threading.Event()
                downloaded = [0]

                with open(local_path, 'wb') as out_f:
                    out_f.truncate(total_size)

                    def fetch_slice(byte_range):
                        start, end = byte_range
                        expected_len = end - start + 1
                        for attempt in range(3):
                            if cancel_event.is_set():
                                raise RuntimeError("Download cancelled")
                            attempt_bytes = 0
                            buf = bytearray()
                            try:
                                with session.get(
                                    resolved_url,
                                    headers={
                                        "Range": f"bytes={start}-{end}",
                                        "Accept-Encoding": "identity"
                                    },
                                    stream=True,
                                    timeout=(8, 25),
                                    proxies=no_proxy,
                                    allow_redirects=False
                                ) as resp:
                                    if resp.status_code != 206:
                                        raise RuntimeError(f"HTTP {resp.status_code}")
                                    for piece in resp.iter_content(chunk_size=read_block):
                                        if cancel_event.is_set():
                                            raise RuntimeError("Download cancelled")
                                        if not piece:
                                            continue
                                        buf.extend(piece)
                                        n = len(piece)
                                        attempt_bytes += n
                                        with lock:
                                            downloaded[0] += n
                                            cur_dl = downloaded[0]
                                        if progress_callback:
                                            progress_callback(cur_dl, total_size)
                                if len(buf) != expected_len:
                                    raise RuntimeError("Incomplete slice")
                                with lock:
                                    out_f.seek(start)
                                    out_f.write(buf)
                                return True
                            except Exception:
                                if attempt_bytes:
                                    with lock:
                                        downloaded[0] = max(0, downloaded[0] - attempt_bytes)
                                        cur_dl = downloaded[0]
                                    if progress_callback:
                                        progress_callback(cur_dl, total_size)
                                if attempt == 2:
                                    cancel_event.set()
                                    raise
                                time.sleep(0.8 * (attempt + 1))

                    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                        futures = [executor.submit(fetch_slice, r) for r in ranges]
                        for fut in futures:
                            fut.result()

                if _post_verify(expected_size=total_size):
                    return True
            except Exception:
                _cleanup_partial()

        for attempt in range(2):
            try:
                if progress_callback:
                    progress_callback(0, 0)
                with session.get(
                    resolved_url,
                    headers={"Accept-Encoding": "identity"},
                    stream=True,
                    timeout=(10, 30),
                    proxies=no_proxy,
                    allow_redirects=False
                ) as response:
                    response.raise_for_status()
                    expected_len = int(response.headers.get("Content-Length") or 0)
                    cur_dl = 0
                    with open(local_path, 'wb') as f:
                        for chunk in response.iter_content(chunk_size=read_block):
                            if not chunk:
                                continue
                            f.write(chunk)
                            cur_dl += len(chunk)
                            if progress_callback:
                                progress_callback(cur_dl, expected_len)
                if _post_verify(expected_size=expected_len if expected_len > 0 else None):
                    return True
            except Exception:
                _cleanup_partial()
                if attempt == 0:
                    time.sleep(1)
        return False
    finally:
        session.close()


def _exit_for_mandatory_update():
    try:
        cleanup_proxy_silent(final=True)
    except Exception:
        pass
    try:
        if window is not None:
            window.destroy()
    except Exception:
        pass
    sys.exit(0)


def check_for_updates():
    session = requests.Session()
    session.trust_env = False
    try:
        no_proxy = {"http": None, "https": None}
        lang_dir = "cn" if get_system_language() == "zh" else "en"
        for check_url in (
            f"https://xiexievpn.com/{lang_dir}/linux/version.json",
            "https://xiexievpn.com/cn/linux/version.json",
        ):
            if not is_allowed_update_url(check_url):
                continue
            try:
                response = session.get(check_url, proxies=no_proxy, timeout=5, allow_redirects=False)
                if response.status_code == 200:
                    update_info = response.json()
                    latest_version = update_info.get("version", "0.0.0")
                    min_version = update_info.get("minVersion", "0.0.0")
                    if compare_versions(CURRENT_VERSION, latest_version) < 0:
                        if compare_versions(CURRENT_VERSION, min_version) < 0:
                            update_info["updateType"] = "force"
                        return update_info
                    return None
            except Exception:
                continue
    except Exception:
        pass
    finally:
        session.close()
    return None


def show_update_dialog(update_info):
    global is_updating
    if is_updating or not isinstance(update_info, dict):
        return
    update_type = update_info.get("updateType", "optional")
    is_force = (update_type == "force")
    version = update_info.get("version", "")
    notes = update_info.get("releaseNotes", "")
    download_url = (update_info.get("downloadUrl") or "").strip()
    # Silently verify SHA-256 when provided in version.json, without failing if absent.
    expected_sha256 = (update_info.get("sha256") or "").strip() or None

    if not is_allowed_update_url(download_url):
        messagebox.showerror(get_text("app_title"), get_message("update_blocked_url"))
        if is_force:
            _exit_for_mandatory_update()
        return

    title = get_message("update_required") if is_force else get_message("update_available")
    prompt_header = get_message("force_update_msg") if is_force else get_message("optional_update_msg")
    body = f"{prompt_header}\n\n{version}\n\n{notes}" if notes else f"{prompt_header}\n\n{version}"
    if messagebox.askyesno(title, body):
        perform_update(download_url, expected_sha256=expected_sha256, is_force=is_force)
    elif is_force:
        _exit_for_mandatory_update()


def update_checker():
    """后台检查更新并调度主线程展示更新弹窗"""
    update_info = check_for_updates()
    if update_info:
        if window:
            window.after(0, lambda info=update_info: show_update_dialog(info))
        else:
            show_update_dialog(update_info)


def perform_update(download_url, expected_sha256=None, is_force=False):
    global is_updating, lock_file_handle
    if is_updating:
        return
    if not is_allowed_update_url(download_url):
        if messagebox is not None:
            messagebox.showerror(get_text("app_title"), get_message("update_blocked_url"))
        if is_force:
            _exit_for_mandatory_update()
        return

    raw_hash = expected_sha256.strip().lower() if isinstance(expected_sha256, str) and expected_sha256.strip() else None
    if raw_hash is not None and not is_valid_sha256_hex(raw_hash):
        if messagebox is not None:
            messagebox.showerror(get_text("app_title"), get_message("download_failed"))
        if is_force:
            _exit_for_mandatory_update()
        return
    if not getattr(sys, 'frozen', False):
        if messagebox is not None:
            messagebox.showinfo("Update", "Development mode: skipping binary self-overwrite.")
        return

    is_updating = True
    target_url = download_url.strip()
    expected_hash = raw_hash
    current_exe = os.path.realpath(sys.executable)
    exe_dir = os.path.dirname(current_exe)
    same_dir_writable = os.access(exe_dir, os.W_OK)

    if same_dir_writable:
        stage_path = os.path.join(exe_dir, f".xiexievpn_linux.new.{os.getpid()}")
    else:
        stage_path = os.path.join(tempfile.gettempdir(), f"xiexievpn_linux_new_{os.getpid()}")

    try:
        download_window = tk.Toplevel(window) if window else tk.Toplevel()
        download_window.title(get_text("app_title"))
        download_window.geometry("360x125")
        try:
            if PIL_AVAILABLE:
                ico_path = resource_path("favicon.ico")
                if os.path.exists(ico_path):
                    img = ImageTk.PhotoImage(Image.open(ico_path))
                    download_window.iconphoto(True, img)
                    download_window.image = img
        except Exception:
            pass
        download_window.resizable(False, False)
        download_window.protocol("WM_DELETE_WINDOW", lambda: None)
        if window:
            download_window.transient(window)
            download_window.grab_set()

        tk.Label(download_window, text=get_message("updating"), font=("Sans", 10, "bold")).pack(pady=(15, 5))
        progress = ttk.Progressbar(download_window, mode='determinate', maximum=100)
        progress.pack(pady=5, padx=20, fill='x')
        detail_label = tk.Label(download_window, text="0%", font=("Sans", 9), fg="gray")
        detail_label.pack(pady=(2, 10))

        state = {
            "downloaded": 0,
            "total": 0,
            "done": False,
            "ok": False,
            "start_time": time.time()
        }

        def on_progress(dl_bytes, total_bytes):
            state["downloaded"] = dl_bytes
            state["total"] = total_bytes

        def worker():
            try:
                state["ok"] = download_file(
                    target_url,
                    stage_path,
                    progress_callback=on_progress,
                    expected_sha256=expected_hash
                )
            except Exception:
                state["ok"] = False
            finally:
                state["done"] = True

        def finish_update():
            global is_updating, lock_file_handle
            try:
                if window:
                    download_window.grab_release()
                download_window.destroy()
            except Exception:
                pass

            if not state["ok"]:
                is_updating = False
                try:
                    if os.path.exists(stage_path):
                        os.remove(stage_path)
                except Exception:
                    pass
                messagebox.showerror(get_text("app_title"), get_message("download_failed"))
                if is_force:
                    _exit_for_mandatory_update()
                return

            # Silently verify SHA-256 right before binary replacement when provided by version.json.
            if expected_hash is not None:
                verified_ok, _, _ = verify_file_sha256(stage_path, expected_hash)
                if not verified_ok:
                    is_updating = False
                    try:
                        if os.path.exists(stage_path):
                            os.remove(stage_path)
                    except Exception:
                        pass
                    messagebox.showerror(get_text("app_title"), get_message("download_failed"))
                    if is_force:
                        _exit_for_mandatory_update()
                    return

            try:
                os.chmod(stage_path, 0o755)
                if same_dir_writable:
                    os.replace(stage_path, current_exe)
                else:
                    res = subprocess.run(["pkexec", "mv", "-f", stage_path, current_exe])
                    if res.returncode != 0:
                        raise PermissionError(f"Cannot write to {current_exe}")

                cleanup_proxy_silent(final=False)

                if lock_file_handle:
                    try:
                        fcntl.lockf(lock_file_handle, fcntl.LOCK_UN)
                    except Exception:
                        pass
                    try:
                        lock_file_handle.close()
                    except Exception:
                        pass
                    lock_file_handle = None

                os.environ.pop("_MEIPASS2", None)
                orig_ld = os.environ.get("LD_LIBRARY_PATH_ORIG")
                if orig_ld is not None:
                    os.environ["LD_LIBRARY_PATH"] = orig_ld
                else:
                    os.environ.pop("LD_LIBRARY_PATH", None)

                done_msg = "更新已完成，点击确定后自动重启为最新版本。" if get_system_language() == 'zh' else "Update complete! Restarting..."
                messagebox.showinfo(get_text("app_title"), done_msg)
                os.execv(current_exe, [current_exe] + sys.argv[1:])
            except Exception as ex:
                is_updating = False
                try:
                    if os.path.exists(stage_path):
                        os.remove(stage_path)
                except Exception:
                    pass
                messagebox.showerror("Update Error", str(ex))
                if is_force:
                    _exit_for_mandatory_update()

        def poll_progress():
            dl = state["downloaded"]
            total = state["total"]
            elapsed = max(0.1, time.time() - state["start_time"])
            speed = dl / elapsed
            speed_str = f"{speed / 1048576:.2f} MB/s" if speed >= 1048576 else f"{speed / 1024:.0f} KB/s"

            if total > 0:
                pct = min(100.0, dl * 100.0 / total)
                progress["value"] = pct
                detail_label.config(
                    text=f"{pct:.0f}%  ({dl / 1048576:.1f} / {total / 1048576:.1f} MB · {speed_str})"
                )
            elif dl > 0:
                detail_label.config(text=f"{dl / 1048576:.1f} MB · {speed_str}")

            if state["done"]:
                finish_update()
            else:
                download_window.after(150, poll_progress)

        threading.Thread(target=worker, daemon=True).start()
        download_window.after(150, poll_progress)
    except Exception as e:
        is_updating = False
        try:
            if os.path.exists(stage_path):
                os.remove(stage_path)
        except Exception:
            pass
        messagebox.showerror("Update Error", str(e))
        if is_force:
            _exit_for_mandatory_update()

# ================= 核心：多协议测速与配置生成引擎 =================

def test_tcp_ping(host, port=443):
    """对目标 host:443 发起 TCP 握手测延迟（ms）。
    统一测 443 端口评估物理链路，因为 HY2 是纯 UDP 协议，直接 TCP 测其端口会 Connection Refused。
    """
    try:
        st = time.time()
        with socket.create_connection((host, int(port)), timeout=1.5):
            return (time.time() - st) * 1000
    except Exception:
        return float('inf')

def test_hy2_url_test(node):
    """启动临时 Hysteria 进程，通过 SOCKS5 代理做 URL Test 测真实延迟"""
    temp_port = random.randint(30000, 39999)
    config = {
        "server": f"{node['host']}:{node['port']}",
        "auth": node.get('uuid', ''),
        "tls": {"sni": node.get('sni', node['host']), "insecure": False},
        "socks5": {"listen": f"127.0.0.1:{temp_port}"}
    }
    config_path = os.path.join(tempfile.gettempdir(), f"hy2_test_{temp_port}.json")
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f)

    proc = None
    try:
        ensure_hy2_binary()
        if not HY2_BIN.exists():
            return float('inf')
        proc = subprocess.Popen(
            [str(HY2_BIN), "client", "-c", config_path],
            cwd=str(CONFIG_DIR),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        time.sleep(2)
        if proc.poll() is not None:
            return float('inf')

        proxies = {'http': f'socks5h://127.0.0.1:{temp_port}',
                   'https': f'socks5h://127.0.0.1:{temp_port}'}
        st = time.time()
        with create_direct_session() as session:
            resp = session.get("http://cp.cloudflare.com/generate_204",
                               proxies=proxies, timeout=5)
        if resp.status_code == 204:
            return (time.time() - st) * 1000
        return float('inf')
    except Exception:
        return float('inf')
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
        try:
            os.remove(config_path)
        except Exception:
            pass

def safe_b64decode(data):
    """安全的 Base64 解码，自动补齐 padding"""
    data = data.strip()
    data += "=" * ((4 - len(data) % 4) % 4)
    return base64.b64decode(data).decode('utf-8', errors='ignore')

def extract_region_from_link(link):
    """从节点 URL 的 #fragment 中提取区域标记（如 us/si 或 aws region）。"""
    try:
        if "#" not in link:
            return None

        frag = urllib.parse.unquote(link.split("#", 1)[1]).strip().lower()
        if not frag:
            return None

        if frag.endswith("-hy2"):
            frag = frag[:-4]

        if frag in REGION_TO_FLAG.values():
            return frag

        if frag in REGION_TO_FLAG:
            return REGION_TO_FLAG[frag]

        for aws_region, flag_code in REGION_TO_FLAG.items():
            if frag.startswith(aws_region):
                return flag_code

        return None
    except Exception:
        return None

def speed_test_nodes(links_text):
    """解析链接文本，并行 TCP Ping 测速，返回最优节点"""
    nodes = []
    
    # 兼容 Base64 编码的订阅内容
    if "://" not in links_text:
        try:
            links_text = safe_b64decode(links_text)
        except:
            pass

    for line in links_text.strip().split('\n'):
        line = line.strip()
        if line.startswith("vless://") or line.startswith("hysteria2://") or line.startswith("hy2://"):
            try:
                protocol = "vless" if line.startswith("vless") else "hy2"
                main_part = line.split("://")[1]
                host_port = main_part.split("@")[1].split("?")[0].split("/")[0]
                host_parts = host_port.split(":")
                host = host_parts[0]
                port = int(host_parts[1]) if len(host_parts) > 1 else 443
                node_info = {"protocol": protocol, "url": line, "host": host, "port": port}
                # HY2 节点：额外解析 uuid 和 sni 供 URL Test 临时配置使用
                if protocol == "hy2":
                    node_info["uuid"] = main_part.split("@")[0]
                    query_part = main_part.split("?")[1].split("#")[0] if "?" in main_part else ""
                    node_info["sni"] = urllib.parse.parse_qs(query_part).get('sni', [host])[0]
                nodes.append(node_info)
            except:
                pass
            
    if not nodes:
        return None

    def test_node(node):
        if node["protocol"] == "hy2":
            node["ping"] = test_hy2_url_test(node)  # HY2 用真代理 URL Test
        else:
            tcp_ping = test_tcp_ping(node["host"], 443)
            # 补偿：TCP 是 1 个 RTT，完整 HTTPS 代理请求约需 3 个 RTT + 100ms 处理损耗
            node["ping"] = tcp_ping * 3 + 100 if tcp_ping != float('inf') else float('inf')
        # UDP 阻断惩罚：如果协议被 Watchdog 判定过阻断，人为增加 5000ms 延迟迫使其降级
        if penalized_protocol == node["protocol"] and time.time() < penalty_until:
            if node["ping"] != float('inf'):
                node["ping"] += 5000
        return node
        
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(10, max(1, len(nodes)))) as executor:
        results = list(executor.map(test_node, nodes))
        
    valid = [r for r in results if r["ping"] != float('inf')]
    if not valid:
        # 兜底：如果 TCP 全面阻断，盲选第一个节点
        nodes[0]["ping"] = float('inf')
        return nodes[0]
        
    valid.sort(key=lambda x: x["ping"])
    return valid[0]

def write_vless_config(url_string):
    """解析 vless:// URL 并生成 xray config.json"""
    try:
        if not url_string.startswith("vless://"):
            return False
        uuid = url_string.split("@")[0].split("://")[1]
        main_part = url_string.split("@")[1]
        domain_port_part = main_part.split("?")[0]
        domain = domain_port_part.split(":")[0].split(".")[0]
        query_part = url_string.split("?")[1].split("#")[0]
        params = urllib.parse.parse_qs(query_part)
        public_key = params.get('pbk', [''])[0] or "mUzqKeHBc-s1m03iD8Dh1JoL2B9JwG5mMbimEoJ523o"
        short_id = params.get('sid', [''])[0]
        sni = params.get('sni', [f"{domain}.rocketchats.xyz"])[0].replace("www.", "")

        outbounds = [
            {"protocol": "vless", "settings": {"vnext": [{"address": sni, "port": 443, "users": [{"id": uuid, "encryption": "none", "flow": "xtls-rprx-vision"}]}]}, "streamSettings": {"network": "tcp", "security": "reality", "realitySettings": {"show": False, "fingerprint": "chrome", "serverName": sni, "publicKey": public_key, "shortId": short_id, "spiderX": ""}}, "tag": "proxy"},
            {"protocol": "freedom", "tag": "direct"},
            {"protocol": "blackhole", "tag": "block"}
        ]
        rules = [
            {"type": "field", "domain": ["geosite:category-ads-all"], "outboundTag": "block"},
            {"type": "field", "protocol": ["bittorrent"], "outboundTag": "direct"},
            {"type": "field", "domain": ["geosite:geolocation-!cn"], "outboundTag": "proxy"},
            {"type": "field", "ip": ["geoip:cn", "geoip:private"], "outboundTag": "direct"}
        ]
        config_data = {
            "log": {"loglevel": "none"},
            "routing": {"domainStrategy": "IPIfNonMatch", "rules": rules},
            "inbounds": [
                {"listen": "127.0.0.1", "port": 10809, "protocol": "socks"},
                {"listen": "127.0.0.1", "port": 1080, "protocol": "http"}
            ],
            "outbounds": outbounds
        }
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config_data, f, indent=4)
        return True
    except Exception as e:
        print(f"VLESS Config Error: {e}")
        return False

def write_hy2_config(url_string):
    """解析 hysteria2:// URL 并生成 hy2_config.json（纯 JSON，0 额外依赖）。
    端口严格对齐 SOCKS5=10809, HTTP=1080，与系统代理设置一致。
    """
    try:
        main_part = url_string.split("://")[1]
        uuid = main_part.split("@")[0]
        host_port = main_part.split("@")[1].split("?")[0].split("/")[0]
        query_part = main_part.split("?")[1].split("#")[0] if "?" in main_part else ""
        sni = urllib.parse.parse_qs(query_part).get('sni', [host_port.split(':')[0]])[0]

        config_data = {
            "server": host_port,
            "auth": uuid,
            "tls": {
                "sni": sni,
                "insecure": False
            },
            "socks5": {
                "listen": "127.0.0.1:10809"
            },
            "http": {
                "listen": "127.0.0.1:1080"
            }
        }
        with open(HY2_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config_data, f, indent=4)
        return True
    except Exception as e:
        print(f"HY2 Config Error: {e}")
        return False

def get_single_vless_link(links_text):
    normalized = links_text or ""
    if "://" not in normalized:
        try:
            normalized = safe_b64decode(normalized)
        except Exception:
            pass
    links = [
        line.strip()
        for line in normalized.strip().splitlines()
        if line.strip().startswith(("vless://", "hysteria2://", "hy2://"))
    ]
    if len(links) == 1 and links[0].startswith("vless://"):
        return links[0]
    return None

def is_linux_proxy_core_healthy():
    if proxy_process is None or proxy_process.poll() is not None:
        return False
    try:
        with socket.create_connection(("127.0.0.1", 1080), timeout=0.5):
            return True
    except Exception:
        return False

def parse_and_write_config_async(links_text, callback=None, skip_speed_test=False, force_restart=False):
    """异步测速 + 写入最优节点配置（线程安全，所有 UI 操作通过 window.after）"""
    global current_protocol, config_ready, pending_autostart
    
    if not skip_speed_test and protocol_label and window:
        window.after(0, lambda: protocol_label.config(text=get_message("speed_testing"), fg="orange"))
        
    def task():
        global current_protocol, config_ready, pending_autostart, current_node_url, current_region
        if skip_speed_test:
            single_vless = get_single_vless_link(links_text)
            best_node = {"protocol": "vless", "url": single_vless, "ping": float('inf')} if single_vless else None
        else:
            best_node = speed_test_nodes(links_text)
        if not best_node:
            if protocol_label and window:
                window.after(0, lambda: protocol_label.config(text=get_message("speed_test_failed"), fg="red"))
            if callback and window:
                window.after(0, lambda: callback(False))
            return

        # 防死循环：如果最优节点和当前运行的一模一样且非强制重启，不重复暴力重启内核
        if not force_restart and best_node["url"] == current_node_url and config_ready:
            selected_region = extract_region_from_link(best_node["url"])
            if selected_region:
                current_region = selected_region
                if window:
                    window.after(0, lambda r=selected_region: update_region_display(r))
            if callback and window:
                window.after(0, lambda: callback(True))
            return

        if force_restart and best_node["url"] == current_node_url and config_ready and proxy_state == 1 and is_linux_proxy_core_healthy():
            if protocol_label and window:
                def _restore_label():
                    p_text = "VLESS ⚡" if current_protocol == "vless" else "HY2 🚀"
                    protocol_label.config(text=f"{get_text('protocol_label')}: {p_text}", fg="green")
                window.after(0, _restore_label)
            if callback and window:
                window.after(0, lambda: callback(True))
            return
            
        if best_node["protocol"] == "vless":
            success = write_vless_config(best_node["url"])
        else:
            success = write_hy2_config(best_node["url"])
            
        if success:
            current_protocol = best_node["protocol"]
            config_ready = True
            current_node_url = best_node["url"]  # 记录当前节点
            selected_region = extract_region_from_link(best_node["url"])
            if selected_region:
                current_region = selected_region
            
            def update_ui():
                global pending_autostart, proxy_state
                if protocol_label:
                    p_text = "VLESS ⚡" if current_protocol == "vless" else "HY2 🚀"
                    ping_text = f"{int(best_node['ping'])}ms" if best_node['ping'] != float('inf') else "Blind"
                    # 显示降级状态
                    if penalized_protocol and time.time() < penalty_until and current_protocol != penalized_protocol:
                        p_text += " (↓ fallback)"
                    protocol_label.config(text=f"{get_text('protocol_label')}: {p_text} ({ping_text})", fg="green")

                if current_region:
                    update_region_display(current_region)
                
                if pending_autostart:
                    pending_autostart = False
                    set_general_proxy()
                elif proxy_state == 1:
                    # 代理开启状态下静默重载进程，启动失败则回滚系统代理防止断网
                    manage_proxy_process("stop")
                    if not manage_proxy_process("start"):
                        set_linux_proxy(False, only_if_ours=True)
                        proxy_state = 0
                        if 'btn_close_proxy' in globals() and btn_close_proxy:
                            btn_close_proxy.config(state="disabled")
                        if 'btn_general_proxy' in globals() and btn_general_proxy:
                            btn_general_proxy.config(state="normal")
                elif 'btn_general_proxy' in globals() and btn_general_proxy and proxy_state == 0:
                    btn_general_proxy.config(state="normal")
                
                if callback:
                    callback(True)
                    
            if window:
                window.after(0, update_ui)
        else:
            if callback and window:
                window.after(0, lambda: callback(False))
                
    threading.Thread(target=task, daemon=True).start()

# ================= 业务逻辑 =================

def update_region_display(zone):
    if window and region_label:
        flag = REGION_TO_FLAG.get(zone, zone)
        # 获取语言包中的地区名
        reg_name = get_message(f"region_{flag}")
        if not reg_name or reg_name == f"region_{flag}":
             reg_name = zone
        
        txt = f"{get_message('current_region')}: {reg_name}"
        region_label.config(text=txt)

def create_direct_session():
    session = requests.Session()
    session.trust_env = False
    return session

def post_api_with_failover(path, payload, timeouts=(7, 10), stop_statuses=(), treat_read_timeout_as_sent=False):
    last_err = None
    last_resp = None
    with create_direct_session() as session:
        for idx, base_url in enumerate(API_ENDPOINTS):
            timeout_val = timeouts[idx] if idx < len(timeouts) else timeouts[-1]
            try:
                resp = session.post(
                    f"{base_url}{path}",
                    json=payload,
                    headers={"Content-Type": "application/json"},
                    proxies={"http": None, "https": None},
                    timeout=timeout_val
                )
                if (200 <= resp.status_code < 300) or (400 <= resp.status_code < 500) or (resp.status_code in stop_statuses):
                    return resp
                last_resp = resp
            except requests.exceptions.ReadTimeout as e:
                if treat_read_timeout_as_sent:
                    return None
                last_err = e
            except Exception as e:
                last_err = e
    if last_resp is not None:
        return last_resp
    raise last_err if last_err else RuntimeError("Network error")

def do_adduser(uuid):
    """触发服务端为新用户创建节点"""
    try:
        post_api_with_failover(
            "/adduser",
            {"code": uuid},
            timeouts=((3, 5), (3, 5)),
            treat_read_timeout_as_sent=True
        )
    except:
        pass

def fetch_subscription(uuid, from_watchdog=False):
    """双通道配置拉取：优先 Worker 订阅，回退 /getuserinfo"""
    global current_region
    
    def task():
        global current_region, current_protocol, penalized_protocol, penalty_until
        links_text = ""
        prev_region = current_region
        region_changed = False
        
        # 通道 1：Cloudflare Worker 订阅
        try:
            with create_direct_session() as session:
                resp = session.get(
                    f"https://{SUB_DOMAIN}/sub/{uuid}?t={int(time.time())}",
                    timeout=5,
                    proxies={"http": None, "https": None}
                )
            if resp.status_code == 200:
                links_text = resp.text.strip()
        except Exception:
            pass
        
        # 通道 2：原生 /getuserinfo 兜底（双域名容灾）
        try:
            response = post_api_with_failover("/getuserinfo", {"code": uuid}, timeouts=(7, 10))
            if response.status_code == 200:
                data = response.json()
                zone = data.get("zone", "")
                v2rayurl = data.get("v2rayurl", "")
                
                if zone:
                    mapped_region = REGION_TO_FLAG.get(zone, zone)
                    if prev_region and prev_region != mapped_region:
                        region_changed = True
                    current_region = mapped_region
                    if window:
                        window.after(0, lambda r=mapped_region: update_region_display(r))
                
                if not links_text and v2rayurl:
                    links_text = v2rayurl
                
                # 新用户：无配置也无区域，需先 adduser
                if not v2rayurl and not zone:
                    try:
                        post_api_with_failover(
                            "/adduser",
                            {"code": uuid},
                            timeouts=((2, 2), (2, 2)),
                            treat_read_timeout_as_sent=True
                        )
                    except:
                        pass
                    if window:
                        window.after(3000, lambda: fetch_subscription(uuid, from_watchdog=from_watchdog))
                    return
                
                # 有区域但无链接：等待 VM 创建完成
                if not v2rayurl and zone:
                    if window:
                        window.after(3000, lambda: fetch_subscription(uuid, from_watchdog=from_watchdog))
                    return
        except:
            pass
            
        if links_text:
            if from_watchdog and get_single_vless_link(links_text):
                penalized_protocol = None
                penalty_until = 0
                parse_and_write_config_async(links_text, skip_speed_test=True, force_restart=True)
            else:
                if from_watchdog:
                    if region_changed:
                        penalized_protocol = None
                        penalty_until = 0
                    else:
                        penalized_protocol = current_protocol
                        penalty_until = time.time() + 300  # 惩罚 5 分钟
                        if protocol_label and window:
                            window.after(0, lambda: protocol_label.config(text=get_message("degrading"), fg="red"))
                parse_and_write_config_async(links_text, force_restart=from_watchdog)
        else:
            # 都失败了，继续轮询
            if window:
                window.after(3000, lambda: fetch_subscription(uuid, from_watchdog=from_watchdog))
                
    threading.Thread(target=task, daemon=True).start()

# ================= 自愈机制 (Watchdog) =================

PROXY_PROBE_URLS = (
    "http://cp.cloudflare.com/generate_204",
    "http://www.gstatic.com/generate_204",
)
DIRECT_PROBE_URLS = (
    "http://connect.rom.miui.com/generate_204",
    "https://www.baidu.com",
)
WATCHDOG_FAIL_THRESHOLD = 4

def check_proxy_connectivity():
    proxies = {'http': 'http://127.0.0.1:1080', 'https': 'http://127.0.0.1:1080'}
    try:
        with create_direct_session() as session:
            for probe_url in PROXY_PROBE_URLS:
                try:
                    if session.get(probe_url, proxies=proxies, timeout=5).status_code == 204:
                        return True
                except Exception:
                    continue
        return False
    except Exception:
        return False

def check_direct_connectivity():
    no_proxy = {"http": None, "https": None}
    try:
        with create_direct_session() as session:
            for probe_url in DIRECT_PROBE_URLS:
                try:
                    resp = session.get(probe_url, proxies=no_proxy, timeout=4, allow_redirects=False)
                    if 200 <= resp.status_code < 500:
                        return True
                except Exception:
                    continue
        return False
    except Exception:
        return False

def connection_watchdog(uuid):
    """带协议惩罚降级的连接看门狗（防瞬时抖动误杀版）"""
    global penalized_protocol, penalty_until
    fail_count = 0
    while True:
        time.sleep(10 if fail_count == 0 else 8)
        if proxy_state != 1:
            fail_count = 0
            continue

        if check_proxy_connectivity():
            fail_count = 0
            continue

        fail_count += 1
        if fail_count < WATCHDOG_FAIL_THRESHOLD:
            continue

        fail_count = 0
        if not check_direct_connectivity():
            continue

        print("Watchdog: Proxy down, refreshing config...")
        fetch_subscription(uuid, from_watchdog=True)
        time.sleep(15)  # 正在降级换线，暂停监控 15 秒

# ================= UI 功能 =================

def set_general_proxy():
    global proxy_state
    # 检查对应协议的配置文件是否存在
    config_exists = False
    if current_protocol == "hy2":
        config_exists = HY2_CONFIG_FILE.exists()
    else:
        config_exists = CONFIG_FILE.exists()
    
    if not config_exists:
        messagebox.showinfo(get_text("app_title"), get_message("config_preparing"))
        return
    
    if manage_proxy_process("start"):
        set_linux_proxy(True)
        messagebox.showinfo("Information", get_message("vpn_setup_success"))
        btn_general_proxy.config(state="disabled")
        btn_close_proxy.config(state="normal")
        proxy_state = 1
        toggle_autostart()
    else:
        messagebox.showerror("Error", "Failed to start proxy core.")

def close_proxy():
    global proxy_state
    set_linux_proxy(False, only_if_ours=True)
    manage_proxy_process("stop")
    messagebox.showinfo("Information", get_message("vpn_closed"))
    btn_close_proxy.config(state="disabled")
    btn_general_proxy.config(state="normal")
    proxy_state = 0
    toggle_autostart()

def toggle_autostart():
    autostart_dir = Path.home() / ".config" / "autostart"
    desktop_file = autostart_dir / "xiexievpn.desktop"
    if chk_autostart.get():
        autostart_dir.mkdir(parents=True, exist_ok=True)
        exe_path = os.path.abspath(sys.argv[0])
        content = f"""[Desktop Entry]\nType=Application\nExec={exe_path} 1\nHidden=false\nX-GNOME-Autostart-enabled=true\nName=XiexieVPN\n"""
        with open(desktop_file, "w") as f: f.write(content)
    else:
        if desktop_file.exists(): desktop_file.unlink()
    with open(AUTOSTART_FILE, "w") as f: f.write("1" if chk_autostart.get() else "0")

def on_closing():
    cleanup_proxy_silent(final=True)
    window.destroy()
    sys.exit(0)

# ================= 辅助 UI =================

def create_context_menu(widget):
    """创建右键菜单"""
    menu = Menu(widget, tearoff=0)
    menu.add_command(label=get_text("copy"), command=lambda: widget.event_generate("<<Copy>>"))
    menu.add_command(label=get_text("paste"), command=lambda: widget.event_generate("<<Paste>>"))
    menu.add_command(label=get_text("select_all"), command=lambda: widget.select_range(0, 'end'))
    
    def popup(e):
        menu.post(e.x_root, e.y_root)
    
    # Linux 使用 Button-3
    widget.bind("<Button-3>", popup)
    # 绑定 Ctrl+V, Ctrl+A
    widget.bind("<Control-v>", lambda e: widget.event_generate("<<Paste>>"))
    widget.bind("<Control-a>", lambda e: widget.select_range(0, 'end'))

# ================= 窗口逻辑 =================

def show_main_window(uuid):
    global window, btn_general_proxy, btn_close_proxy, chk_autostart, region_label, protocol_label
    window = tk.Tk()
    window.title(get_text("app_title"))
    window.geometry("420x420")
    
    # 图标处理
    try:
        if PIL_AVAILABLE:
            ico_path = resource_path("favicon.ico")
            if os.path.exists(ico_path):
                img = ImageTk.PhotoImage(Image.open(ico_path))
                window.iconphoto(True, img)
                window.image = img
    except: pass
    
    window.protocol("WM_DELETE_WINDOW", on_closing)

    btn_general_proxy = tk.Button(window, text=get_text("open_vpn"), command=set_general_proxy, pady=5)
    btn_general_proxy.pack(pady=15, fill='x', padx=30)
    
    btn_close_proxy = tk.Button(window, text=get_text("close_vpn"), command=close_proxy, pady=5, state="disabled")
    btn_close_proxy.pack(pady=5, fill='x', padx=30)
    
    chk_autostart = tk.BooleanVar()
    if AUTOSTART_FILE.exists():
        with open(AUTOSTART_FILE, "r") as f: chk_autostart.set(f.read().strip() == "1")
    tk.Checkbutton(window, text=get_text("autostart"), variable=chk_autostart, command=toggle_autostart).pack(pady=10)

    # 协议状态显示
    protocol_label = tk.Label(window, text=get_message("speed_testing"), fg="orange")
    protocol_label.pack(pady=5)

    # 区域显示
    region_label = tk.Label(window, text=f"{get_message('current_region')}: ...", fg="gray")
    region_label.pack(side="bottom", pady=15)

    # 使用双通道订阅拉取（Worker + getuserinfo）
    fetch_subscription(uuid)
    threading.Thread(target=update_checker, daemon=True).start()
    threading.Thread(target=connection_watchdog, args=(uuid,), daemon=True).start()

    if len(sys.argv) > 1 and sys.argv[1] == "1":
        global pending_autostart
        pending_autostart = True
        window.iconify()
    window.mainloop()

if __name__ == "__main__":
    auto_demotion()  # 如果以 root 运行，自动降权到桌面用户
    check_single_instance()
    register_exit_handlers()
    load_language()  # 先加载语言包，以便环境检查能使用国际化文本
    check_environment()  # 验证运行环境（桌面会话、DBus）
    ensure_clean_network_before_login()
    
    login_window = tk.Tk()
    login_window.title(get_text("login_title"))
    login_window.geometry("300x200")
    
    try:
        if PIL_AVAILABLE:
            ico_path = resource_path("favicon.ico")
            if os.path.exists(ico_path):
                img = ImageTk.PhotoImage(Image.open(ico_path))
                login_window.iconphoto(True, img)
    except: pass

    tk.Label(login_window, text=get_text("login_prompt")).pack(pady=10)
    entry_uuid = tk.Entry(login_window)
    entry_uuid.pack(pady=5)
    
    # 绑定右键菜单
    create_context_menu(entry_uuid)
    
    saved_uuid = ""
    if UUID_FILE.exists():
        with open(UUID_FILE, "r") as f: saved_uuid = f.read().strip()
        entry_uuid.insert(0, saved_uuid)
    
    # 检查是否启用了自动登录
    auto_login_enabled = AUTO_LOGIN_FILE.exists()
    
    def do_login():
        u = entry_uuid.get().strip()
        if len(u) > 5:
            # 增加服务端校验，拒绝无效的随机码（双通道容灾）
            try:
                response = post_api_with_failover("/login", {"code": u}, timeouts=(6, 8))
                if response.status_code == 200:
                    with open(UUID_FILE, "w") as f: f.write(u)
                    if chk_remember.get():
                        with open(AUTO_LOGIN_FILE, "w") as f: f.write("1")
                    else:
                        if AUTO_LOGIN_FILE.exists(): AUTO_LOGIN_FILE.unlink()
                    login_window.destroy()
                    show_main_window(u)
                    sys.exit(0)
                else:
                    msg = get_message("invalid_code") if response.status_code in (400, 401, 404) else get_message("expired") if response.status_code == 403 else get_message("server_error")
                    messagebox.showerror("Error", msg)
            except Exception as e:
                messagebox.showerror("Error", f"{get_message('connection_error')}: {e}")
        else:
            messagebox.showerror("Error", get_message("invalid_code"))

    chk_remember = tk.BooleanVar(value=auto_login_enabled)  # 默认与之前的设置一致
    tk.Checkbutton(login_window, text=get_text("auto_login"), variable=chk_remember).pack()
    tk.Button(login_window, text=get_text("login_button"), command=do_login).pack(pady=10)

    # 如果已启用自动登录且已有保存的 UUID，先走 /login 校验（通过才进主界面，403过期或断网则停留在登录窗）
    if auto_login_enabled and len(saved_uuid) > 5:
        do_login()

    login_window.mainloop()
