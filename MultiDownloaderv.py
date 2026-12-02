import os
import re
import sys
import time
import json
import socket
import shutil
import random
import threading
import subprocess
import tempfile
import urllib.request
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor, as_completed
from tkinter import messagebox as MessageBox
from tkinter import filedialog
from PIL import Image, ImageTk 
import customtkinter as ctk 
from yt_dlp import YoutubeDL
from yt_dlp.postprocessor.common import PostProcessor
from yt_dlp.utils import DownloadCancelled, remove_terminal_sequences

# PySocks es necesario para SOCKS4/SOCKS5
try:
    import socks  # noqa: F401
    SOCKS_AVAILABLE = True
except ImportError:
    SOCKS_AVAILABLE = False

# Notificaciones nativas de Windows
try:
    from win10toast import ToastNotifier
    toaster = ToastNotifier()
except ImportError:
    toaster = None

# Configuración Global
ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

# ========== PALETA DE COLORES ==========
BG_COLOR = "#0F172A"
CARD_BG = "#1E293B"
CARD_BORDER = "#334155"
ACCENT_BLUE = "#3B82F6"
ACCENT_GREEN = "#10B981"
ACCENT_ORANGE = "#F59E0B"
TEXT_MAIN = "#F8FAFC"
TEXT_MUTED = "#94A3B8"
ACCENT_RED = "#EF4444"

# ========== CACHÉ DE PINGS Y CONFIG DE TEST ==========
_proxy_ping_cache = {}          # {tipo: {proxy: ping_ms | None}}
PING_TIMEOUT = 6                # segundos por proxy
PING_MAX_WORKERS = 30           # tests en paralelo
PING_URL_PATH = "/generate_204" # respuesta 204 sin cuerpo, muy ligera
PING_URL_HOST = "www.gstatic.com"


# ========== FUNCIONES AUXILIARES ==========

def send_notification(title, message):
    if toaster:
        try:
            threading.Thread(target=toaster.show_toast, args=(title, message),
                             kwargs={'duration': 5, 'threaded': True}).start()
        except Exception:
            pass

def get_base_path():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

def get_random_user_agent():
    user_agents = [
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36',
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0',
    ]
    return random.choice(user_agents)

def detect_installed_browsers():
    browsers = []
    browser_paths = {
        'chrome': [
            os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Google', 'Chrome', 'User Data'),
            os.path.join(os.environ.get('PROGRAMFILES', ''), 'Google', 'Chrome', 'Application', 'chrome.exe'),
            os.path.join(os.environ.get('PROGRAMFILES(X86)', ''), 'Google', 'Chrome', 'Application', 'chrome.exe'),
        ],
        'firefox': [
            os.path.join(os.environ.get('APPDATA', ''), 'Mozilla', 'Firefox', 'Profiles'),
            os.path.join(os.environ.get('PROGRAMFILES', ''), 'Mozilla Firefox', 'firefox.exe'),
            os.path.join(os.environ.get('PROGRAMFILES(X86)', ''), 'Mozilla Firefox', 'firefox.exe'),
        ],
        'edge': [
            os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Microsoft', 'Edge', 'User Data'),
            os.path.join(os.environ.get('PROGRAMFILES(X86)', ''), 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
        ],
        'opera': [
            os.path.join(os.environ.get('APPDATA', ''), 'Opera Software', 'Opera Stable'),
            os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Programs', 'Opera'),
        ],
        'brave': [
            os.path.join(os.environ.get('LOCALAPPDATA', ''), 'BraveSoftware', 'Brave-Browser', 'User Data'),
            os.path.join(os.environ.get('PROGRAMFILES', ''), 'BraveSoftware', 'Brave-Browser', 'Application', 'brave.exe'),
        ],
    }
    if sys.platform != 'win32':
        if sys.platform == 'darwin':
            browser_paths['chrome'].append(os.path.join(os.path.expanduser('~'), 'Library', 'Application Support', 'Google', 'Chrome'))
            browser_paths['firefox'].append(os.path.join(os.path.expanduser('~'), 'Library', 'Application Support', 'Firefox', 'Profiles'))
        else:
            browser_paths['chrome'].append(os.path.join(os.path.expanduser('~'), '.config', 'google-chrome'))
            browser_paths['firefox'].append(os.path.join(os.path.expanduser('~'), '.mozilla', 'firefox'))
    for browser, paths in browser_paths.items():
        for path in paths:
            if os.path.exists(path):
                if browser not in browsers:
                    browsers.append(browser)
                break
    return browsers


# ========== GESTIÓN DE COOKIES ==========

def get_cookie_file_path():
    return os.path.join(get_base_path(), "cookies.txt")

def browser_has_dpapi_issue(browser_name):
    return browser_name.lower() in ["chrome", "edge", "brave", "opera"]

def validate_cookie_file(cookie_path):
    if not os.path.exists(cookie_path):
        return False
    try:
        with open(cookie_path, 'r', encoding='utf-8') as f:
            content = f.read()
            if not content.startswith('# Netscape HTTP Cookie File'):
                return False
            lines = [line.strip() for line in content.split('\n') if line.strip() and not line.startswith('#')]
            for line in lines:
                parts = line.split('\t')
                if len(parts) >= 7:
                    return True
        return False
    except Exception:
        return False


# ========== GESTIÓN DE PROXIES Y APIS ==========

def _load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, 'r') as f:
                return json.load(f)
        except Exception:
            pass
    return default

def _save_json(path, data):
    try:
        with open(path, 'w') as f:
            json.dump(data, f, indent=2)
        return True
    except Exception:
        return False

def load_proxy_list():
    """Devuelve (http, socks4, socks5). Compatible con archivos viejos."""
    data = _load_json(os.path.join(get_base_path(), "proxies.json"), {})
    return data.get('http', []), data.get('socks4', []), data.get('socks5', [])

def save_proxy_list(http_proxies, socks4_proxies, socks5_proxies):
    return _save_json(
        os.path.join(get_base_path(), "proxies.json"),
        {'http': http_proxies, 'socks4': socks4_proxies, 'socks5': socks5_proxies}
    )

def load_custom_apis():
    data = _load_json(os.path.join(get_base_path(), "custom_apis.json"), {})
    return {'http': data.get('http', []), 'socks4': data.get('socks4', []), 'socks5': data.get('socks5', [])}

def save_custom_apis(apis_dict):
    return _save_json(os.path.join(get_base_path(), "custom_apis.json"), apis_dict)

# --- MÚLTIPLES FUENTES DE PROXIES ---
_PROXY_SOURCES = {
    'http': [
        "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=10000&country=all&ssl=all&anonymity=all",
        "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
        "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
        "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/http.txt",
        "https://raw.githubusercontent.com/iplocate/free-proxy-list/main/protocols/http.txt",
        "https://raw.githubusercontent.com/stormsia/proxy-list/main/http.txt",
    ],
    'socks4': [
        "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=socks4&timeout=10000&country=all",
        "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks4.txt",
        "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks4.txt",
        "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/socks4.txt",
        "https://raw.githubusercontent.com/iplocate/free-proxy-list/main/protocols/socks4.txt",
    ],
    'socks5': [
        "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=socks5&timeout=10000&country=all",
        "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt",
        "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks5.txt",
        "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/socks5.txt",
        "https://raw.githubusercontent.com/iplocate/free-proxy-list/main/protocols/socks5.txt",
    ],
}

def get_proxies_from_api(proxy_type='http', status_cb=None):
    """Consulta todas las fuentes de proxy_type en paralelo y devuelve lista única."""
    if proxy_type in ('socks4', 'socks5') and not SOCKS_AVAILABLE:
        if status_cb:
            status_cb("⚠️ PySocks no instalado")
        return []

    sources = list(_PROXY_SOURCES.get(proxy_type, []))
    sources += load_custom_apis().get(proxy_type, [])

    headers = {'User-Agent': get_random_user_agent()}
    collected = []

    def fetch_one(url):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as response:
                if response.getcode() == 200:
                    text = response.read().decode('utf-8', errors='ignore').strip()
                    return [p.strip() for p in text.split('\n') if ':' in p and len(p.strip().split(':')) == 2]
        except Exception:
            pass
        return []

    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = {executor.submit(fetch_one, url): url for url in sources}
        for future in as_completed(futures):
            collected.extend(future.result())
            if status_cb:
                try:
                    status_cb(f"📥 {len(set(collected))} proxies únicos obtenidos...")
                except Exception:
                    pass

    return list(dict.fromkeys(collected))

def refresh_proxies(proxy_type='http', status_cb=None):
    """Descarga proxies de todas las fuentes y los guarda, conservando otros tipos."""
    new = get_proxies_from_api(proxy_type, status_cb=status_cb)
    if new:
        http_p, socks4_p, socks5_p = load_proxy_list()
        if proxy_type == 'http':
            save_proxy_list(new, socks4_p, socks5_p)
        elif proxy_type == 'socks4':
            save_proxy_list(http_p, new, socks5_p)
        else:
            save_proxy_list(http_p, socks4_p, new)
        _proxy_ping_cache.pop(proxy_type, None)
    return new

def get_random_proxy(proxy_type='http'):
    http_p, socks4_p, socks5_p = load_proxy_list()
    all_lists = {'http': http_p, 'socks4': socks4_p, 'socks5': socks5_p}
    proxies = all_lists.get(proxy_type, [])
    if not proxies:
        proxies = refresh_proxies(proxy_type)
    return random.choice(proxies) if proxies else None

# --- PING / TEST DE PROXIES ---

def test_proxy_ping(proxy, proxy_type='http'):
    """Devuelve latencia en ms (float) o None si el proxy no funciona.
    Mide: conexión TCP al proxy + forwarding HTTP a www.gstatic.com/generate_204."""
    if proxy_type in ('socks4', 'socks5') and not SOCKS_AVAILABLE:
        return None
    try:
        host, port_str = proxy.rsplit(':', 1)
        port = int(port_str)
    except (ValueError, AttributeError):
        return None

    try:
        start = time.time()

        if proxy_type == 'http':
            s = socket.create_connection((host, port), timeout=PING_TIMEOUT)
            s.settimeout(PING_TIMEOUT)
            req = (f"GET http://{PING_URL_HOST}{PING_URL_PATH} HTTP/1.1\r\n"
                   f"Host: {PING_URL_HOST}\r\n"
                   f"User-Agent: {get_random_user_agent()}\r\n"
                   f"Connection: close\r\n\r\n")
            s.sendall(req.encode())
            data = s.recv(512)
            s.close()
            first_line = data.split(b'\r\n', 1)[0]
            if b'204' not in first_line:
                return None
        else:
            import socks as socks_module
            s = socks_module.socksocket()
            s.set_proxy(socks_module.SOCKS4 if proxy_type == 'socks4' else socks_module.SOCKS5, host, port)
            s.settimeout(PING_TIMEOUT)
            s.connect((PING_URL_HOST, 80))
            s.sendall((f"GET {PING_URL_PATH} HTTP/1.1\r\n"
                       f"Host: {PING_URL_HOST}\r\n"
                       f"Connection: close\r\n\r\n").encode())
            data = s.recv(512)
            s.close()
            first_line = data.split(b'\r\n', 1)[0]
            if b'204' not in first_line:
                return None

        return (time.time() - start) * 1000.0
    except Exception:
        return None

def test_proxies_batch(proxies, proxy_type='http', progress_cb=None):
    """Testea todos los proxies en paralelo. Devuelve {proxy: ping_ms | None}."""
    results = {}
    if not proxies:
        return results
    with ThreadPoolExecutor(max_workers=PING_MAX_WORKERS) as executor:
        future_to_proxy = {executor.submit(test_proxy_ping, p, proxy_type): p for p in proxies}
        for future in as_completed(future_to_proxy):
            proxy = future_to_proxy[future]
            try:
                results[proxy] = future.result()
            except Exception:
                results[proxy] = None
            if progress_cb:
                try:
                    progress_cb()
                except Exception:
                    pass
    return results

def get_best_proxy(proxy_type='http', auto_fetch=True):
    """Devuelve el proxy con menor ping, usando caché si existe."""
    http_p, socks4_p, socks5_p = load_proxy_list()
    all_lists = {'http': http_p, 'socks4': socks4_p, 'socks5': socks5_p}
    proxies = all_lists.get(proxy_type, [])

    if not proxies and auto_fetch:
        proxies = refresh_proxies(proxy_type)
    if not proxies:
        return None

    cache = _proxy_ping_cache.get(proxy_type, {})
    cached_valid = {p: ping for p, ping in cache.items()
                    if p in proxies and ping is not None}
    if cached_valid:
        return min(cached_valid, key=cached_valid.get)

    results = test_proxies_batch(proxies, proxy_type)
    _proxy_ping_cache[proxy_type] = results
    valid = {p: ping for p, ping in results.items() if ping is not None}
    if not valid:
        return None
    return min(valid, key=valid.get)

def get_cached_ping(proxy_type, proxy):
    return _proxy_ping_cache.get(proxy_type, {}).get(proxy)


# Contenedores donde yt-dlp puede incrustar carátula
THUMBNAIL_EXTS = {'mp3', 'm4a', 'mp4', 'mkv'}
_TITLE_JUNK = re.compile(
    r'\s*[\(\[][^\)\]]*\b(official|oficial|video|v[ií]deo|audio|lyrics?|letra|visuali[sz]er|'
    r'remaster(ed)?|hd|hq|4k|mv|videoclip|clip)\b[^\)\]]*[\)\]]', re.IGNORECASE)

def music_tags(info, force=False):
    artist = info.get('artist') or ', '.join(info.get('artists') or [])
    track = info.get('track')
    if not (force or track or artist or 'Music' in (info.get('categories') or [])):
        return {}
    title = info.get('title') or ''
    parsed = re.match(r'(.+?)\s+[-–—]\s+(.+)', title)
    if not artist:
        channel = info.get('uploader') or info.get('channel') or ''
        channel = re.sub(r'(\s*-\s*Topic|VEVO|\s+Official)$', '', channel, flags=re.IGNORECASE).strip()
        artist = parsed.group(1).strip() if parsed else channel
    if not track:
        track = _TITLE_JUNK.sub('', parsed.group(2) if parsed else title).strip() or title
    return {k: v for k, v in (('meta_title', track), ('meta_artist', artist)) if v}

class MusicTagsPP(PostProcessor):
    def __init__(self, force=False):
        super().__init__()
        self.force = force
    def run(self, info):
        info.update(music_tags(info, self.force))
        return [], info

def build_media_opts(v_res, v_fmt, a_fmt, embed_metadata):
    opts = {}
    pps = []
    if a_fmt != "none" and v_fmt == "none":
        opts['format'] = 'bestaudio/best'
        pps.append({'key': 'FFmpegExtractAudio', 'preferredcodec': a_fmt, 'preferredquality': '192'})
        final_ext = a_fmt
    elif v_fmt != "none":
        h = '' if v_res in ("mejor", "none") else f'[height<={v_res.rstrip("p")}]'
        a_ext = {'mp4': '[ext=m4a]', 'webm': '[ext=webm]'}.get(v_fmt, '')
        opts['format'] = (f'bestvideo{h}[ext={v_fmt}]+bestaudio{a_ext}/best{h}[ext={v_fmt}]'
                          f'/bestvideo{h}+bestaudio/best{h}/best')
        if v_fmt == 'webm':
            opts['merge_output_format'] = 'webm/mkv'
            pps.append({'key': 'FFmpegVideoConvertor', 'preferedformat': 'webm'})
            opts['postprocessor_args'] = {'videoconvertor': [
                '-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-cpu-used', '8', '-row-mt', '1',
                '-b:v', '0', '-crf', '32', '-c:a', 'libopus']}
        else:
            opts['merge_output_format'] = v_fmt
            pps.append({'key': 'FFmpegVideoRemuxer', 'preferedformat': v_fmt})
        final_ext = v_fmt
    else:
        final_ext = None

    if embed_metadata:
        pps.append({'key': 'FFmpegMetadata', 'add_metadata': True, 'add_chapters': True})
        if final_ext in THUMBNAIL_EXTS:
            pps.append({'key': 'FFmpegThumbnailsConvertor', 'format': 'jpg', 'when': 'before_dl'})
            pps.append({'key': 'EmbedThumbnail'})
            opts['writethumbnail'] = True
            if final_ext in ('mp3', 'm4a'):
                opts.setdefault('postprocessor_args', {})['thumbnailsconvertor+ffmpeg_o'] = [
                    '-vf', "crop='min(iw,ih)':'min(iw,ih)'", '-q:v', '2']

    opts['postprocessors'] = pps
    return opts

def remove_partial_files(download_paths, thumb_paths):
    candidates = set(filter(None, thumb_paths))
    for p in filter(None, download_paths):
        candidates.update((p + '.part', p + '.ytdl'))
        if p.endswith(('.part', '.ytdl')) or re.search(r'\.f[\w-]+\.\w+$', p):
            candidates.add(p)
    for p in candidates:
        try:
            if os.path.isfile(p):
                os.remove(p)
        except OSError:
            pass


# ========== CLASE PRINCIPAL DE INTERFAZ ==========

ORIGINAL = "Original"
PROXY_SELECTION_BEST = "Menor Ping"
PROXY_SELECTION_RANDOM = "Aleatorio"


class MultiDownloaderGUI:
    def __init__(self, master):
        self.master = master
        master.title("Multi Downloader Pro v4.1")
        height = min(900, master.winfo_screenheight() - 80)
        master.geometry(f"850x{height}")
        master.minsize(780, min(750, height))
        self.master.configure(fg_color=BG_COLOR)

        # Variables de estado
        self.video_resolution = ctk.StringVar(value="mejor")
        self.video_format = ctk.StringVar(value=ORIGINAL)
        self.audio_format = ctk.StringVar(value=ORIGINAL)
        self.cancel_event = threading.Event()
        self.output_path = ctk.StringVar(value=os.path.expanduser("~/Downloads"))
        self.ffmpeg_custom_path = ctk.StringVar(value="") 
        self.use_proxy = ctk.BooleanVar(value=False)
        self.proxy_type = ctk.StringVar(value="http")
        self.proxy_selection = ctk.StringVar(value=PROXY_SELECTION_BEST)
        self.auto_retry_proxy = ctk.BooleanVar(value=True)
        self.auto_fetch_proxies = ctk.BooleanVar(value=True)
        
        self.use_cookies = ctk.BooleanVar(value=False)
        self.cookie_type = ctk.StringVar(value="archivo")
        self.selected_browser = ctk.StringVar(value="ninguno")
        self.embed_metadata = ctk.BooleanVar(value=True)
        
        self.installed_browsers = detect_installed_browsers()
        if self.installed_browsers:
            self.selected_browser.set(self.installed_browsers[0])
        self.has_cookie_file = os.path.exists(get_cookie_file_path())

        # --- CABECERA ---
        self.header_frame = ctk.CTkFrame(master, fg_color="transparent")
        self.header_frame.pack(fill=ctk.X, padx=25, pady=(15, 5))

        logo_path = os.path.join(get_base_path(), "assets", "logo.jpg")
        if os.path.exists(logo_path):
            try:
                logo_image = Image.open(logo_path)
                self.logo_image_ctk = ctk.CTkImage(
                    dark_image=logo_image, light_image=logo_image, size=(50, 50))
                logo_label = ctk.CTkLabel(self.header_frame, image=self.logo_image_ctk, text="")
                logo_label.pack(side=ctk.LEFT, padx=(0, 12))
            except Exception as e:
                print(f"Error al cargar el logo: {e}")

        title_box = ctk.CTkFrame(self.header_frame, fg_color="transparent")
        title_box.pack(side=ctk.LEFT)

        ctk.CTkLabel(title_box, text="Multi Downloader Pro",
                     font=ctk.CTkFont(size=20, weight="bold"), text_color=TEXT_MAIN).pack(anchor="w")
        ctk.CTkLabel(title_box, text="v4.1 • Multi-Proxy • Menor Ping • SOCKS4/5",
                     font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(anchor="w")

        ctk.CTkButton(self.header_frame, text="💖 Apoyar", command=self.popup_donate,
                      fg_color="#EC4899", hover_color="#DB2777", text_color="white",
                      width=85, height=28, corner_radius=6).pack(side=ctk.RIGHT, padx=5)
        ctk.CTkButton(self.header_frame, text="Acerca de", command=self.popup_author,
                      fg_color=CARD_BG, hover_color=CARD_BORDER, text_color=TEXT_MAIN,
                      width=85, height=28, corner_radius=6).pack(side=ctk.RIGHT)

        # --- SCROLL PRINCIPAL ---
        self.scroll_container = ctk.CTkScrollableFrame(master, fg_color="transparent", corner_radius=0)
        self.scroll_container.pack(fill=ctk.BOTH, expand=True, padx=15, pady=5)

        self.build_url_card()
        self.build_paths_card()
        self.build_options_card()
        self.build_advanced_card()
        self.build_footer_actions(master)

        master.after(150, lambda: self.scroll_container._parent_canvas.yview_moveto(0))

    # ---------- CONSTRUCCIÓN DE UI ----------

    def build_card(self, title):
        card = ctk.CTkFrame(self.scroll_container, fg_color=CARD_BG,
                            border_color=CARD_BORDER, border_width=1, corner_radius=10)
        card.pack(fill=ctk.X, pady=8, padx=10, ipadx=10, ipady=10)
        if title:
            ctk.CTkLabel(card, text=title, font=ctk.CTkFont(size=13, weight="bold"),
                         text_color=TEXT_MAIN).pack(anchor="w", pady=(0, 8))
        return card

    def build_url_card(self):
        card = self.build_card("📋 Cola de Descargas")
        sub_header = ctk.CTkFrame(card, fg_color="transparent")
        sub_header.pack(fill=ctk.X, pady=(0, 5))
        ctk.CTkLabel(sub_header, text="Pega las URLs (una por línea):",
                     font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(side=ctk.LEFT)
        self.url_count_label = ctk.CTkLabel(sub_header, text="",
                                            font=ctk.CTkFont(size=11, weight="bold"),
                                            text_color=ACCENT_BLUE)
        self.url_count_label.pack(side=ctk.LEFT, padx=8)

        small = dict(height=24, fg_color=CARD_BORDER, hover_color="#475569", font=ctk.CTkFont(size=11))
        ctk.CTkButton(sub_header, text="📂 Importar .txt", command=self.load_txt_file, width=110, **small).pack(side=ctk.RIGHT)
        ctk.CTkButton(sub_header, text="🗑 Limpiar", command=self.clear_urls, width=80, **small).pack(side=ctk.RIGHT, padx=4)
        ctk.CTkButton(sub_header, text="📋 Pegar", command=self.paste_urls, width=80, **small).pack(side=ctk.RIGHT)

        self.url_textbox = ctk.CTkTextbox(card, height=110, corner_radius=8, font=('Consolas', 11),
                                          fg_color=BG_COLOR, border_color=CARD_BORDER, border_width=1)
        self.url_textbox.pack(fill=ctk.X)
        self.url_textbox.bind("<KeyRelease>", lambda _: self.update_url_count())
        self.update_url_count()

    def build_paths_card(self):
        card = self.build_card("📁 Ubicaciones y Herramientas")
        row1 = ctk.CTkFrame(card, fg_color="transparent")
        row1.pack(fill=ctk.X, pady=4)
        ctk.CTkLabel(row1, text="Destino:", width=80, anchor="w", font=ctk.CTkFont(size=11)).pack(side=ctk.LEFT)
        ctk.CTkEntry(row1, textvariable=self.output_path, state='readonly').pack(side=ctk.LEFT, fill=ctk.X, expand=True, padx=5)
        ctk.CTkButton(row1, text="Buscar", command=self.browse_directory, width=80, fg_color=ACCENT_BLUE).pack(side=ctk.LEFT, padx=2)
        ctk.CTkButton(row1, text="Abrir", command=self.open_output_dir, width=60, fg_color=CARD_BORDER).pack(side=ctk.LEFT, padx=2)

        row2 = ctk.CTkFrame(card, fg_color="transparent")
        row2.pack(fill=ctk.X, pady=4)
        ctk.CTkLabel(row2, text="FFmpeg:", width=80, anchor="w", font=ctk.CTkFont(size=11)).pack(side=ctk.LEFT)
        ctk.CTkEntry(row2, textvariable=self.ffmpeg_custom_path, state='readonly').pack(side=ctk.LEFT, fill=ctk.X, expand=True, padx=5)
        ctk.CTkButton(row2, text="Seleccionar", command=self.browse_ffmpeg_path, width=80, fg_color=CARD_BORDER).pack(side=ctk.LEFT, padx=2)

        self.ffmpeg_status_label = ctk.CTkLabel(card, text="", font=ctk.CTkFont(size=10), anchor="w")
        self.ffmpeg_status_label.pack(fill=ctk.X, padx=(85, 0))
        self.update_ffmpeg_status()

    def update_ffmpeg_status(self):
        custom = self.ffmpeg_custom_path.get()
        if custom and os.path.exists(custom):
            text, color = "✅ Usando el FFmpeg seleccionado", ACCENT_GREEN
        elif shutil.which("ffmpeg"):
            text, color = "✅ FFmpeg detectado en el sistema (opcional elegir otro)", ACCENT_GREEN
        else:
            text, color = "⚠️ FFmpeg no encontrado: sin él no se pueden convertir formatos ni añadir metadatos", ACCENT_ORANGE
        self.ffmpeg_status_label.configure(text=text, text_color=color)

    def update_url_count(self):
        n = len(self.get_urls_from_textbox())
        self.url_count_label.configure(text=f"{n} URL{'s' if n != 1 else ''} en cola" if n else "")

    def paste_urls(self):
        try:
            text = self.master.clipboard_get().strip()
        except tk.TclError:
            return
        if text:
            current = self.url_textbox.get("1.0", "end-1c")
            self.url_textbox.insert("end", ("\n" if current.strip() else "") + text)
            self.update_url_count()

    def clear_urls(self):
        self.url_textbox.delete("1.0", "end")
        self.update_url_count()

    def build_options_card(self):
        card = self.build_card("⚙️ Formato y Calidad")
        opts_frame = ctk.CTkFrame(card, fg_color="transparent")
        opts_frame.pack(fill=ctk.X)
        opts_frame.grid_columnconfigure((0, 1, 2), weight=1)

        f1 = ctk.CTkFrame(opts_frame, fg_color="transparent")
        f1.grid(row=0, column=0, sticky="ew", padx=5)
        ctk.CTkLabel(f1, text="Resolución Video", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(anchor="w")
        ctk.CTkOptionMenu(f1, variable=self.video_resolution,
                          values=["mejor", "2160p", "1440p", "1080p", "720p", "480p"]).pack(fill=ctk.X, pady=2)

        f2 = ctk.CTkFrame(opts_frame, fg_color="transparent")
        f2.grid(row=0, column=1, sticky="ew", padx=5)
        ctk.CTkLabel(f2, text="Formato Video", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(anchor="w")
        ctk.CTkOptionMenu(f2, variable=self.video_format, values=[ORIGINAL, "mp4", "webm", "mkv"]).pack(fill=ctk.X, pady=2)

        f3 = ctk.CTkFrame(opts_frame, fg_color="transparent")
        f3.grid(row=0, column=2, sticky="ew", padx=5)
        ctk.CTkLabel(f3, text="Formato Audio", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(anchor="w")
        ctk.CTkOptionMenu(f3, variable=self.audio_format, values=[ORIGINAL, "mp3", "wav", "m4a"]).pack(fill=ctk.X, pady=2)

        ctk.CTkCheckBox(card, text="Incrustar carátula y metadatos (título, artista, capítulos) en audio y video",
                        variable=self.embed_metadata, font=ctk.CTkFont(size=11)).pack(anchor="w", pady=(10, 0))

    def build_advanced_card(self):
        card = self.build_card("🛡️ Red y Autenticación")

        # ===== COOKIES =====
        self.cookie_frame = ctk.CTkFrame(card, fg_color="transparent")
        self.cookie_frame.pack(fill=ctk.X, pady=(0, 8))
        ctk.CTkCheckBox(self.cookie_frame, text="🔐 Usar autenticación (cookies)",
                        variable=self.use_cookies, command=self.on_cookie_toggle,
                        font=ctk.CTkFont(size=11)).pack(anchor="w")

        self.cookie_options_frame = ctk.CTkFrame(card, fg_color="transparent")
        self.cookie_options_frame.pack(fill=ctk.X, padx=20, pady=(5, 0))

        method_frame = ctk.CTkFrame(self.cookie_options_frame, fg_color="transparent")
        method_frame.pack(fill=ctk.X, pady=2)
        ctk.CTkLabel(method_frame, text="Método:", font=ctk.CTkFont(size=11),
                     text_color=TEXT_MUTED).pack(side=ctk.LEFT, padx=(0, 10))
        ctk.CTkOptionMenu(method_frame, variable=self.cookie_type,
                          values=["archivo", "navegador"], width=120,
                          command=self.on_cookie_type_change).pack(side=ctk.LEFT)

        self.method_buttons_frame = ctk.CTkFrame(self.cookie_options_frame, fg_color="transparent")
        self.method_buttons_frame.pack(fill=ctk.X, pady=5)
        self.update_cookie_buttons()

        self.cookie_status_label = ctk.CTkLabel(self.cookie_options_frame, text="",
                                                font=ctk.CTkFont(size=10), text_color=TEXT_MUTED)
        self.cookie_status_label.pack(anchor="w", pady=(2, 0))
        self.update_cookie_status()
        self.on_cookie_toggle()

        ctk.CTkFrame(card, height=1, fg_color=CARD_BORDER).pack(fill=ctk.X, pady=8)

        # ===== PROXIES =====
        proxy_head = ctk.CTkFrame(card, fg_color="transparent")
        proxy_head.pack(fill=ctk.X)
        ctk.CTkCheckBox(proxy_head, text="Habilitar Proxy",
                        variable=self.use_proxy, font=ctk.CTkFont(size=11)).pack(side=ctk.LEFT)

        # Mostrar SIEMPRE las 3 opciones (con aviso aparte si PySocks falta)
        proxy_types = ["http", "socks4", "socks5"]
        ctk.CTkOptionMenu(proxy_head, variable=self.proxy_type, values=proxy_types,
                          width=100, height=24).pack(side=ctk.LEFT, padx=6)

        ctk.CTkLabel(proxy_head, text="Modo:", font=ctk.CTkFont(size=11),
                     text_color=TEXT_MUTED).pack(side=ctk.LEFT, padx=(6, 4))
        ctk.CTkOptionMenu(proxy_head, variable=self.proxy_selection,
                          values=[PROXY_SELECTION_BEST, PROXY_SELECTION_RANDOM],
                          width=110, height=24).pack(side=ctk.LEFT)

        # Fila de botones de proxies
        proxy_btns = ctk.CTkFrame(card, fg_color="transparent")
        proxy_btns.pack(fill=ctk.X, pady=(8, 0))
        ctk.CTkButton(proxy_btns, text="Obtener", command=self.fetch_proxies_now,
                      width=80, height=26, fg_color=ACCENT_GREEN).pack(side=ctk.LEFT, padx=2)
        ctk.CTkButton(proxy_btns, text="Gestionar", command=self.manage_proxies,
                      width=80, height=26, fg_color=CARD_BORDER).pack(side=ctk.LEFT, padx=2)
        ctk.CTkButton(proxy_btns, text="APIs", command=self.manage_custom_apis,
                      width=80, height=26, fg_color=ACCENT_ORANGE).pack(side=ctk.LEFT, padx=2)
        ctk.CTkButton(proxy_btns, text="📊 Ver con Ping", command=self.view_proxies_with_ping,
                      width=120, height=26, fg_color="#7C3AED", hover_color="#6D28D9").pack(side=ctk.LEFT, padx=2)

        # Estado del proxy actual (cache)
        self.proxy_status_label = ctk.CTkLabel(card, text="", font=ctk.CTkFont(size=10),
                                               text_color=TEXT_MUTED, anchor="w")
        self.proxy_status_label.pack(fill=ctk.X, pady=(6, 0))
        self.update_proxy_status_label()

        if not SOCKS_AVAILABLE:
            ctk.CTkLabel(card, text="⚠️ PySocks no instalado: SOCKS4/SOCKS5 no disponibles  →  pip install requests[socks]",
                         font=ctk.CTkFont(size=10), text_color=ACCENT_ORANGE).pack(anchor="w", pady=(4, 0))

    def update_proxy_status_label(self):
        ptype = self.proxy_type.get()
        cache = _proxy_ping_cache.get(ptype, {})
        valid = {p: ping for p, ping in cache.items() if ping is not None}
        if valid:
            best = min(valid, key=valid.get)
            self.proxy_status_label.configure(
                text=f"🏆 Mejor {ptype.upper()}: {best} ({valid[best]:.0f} ms)",
                text_color=ACCENT_GREEN)
        else:
            self.proxy_status_label.configure(
                text="💡 Sin pings cacheados: usa 'Ver con Ping' para testear",
                text_color=TEXT_MUTED)

    def update_cookie_buttons(self):
        for widget in self.method_buttons_frame.winfo_children():
            widget.destroy()
        method = self.cookie_type.get()
        if method == "archivo":
            ctk.CTkButton(self.method_buttons_frame, text="📂 Seleccionar cookies.txt",
                          command=self.select_cookie_file, width=180, height=26,
                          fg_color=ACCENT_ORANGE).pack(side=ctk.LEFT, padx=2)
            ctk.CTkButton(self.method_buttons_frame, text="📋 Ayuda",
                          command=self.show_cookie_help, width=100, height=26,
                          fg_color=CARD_BORDER).pack(side=ctk.LEFT, padx=2)
        elif method == "navegador":
            browser_values = self.installed_browsers if self.installed_browsers else ["ninguno"]
            ctk.CTkOptionMenu(self.method_buttons_frame, variable=self.selected_browser,
                              values=browser_values, width=120, height=26,
                              command=lambda _: self.update_dpapi_warning()).pack(side=ctk.LEFT, padx=2)
            ctk.CTkButton(self.method_buttons_frame, text="🔄 Detectar",
                          command=self.refresh_browsers, width=100, height=26,
                          fg_color=CARD_BORDER).pack(side=ctk.LEFT, padx=2)
            self.dpapi_label = ctk.CTkLabel(self.method_buttons_frame, text="",
                                            font=ctk.CTkFont(size=10), text_color=ACCENT_RED)
            self.dpapi_label.pack(side=ctk.LEFT, padx=5)
            self.update_dpapi_warning()

    def update_dpapi_warning(self):
        risky = browser_has_dpapi_issue(self.selected_browser.get())
        self.dpapi_label.configure(
            text="⚠️ Chrome/Edge pueden fallar. Usa Firefox o archivo." if risky else "")

    def update_cookie_status(self):
        status_text = ""
        method = self.cookie_type.get()
        if method == "archivo":
            if self.has_cookie_file and validate_cookie_file(get_cookie_file_path()):
                status_text = "✅ cookies.txt válido"
            else:
                status_text = "❌ No hay cookies.txt válido. Selecciona uno."
        elif method == "navegador":
            if self.installed_browsers:
                status_text = f"✅ Navegadores: {', '.join(self.installed_browsers)}"
            else:
                status_text = "❌ No hay navegadores detectados"
        self.cookie_status_label.configure(text=status_text)

    def on_cookie_toggle(self):
        if self.use_cookies.get():
            self.cookie_options_frame.pack(fill=ctk.X, padx=20, pady=(0, 4), after=self.cookie_frame)
            self.update_cookie_buttons()
            self.update_cookie_status()
        else:
            self.cookie_options_frame.pack_forget()

    def on_cookie_type_change(self, choice):
        self.update_cookie_buttons()
        self.update_cookie_status()

    def select_cookie_file(self):
        filepath = filedialog.askopenfilename(
            title="Seleccionar archivo de cookies",
            filetypes=[("Cookies files", "*.txt"), ("All files", "*.*")])
        if filepath:
            dest_path = get_cookie_file_path()
            try:
                shutil.copy2(filepath, dest_path)
                self.has_cookie_file = True
                self.update_cookie_status()
                MessageBox.showinfo("Éxito", f"Cookies guardadas en:\n{dest_path}")
            except Exception as e:
                MessageBox.showerror("Error", f"No se pudo copiar:\n{e}")

    def show_cookie_help(self):
        help_text = """📖 FORMATO COOKIES.TXT

El archivo debe estar en formato Netscape:

# Netscape HTTP Cookie File
.youtube.com\tTRUE\t/\tFALSE\t1234567890\tVISITOR_INFO1_LIVE\tvalor...
.youtube.com\tTRUE\t/\tFALSE\t1234567890\tCONSENT\tvalor...

📌 CÓMO EXPORTAR:
1. Instala "Get cookies.txt LOCALLY" en Chrome
2. Ve a YouTube, haz clic en la extensión
3. Haz clic en "Export" y guarda como cookies.txt
4. Selecciona el archivo con el botón "Seleccionar cookies.txt"
"""
        MessageBox.showinfo("Formato de Cookies", help_text)

    def build_footer_actions(self, master):
        footer = ctk.CTkFrame(master, fg_color=CARD_BG, corner_radius=0,
                              border_color=CARD_BORDER, border_width=1)
        footer.pack(fill=ctk.X, side=ctk.BOTTOM)

        status_container = ctk.CTkFrame(footer, fg_color="transparent")
        status_container.pack(fill=ctk.X, padx=20, pady=(10, 5))

        status_row = ctk.CTkFrame(status_container, fg_color="transparent")
        status_row.pack(fill=ctk.X)
        self.status_label = ctk.CTkLabel(status_row, text="Listo para iniciar descargas",
                                         font=ctk.CTkFont(size=11), text_color=TEXT_MUTED, anchor="w")
        self.status_label.pack(side=ctk.LEFT, fill=ctk.X, expand=True)
        self.queue_label = ctk.CTkLabel(status_row, text="",
                                        font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_MAIN)
        self.queue_label.pack(side=ctk.RIGHT)

        self.progress_bar = ctk.CTkProgressBar(status_container, height=8, progress_color=ACCENT_BLUE)
        self.progress_bar.pack(fill=ctk.X, pady=(4, 0))
        self.progress_bar.set(0)

        btn_container = ctk.CTkFrame(footer, fg_color="transparent")
        btn_container.pack(fill=ctk.X, padx=20, pady=(5, 12))

        self.download_button = ctk.CTkButton(
            btn_container, text="⬇️ DESCARGAR COLA", command=self.start_download,
            font=ctk.CTkFont(size=13, weight="bold"), fg_color=ACCENT_BLUE,
            hover_color="#2563EB", height=38)
        self.download_button.pack(side=ctk.LEFT, fill=ctk.X, expand=True, padx=(0, 5))

        self.audio_button = ctk.CTkButton(
            btn_container, text="🎵 Solo Audio", command=self.download_audio_only,
            width=110, height=38, fg_color=ACCENT_GREEN, hover_color="#059669", text_color="white")
        self.audio_button.pack(side=ctk.LEFT, padx=2)

        self.video_button = ctk.CTkButton(
            btn_container, text="🎬 Solo Video", command=self.download_video_only,
            width=110, height=38, fg_color=ACCENT_GREEN, hover_color="#059669", text_color="white")
        self.video_button.pack(side=ctk.LEFT, padx=2)

        self.cancel_button = ctk.CTkButton(
            btn_container, text="⏹ Cancelar", command=self.cancel_download, state="disabled",
            width=100, height=38, fg_color=ACCENT_RED, hover_color="#DC2626", text_color="white")
        self.cancel_button.pack(side=ctk.LEFT, padx=(2, 0))


    # ---------- LÓGICA ----------

    def load_txt_file(self):
        filepath = filedialog.askopenfilename(filetypes=[("Text files", "*.txt")])
        if filepath:
            with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
                self.url_textbox.insert("end", f"\n{f.read()}")
            self.update_url_count()

    def open_output_dir(self):
        path = self.output_path.get()
        if os.path.exists(path):
            if sys.platform == 'win32':
                os.startfile(path)
            else:
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', path])

    def get_urls_from_textbox(self):
        raw_urls = self.url_textbox.get("1.0", "end-1c").strip().split('\n')
        return [u.strip() for u in raw_urls if u.strip().startswith("http")]

    def popup_author(self):
        MessageBox.showinfo("Acerca de",
                            "Multi Downloader Pro v4.1\nDesarrollado Por FayDev\n"
                            "Múltiples APIs de proxies · Selección por menor ping · SOCKS4/5")

    def popup_donate(self):
        MessageBox.showinfo("Donar",
                            "¡Gracias por usar Multi Downloader Pro!\n\n"
                            "PayPal: https://www.paypal.me/faycraxE\n\n"
                            "Tu apoyo ayuda a mantener el proyecto actualizado.")

    def refresh_browsers(self):
        self.status_label.configure(text="🔍 Buscando navegadores...")
        self.installed_browsers = detect_installed_browsers()
        if self.installed_browsers:
            self.selected_browser.set(self.installed_browsers[0])
            MessageBox.showinfo("Éxito",
                                f"Navegadores encontrados: {', '.join([b.title() for b in self.installed_browsers])}")
            self.status_label.configure(text=f"✅ {len(self.installed_browsers)} navegadores detectados")
        else:
            MessageBox.showwarning("Sin resultados", "No se encontraron navegadores compatibles.")
            self.status_label.configure(text="❌ No se detectaron navegadores")
        self.update_cookie_status()
        self.update_cookie_buttons()

    def browse_directory(self):
        directory = filedialog.askdirectory()
        if directory:
            self.output_path.set(directory)

    def browse_ffmpeg_path(self):
        filepath = filedialog.askopenfilename(defaultextension=".exe",
                                              filetypes=[("Executable", "*.exe"), ("All files", "*.*")])
        if filepath:
            self.ffmpeg_custom_path.set(filepath)
            self.update_ffmpeg_status()

    # ---------- PROXIES: OBTENER / TESTEAR / VER ----------

    def fetch_proxies_now(self):
        ptype = self.proxy_type.get()
        if ptype in ('socks4', 'socks5') and not SOCKS_AVAILABLE:
            MessageBox.showerror("PySocks faltante",
                                 "SOCKS4/SOCKS5 requiere PySocks:\n\npip install requests[socks]")
            return

        def fetch_thread():
            self.set_status(f"🌐 Consultando múltiples fuentes para {ptype.upper()}...")

            def status_cb(msg):
                self.set_status(msg)

            new = refresh_proxies(ptype, status_cb=status_cb)
            if new:
                self.set_status(f"✅ {len(new)} proxies {ptype.upper()} guardados")
                self.update_proxy_status_label()
                self.ui(MessageBox.showinfo, "Éxito",
                        f"Se obtuvieron {len(new)} proxies {ptype.upper()} de múltiples fuentes.")
            else:
                self.set_status("❌ No se obtuvieron proxies")
                self.ui(MessageBox.showwarning, "Sin resultados",
                        "Ninguna fuente devolvió proxies. Prueba a añadir APIs personalizadas.")
        threading.Thread(target=fetch_thread, daemon=True).start()

    def view_proxies_with_ping(self):
        """Ventana que testea los proxies del tipo elegido y muestra tabla con pings."""
        if not SOCKS_AVAILABLE:
            MessageBox.showinfo("PySocks no instalado",
                                "Los proxies SOCKS4/SOCKS5 no se podrán testear.\n"
                                "Instálalo con: pip install requests[socks]")

        win = ctk.CTkToplevel(self.master)
        win.title("Proxies con Ping")
        win.geometry("620x560")
        win.grab_set()
        win.configure(fg_color=BG_COLOR)

        top = ctk.CTkFrame(win, fg_color="transparent")
        top.pack(fill=ctk.X, padx=12, pady=10)

        ctk.CTkLabel(top, text="Tipo:", font=ctk.CTkFont(size=11)).pack(side=ctk.LEFT)
        type_var = ctk.StringVar(value=self.proxy_type.get())
        types = ["http", "socks4", "socks5"]
        if type_var.get() not in types:
            type_var.set(types[0])
        ctk.CTkOptionMenu(top, variable=type_var, values=types, width=100).pack(side=ctk.LEFT, padx=6)

        status_lbl = ctk.CTkLabel(top, text="", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED)
        status_lbl.pack(side=ctk.LEFT, padx=8)

        progress = ctk.CTkProgressBar(top, width=130)
        progress.pack(side=ctk.RIGHT, padx=4)
        progress.set(0)

        results_frame = ctk.CTkScrollableFrame(win, fg_color=CARD_BG, corner_radius=8)
        results_frame.pack(fill=ctk.BOTH, expand=True, padx=12, pady=(0, 8))

        info_lbl = ctk.CTkLabel(win, text="", font=ctk.CTkFont(size=11, weight="bold"))
        info_lbl.pack(fill=ctk.X, padx=12, pady=(0, 10))

        def populate(results):
            for w in results_frame.winfo_children():
                w.destroy()

            sorted_r = sorted(results.items(),
                              key=lambda x: (x[1] is None, x[1] if x[1] is not None else float('inf')))

            header = ctk.CTkFrame(results_frame, fg_color=CARD_BORDER, corner_radius=4)
            header.pack(fill=ctk.X, pady=(0, 2))
            ctk.CTkLabel(header, text="#", width=30, font=ctk.CTkFont(size=10, weight="bold")).pack(side=ctk.LEFT, padx=4)
            ctk.CTkLabel(header, text="Proxy", width=200, anchor="w",
                         font=ctk.CTkFont(size=10, weight="bold")).pack(side=ctk.LEFT)
            ctk.CTkLabel(header, text="Ping", width=80,
                         font=ctk.CTkFont(size=10, weight="bold")).pack(side=ctk.LEFT)
            ctk.CTkLabel(header, text="Estado", width=100, anchor="w",
                         font=ctk.CTkFont(size=10, weight="bold")).pack(side=ctk.LEFT)

            for i, (proxy, ping) in enumerate(sorted_r[:250], 1):
                row = ctk.CTkFrame(results_frame, fg_color="transparent", height=24)
                row.pack(fill=ctk.X, pady=0)
                ctk.CTkLabel(row, text=str(i), width=30, font=ctk.CTkFont(size=10),
                             text_color=TEXT_MUTED).pack(side=ctk.LEFT, padx=4)
                ctk.CTkLabel(row, text=proxy, width=200, anchor="w",
                             font=ctk.CTkFont(size=10)).pack(side=ctk.LEFT)
                if ping is None:
                    ctk.CTkLabel(row, text="—", width=80, text_color=ACCENT_RED,
                                 font=ctk.CTkFont(size=10)).pack(side=ctk.LEFT)
                    ctk.CTkLabel(row, text="✗ Falló", width=100, anchor="w",
                                 text_color=ACCENT_RED, font=ctk.CTkFont(size=10)).pack(side=ctk.LEFT)
                else:
                    color = ACCENT_GREEN if ping < 500 else (ACCENT_ORANGE if ping < 1500 else ACCENT_RED)
                    lbl = "✓ Rápido" if ping < 500 else ("✓ OK" if ping < 1500 else "✓ Lento")
                    ctk.CTkLabel(row, text=f"{ping:.0f} ms", width=80, text_color=color,
                                 font=ctk.CTkFont(size=10)).pack(side=ctk.LEFT)
                    ctk.CTkLabel(row, text=lbl, width=100, anchor="w", text_color=color,
                                 font=ctk.CTkFont(size=10)).pack(side=ctk.LEFT)

            if len(sorted_r) > 250:
                ctk.CTkLabel(results_frame, text=f"... y {len(sorted_r) - 250} más (no mostrados)",
                             text_color=TEXT_MUTED).pack(pady=4)

            valid = [(p, ping) for p, ping in sorted_r if ping is not None]
            if valid:
                best, best_ping = valid[0]
                info_lbl.configure(
                    text=f"🏆 Mejor proxy: {best}  ({best_ping:.0f} ms)   ·   "
                         f"Funcionales: {len(valid)}/{len(sorted_r)}",
                    text_color=ACCENT_GREEN)
            else:
                info_lbl.configure(text=f"❌ Ningún proxy respondió (0/{len(sorted_r)})",
                                   text_color=ACCENT_RED)

        def do_test(proxies, ptype):
            total = len(proxies)
            counter = [0]

            def progress_cb():
                counter[0] += 1
                self.ui(progress.set, counter[0] / total)
                self.ui(status_lbl.configure,
                        text=f"Testeando {counter[0]}/{total}...")

            def thread():
                self.ui(status_lbl.configure, text=f"Testeando {total} proxies {ptype.upper()}...")
                results = test_proxies_batch(proxies, ptype, progress_cb=progress_cb)
                _proxy_ping_cache[ptype] = results
                self.ui(populate, results)
                self.ui(progress.set, 1.0)
                self.ui(status_lbl.configure,
                        text=f"✅ Test completado ({len([v for v in results.values() if v is not None])}/{total} activos)")
                self.ui(self.update_proxy_status_label)

            threading.Thread(target=thread, daemon=True).start()

        def run_test():
            ptype = type_var.get()
            if ptype in ('socks4', 'socks5') and not SOCKS_AVAILABLE:
                status_lbl.configure(text="⚠️ PySocks no instalado", text_color=ACCENT_RED)
                return
            http_p, socks4_p, socks5_p = load_proxy_list()
            all_l = {'http': http_p, 'socks4': socks4_p, 'socks5': socks5_p}
            proxies = all_l.get(ptype, [])

            if not proxies:
                status_lbl.configure(text=f"Sin proxies {ptype.upper()}, descargando...")

                def fetch_and_test():
                    new = refresh_proxies(ptype)
                    if not new:
                        self.ui(status_lbl.configure, text="❌ No se obtuvieron proxies",
                                text_color=ACCENT_RED)
                        return
                    do_test(new, ptype)

                threading.Thread(target=fetch_and_test, daemon=True).start()
                return

            do_test(proxies, ptype)

        ctk.CTkButton(top, text="▶ Testear", command=run_test, width=90,
                      fg_color=ACCENT_GREEN).pack(side=ctk.LEFT, padx=6)
        ctk.CTkButton(top, text="Cerrar", command=win.destroy, width=80,
                      fg_color=CARD_BORDER).pack(side=ctk.RIGHT, padx=4)

        win.after(200, run_test)

    def manage_proxies(self):
        proxy_win = ctk.CTkToplevel(self.master)
        proxy_win.title("Gestor de Proxies")
        proxy_win.geometry("520x720")
        proxy_win.minsize(460, 500)
        proxy_win.grab_set()
        proxy_win.configure(fg_color=BG_COLOR)

        # Contenedor scrollable: garantiza ver las 3 secciones aunque la pantalla sea pequeña
        scroll = ctk.CTkScrollableFrame(proxy_win, fg_color="transparent", corner_radius=0)
        scroll.pack(fill=ctk.BOTH, expand=True, padx=6, pady=6)

        h_p, s4_p, s5_p = load_proxy_list()

        # --- HTTP ---
        ctk.CTkLabel(scroll, text=f"🌐 Proxies HTTP ({len(h_p)}):",
                     font=ctk.CTkFont(size=12, weight="bold"),
                     text_color=TEXT_MAIN).pack(anchor="w", padx=4, pady=(8, 0))
        http_txt = ctk.CTkTextbox(scroll, height=110)
        http_txt.pack(fill="x", padx=4, pady=4)
        http_txt.insert("1.0", "\n".join(h_p))

        # --- SOCKS4 ---
        ctk.CTkLabel(scroll, text=f"🧦 Proxies SOCKS4 ({len(s4_p)}):",
                     font=ctk.CTkFont(size=12, weight="bold"),
                     text_color=TEXT_MAIN).pack(anchor="w", padx=4, pady=(8, 0))
        s4_txt = ctk.CTkTextbox(scroll, height=110)
        s4_txt.pack(fill="x", padx=4, pady=4)
        s4_txt.insert("1.0", "\n".join(s4_p))

        # --- SOCKS5 ---
        ctk.CTkLabel(scroll, text=f"🧦 Proxies SOCKS5 ({len(s5_p)}):",
                     font=ctk.CTkFont(size=12, weight="bold"),
                     text_color=TEXT_MAIN).pack(anchor="w", padx=4, pady=(8, 0))
        s5_txt = ctk.CTkTextbox(scroll, height=110)
        s5_txt.pack(fill="x", padx=4, pady=4)
        s5_txt.insert("1.0", "\n".join(s5_p))

        if not SOCKS_AVAILABLE:
            ctk.CTkLabel(scroll,
                         text="⚠️ PySocks no instalado: SOCKS4/SOCKS5 no funcionarán.\n"
                              "   Instálalo con:  pip install requests[socks]",
                         font=ctk.CTkFont(size=10), text_color=ACCENT_ORANGE,
                         justify="left").pack(anchor="w", padx=4, pady=(6, 0))

        def save_and_close():
            save_proxy_list(
                [l.strip() for l in http_txt.get("1.0", "end-1c").split("\n") if l.strip()],
                [l.strip() for l in s4_txt.get("1.0", "end-1c").split("\n") if l.strip()],
                [l.strip() for l in s5_txt.get("1.0", "end-1c").split("\n") if l.strip()]
            )
            _proxy_ping_cache.clear()
            self.update_proxy_status_label()
            proxy_win.destroy()

        ctk.CTkButton(scroll, text="💾 Guardar Cambios", command=save_and_close,
                      fg_color=ACCENT_GREEN, height=36).pack(pady=12, fill=ctk.X, padx=4)

    def manage_custom_apis(self):
        api_win = ctk.CTkToplevel(self.master)
        api_win.title("APIs de Proxies Personalizadas")
        api_win.geometry("520x720")
        api_win.minsize(460, 500)
        api_win.grab_set()
        api_win.configure(fg_color=BG_COLOR)

        scroll = ctk.CTkScrollableFrame(api_win, fg_color="transparent", corner_radius=0)
        scroll.pack(fill=ctk.BOTH, expand=True, padx=6, pady=6)

        custom_apis = load_custom_apis()

        # --- HTTP ---
        ctk.CTkLabel(scroll, text="🌐 URLs de APIs HTTP (una por línea):",
                     font=ctk.CTkFont(size=12, weight="bold"),
                     text_color=TEXT_MAIN).pack(anchor="w", padx=4, pady=(8, 0))
        http_txt = ctk.CTkTextbox(scroll, height=110)
        http_txt.pack(fill="x", padx=4, pady=4)
        http_txt.insert("1.0", "\n".join(custom_apis.get('http', [])))

        # --- SOCKS4 ---
        ctk.CTkLabel(scroll, text="🧦 URLs de APIs SOCKS4:",
                     font=ctk.CTkFont(size=12, weight="bold"),
                     text_color=TEXT_MAIN).pack(anchor="w", padx=4, pady=(8, 0))
        s4_txt = ctk.CTkTextbox(scroll, height=110)
        s4_txt.pack(fill="x", padx=4, pady=4)
        s4_txt.insert("1.0", "\n".join(custom_apis.get('socks4', [])))

        # --- SOCKS5 ---
        ctk.CTkLabel(scroll, text="🧦 URLs de APIs SOCKS5:",
                     font=ctk.CTkFont(size=12, weight="bold"),
                     text_color=TEXT_MAIN).pack(anchor="w", padx=4, pady=(8, 0))
        s5_txt = ctk.CTkTextbox(scroll, height=110)
        s5_txt.pack(fill="x", padx=4, pady=4)
        s5_txt.insert("1.0", "\n".join(custom_apis.get('socks5', [])))

        ctk.CTkLabel(scroll,
                     text="💡 Las APIs personalizadas se combinan con las fuentes internas "
                          "(Proxyscrape, TheSpeedX, Monosans, Proxifly, iplocate, stormsia).",
                     font=ctk.CTkFont(size=10), text_color=TEXT_MUTED,
                     wraplength=460, justify="left").pack(anchor="w", padx=4, pady=(6, 0))

        if not SOCKS_AVAILABLE:
            ctk.CTkLabel(scroll,
                         text="⚠️ PySocks no instalado: las APIs SOCKS4/SOCKS5 no se podrán usar.\n"
                              "   Instálalo con:  pip install requests[socks]",
                         font=ctk.CTkFont(size=10), text_color=ACCENT_ORANGE,
                         justify="left").pack(anchor="w", padx=4, pady=(4, 0))

        def save_apis():
            save_custom_apis({
                'http':   [l.strip() for l in http_txt.get("1.0", "end-1c").split("\n") if l.strip()],
                'socks4': [l.strip() for l in s4_txt.get("1.0", "end-1c").split("\n") if l.strip()],
                'socks5': [l.strip() for l in s5_txt.get("1.0", "end-1c").split("\n") if l.strip()],
            })
            api_win.destroy()

        ctk.CTkButton(scroll, text="💾 Guardar APIs", command=save_apis,
                      fg_color=ACCENT_ORANGE, height=36).pack(pady=12, fill=ctk.X, padx=4)

    # ---------- DESCARGAS ----------

    def download_audio_only(self):
        a_fmt = self.audio_format.get()
        self.start_download(a_fmt=a_fmt if a_fmt != ORIGINAL else "mp3", v_fmt="none")

    def download_video_only(self):
        v_fmt = self.video_format.get()
        self.start_download(a_fmt="none", v_fmt=v_fmt if v_fmt != ORIGINAL else "mp4")

    def cancel_download(self):
        self.cancel_event.set()
        self.cancel_button.configure(state="disabled")
        self.status_label.configure(text="⏹ Cancelando... (se detiene al terminar el paso actual)")

    def ui(self, fn, *args, **kwargs):
        self.master.after(0, lambda: fn(*args, **kwargs))

    def set_status(self, text):
        self.ui(self.status_label.configure, text=text)

    def set_download_buttons(self, state):
        for btn in (self.download_button, self.audio_button, self.video_button):
            btn.configure(state=state)
        self.cancel_button.configure(state="normal" if state == "disabled" else "disabled")

    def start_download(self, a_fmt=None, v_fmt=None):
        urls = self.get_urls_from_textbox()
        if not urls:
            MessageBox.showwarning("Atención", "Por favor ingresa al menos una URL válida.")
            return

        out_dir = self.output_path.get()
        if not os.path.exists(out_dir):
            try:
                os.makedirs(out_dir, exist_ok=True)
            except Exception as e:
                MessageBox.showerror("Error", f"No se pudo crear el directorio de destino:\n{e}")
                return

        # Leer variables Tk en hilo principal
        v_res = self.video_resolution.get()
        v_fmt = v_fmt or self.video_format.get()
        a_fmt = a_fmt or self.audio_format.get()
        v_fmt, a_fmt = ("none" if f == ORIGINAL else f for f in (v_fmt, a_fmt))
        ffmpeg_path = self.ffmpeg_custom_path.get()
        use_cookies, cookie_method, browser = (self.use_cookies.get(),
                                               self.cookie_type.get(),
                                               self.selected_browser.get())
        use_proxy = self.use_proxy.get()
        proxy_type = self.proxy_type.get()
        proxy_selection = self.proxy_selection.get()
        embed_metadata = self.embed_metadata.get()

        # 🔒 Bloquear SOCKS sin PySocks
        if use_proxy and proxy_type in ('socks4', 'socks5') and not SOCKS_AVAILABLE:
            MessageBox.showerror(
                "PySocks requerido",
                f"Los proxies {proxy_type.upper()} requieren PySocks.\n\n"
                f"Instálalo con:\n    pip install requests[socks]"
            )
            self.set_download_buttons("normal")
            return

        # Resolver proxy ANTES de lanzar el hilo
        chosen_proxy = None
        if use_proxy:
            if proxy_selection == PROXY_SELECTION_BEST:
                self.set_status(f"🔍 Buscando el mejor proxy {proxy_type.upper()} (menor ping)...")
                chosen_proxy = get_best_proxy(proxy_type)
            else:
                chosen_proxy = get_random_proxy(proxy_type)

            if not chosen_proxy:
                MessageBox.showwarning(
                    "Sin proxies",
                    f"No hay proxies {proxy_type.upper()} disponibles.\n\n"
                    "Usa 'Obtener' o 'Ver con Ping' para descargar/testear.\n\n"
                    "Se descargará SIN proxy.")
                use_proxy = False

        self.cancel_event.clear()
        self.set_download_buttons("disabled")

        def download_thread():
            total = len(urls)
            failed = []
            done = 0

            proxy_ping_str = ""
            if chosen_proxy:
                p = get_cached_ping(proxy_type, chosen_proxy)
                if p:
                    proxy_ping_str = f" ({p:.0f} ms)"

            for idx, url in enumerate(urls, 1):
                if self.cancel_event.is_set():
                    break
                self.ui(self.queue_label.configure, text=f"Cola {idx}/{total}")
                self.partial_files, self.thumb_files = set(), set()
                self.set_status(f"Preparando: {url[:60]}")
                self.ui(self.progress_bar.set, 0)

                ydl_opts = {
                    'outtmpl': os.path.join(out_dir, '%(title)s.%(ext)s'),
                    'progress_hooks': [self.ydl_progress_hook],
                    'ignoreerrors': True,
                }

                if ffmpeg_path and os.path.exists(ffmpeg_path):
                    ydl_opts['ffmpeg_location'] = ffmpeg_path

                # Cookies
                if use_cookies:
                    if cookie_method == "archivo":
                        cookie_file = get_cookie_file_path()
                        if validate_cookie_file(cookie_file):
                            ydl_opts['cookiefile'] = cookie_file
                            self.set_status("🍪 Usando cookies desde archivo")
                        else:
                            self.set_status("⚠️ cookies.txt no válido")
                    elif cookie_method == "navegador":
                        if browser != "ninguno":
                            ydl_opts['cookiesfrombrowser'] = (browser,)
                            self.set_status(f"🔄 Usando cookies de {browser.title()}")
                        else:
                            self.set_status("⚠️ Sin navegador seleccionado")

                # Proxy
                if use_proxy and chosen_proxy:
                    ydl_opts['proxy'] = f"{proxy_type}://{chosen_proxy}"
                    self.set_status(f"🛡️ Usando proxy {proxy_type.upper()}: {chosen_proxy}{proxy_ping_str}")

                ydl_opts.update(build_media_opts(v_res, v_fmt, a_fmt, embed_metadata))

                try:
                    with YoutubeDL(ydl_opts) as ydl:
                        if embed_metadata:
                            ydl.add_post_processor(
                                MusicTagsPP(force=a_fmt != "none" and v_fmt == "none"),
                                when='pre_process')
                        if ydl.download([url]) != 0:
                            failed.append(url)
                        else:
                            done += 1
                except DownloadCancelled:
                    remove_partial_files(self.partial_files, self.thumb_files)
                    break
                except Exception as e:
                    print(f"Error descargando {url}: {e}")
                    failed.append(url)

            if self.cancel_event.is_set():
                summary = f"⏹ Cancelado: {done}/{total} descargas completadas."
                detail = summary
                show = MessageBox.showinfo
            elif failed:
                summary = f"⚠️ {done}/{total} descargas completadas, {len(failed)} con errores."
                detail = summary + "\n\nFallaron:\n" + "\n".join(u[:80] for u in failed)
                show = MessageBox.showwarning
            else:
                summary = "✅ Todas las descargas completadas con éxito."
                detail = summary
                show = MessageBox.showinfo

            self.set_status(summary)
            self.ui(self.queue_label.configure, text="")
            self.ui(self.progress_bar.set, 1.0 if not self.cancel_event.is_set() else 0)
            self.ui(self.set_download_buttons, "normal")
            send_notification("Multi Downloader Pro", summary)
            self.ui(show, "Finalizado", detail)

        threading.Thread(target=download_thread, daemon=True).start()

    def ydl_progress_hook(self, d):
        self.partial_files.update((d.get('tmpfilename'), d.get('filename')))
        self.thumb_files.update(
            t.get('filepath') for t in (d.get('info_dict') or {}).get('thumbnails') or [])
        if self.cancel_event.is_set():
            raise DownloadCancelled("Cancelado por el usuario")
        title = (d.get('info_dict') or {}).get('title') or ''
        title = title if len(title) <= 45 else title[:44] + "…"
        if d['status'] == 'downloading':
            total_bytes = d.get('total_bytes') or d.get('total_bytes_estimate') or 0
            downloaded = d.get('downloaded_bytes') or 0
            if total_bytes > 0:
                pct = downloaded / total_bytes
                self.ui(self.progress_bar.set, pct)
                speed = remove_terminal_sequences(d.get('_speed_str') or 'N/A').strip()
                eta = remove_terminal_sequences(d.get('_eta_str') or 'N/A').strip()
                self.set_status(f"⬇️ {title} — {int(pct*100)}% · {speed} · quedan {eta}")
        elif d['status'] == 'finished':
            self.set_status(f"⚙️ {title} — procesando (unir / convertir / metadatos)...")


if __name__ == "__main__":
    root = ctk.CTk()
    app = MultiDownloaderGUI(root)
    root.mainloop()
