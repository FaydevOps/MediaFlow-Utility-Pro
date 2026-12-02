import os
import re
import sys
import time
import json
import random
import shutil
import tempfile
import subprocess
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from yt_dlp import YoutubeDL

# --- LIBRERÍA RICH PARA INTERFAZ VISUAL ---
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Prompt, Confirm
from rich.progress import (
    Progress,
    TextColumn,
    BarColumn,
    DownloadColumn,
    TransferSpeedColumn,
    TimeRemainingColumn,
)

console = Console()

# Manejo seguro de PySocks (necesario para SOCKS4/SOCKS5 en requests y yt-dlp)
try:
    import socks  # noqa: F401
    SOCKS_AVAILABLE = True
except ImportError:
    SOCKS_AVAILABLE = False

# Caché en memoria de pings: {tipo_proxy: {proxy: ping_ms_o_None}}
_proxy_ping_cache = {}

PING_TEST_URL = "https://www.gstatic.com/generate_204"
PING_TIMEOUT = 4
PING_MAX_WORKERS = 40
MAX_PROXIES_TO_TEST = 150  # Evita esperas de varios minutos en Termux

_PROXY_REGEX = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})$")


def get_base_dir():
    return os.path.dirname(os.path.abspath(__file__))


def get_random_user_agent():
    user_agents = [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Linux; Android 13; SM-S901B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
    ]
    return random.choice(user_agents)


def is_valid_proxy(entry):
    match = _PROXY_REGEX.match(entry.strip())
    if not match:
        return False
    ip, port = match.group(1), int(match.group(2))
    if not (1 <= port <= 65535):
        return False
    return all(0 <= int(octet) <= 255 for octet in ip.split("."))


# --- FUENTES MÚLTIPLES DE PROXIES ---

def _fetch_proxyscrape_v4(proxy_type):
    try:
        params = {
            "request": "display_proxies",
            "protocol": proxy_type,
            "proxy_format": "ipport",
            "format": "text",
            "timeout": 10000,
        }
        r = requests.get(
            "https://api.proxyscrape.com/v4/free-proxy-list/get",
            params=params,
            headers={"User-Agent": get_random_user_agent()},
            timeout=12,
        )
        if r.status_code == 200:
            return [p.strip() for p in r.text.splitlines() if p.strip()]
    except Exception:
        pass
    return []


def _fetch_geonode(proxy_type):
    try:
        params = {
            "protocols": proxy_type,
            "limit": 300,
            "page": 1,
            "sort_by": "lastChecked",
            "sort_type": "desc",
        }
        r = requests.get(
            "https://proxylist.geonode.com/api/proxy-list",
            params=params,
            headers={"User-Agent": get_random_user_agent()},
            timeout=12,
        )
        if r.status_code == 200:
            return [
                f"{item['ip']}:{item['port']}"
                for item in r.json().get("data", [])
                if item.get("ip") and item.get("port")
            ]
    except Exception:
        pass
    return []


def _fetch_text_list(url):
    try:
        r = requests.get(url, headers={"User-Agent": get_random_user_agent()}, timeout=12)
        if r.status_code == 200:
            return [line.strip() for line in r.text.splitlines() if ":" in line]
    except Exception:
        pass
    return []


def _fetch_pubproxy(proxy_type):
    try:
        url = f"http://pubproxy.com/api/proxy?format=json&type={proxy_type}&limit=50"
        r = requests.get(url, headers={"User-Agent": get_random_user_agent()}, timeout=12)
        if r.status_code == 200:
            return [
                item["ipPort"]
                for item in r.json().get("data", [])
                if item.get("ipPort")
            ]
    except Exception:
        pass
    return []


def _fetch_proxyscan(proxy_type):
    try:
        url = f"https://www.proxyscan.io/api/proxy?type={proxy_type}&format=json&limit=100"
        r = requests.get(url, headers={"User-Agent": get_random_user_agent()}, timeout=12)
        if r.status_code == 200:
            return [
                f"{item['Ip']}:{item['Port']}"
                for item in r.json()
                if item.get("Ip") and item.get("Port")
            ]
    except Exception:
        pass
    return []


PROXY_SOURCES = [
    ("ProxyScrape v4", _fetch_proxyscrape_v4),
    ("GeoNode", _fetch_geonode),
    ("Proxifly", lambda pt: _fetch_text_list(f"https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/{pt}.txt")),
    ("TheSpeedX", lambda pt: _fetch_text_list(f"https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/{pt}.txt")),
    ("Monosans", lambda pt: _fetch_text_list(f"https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/{pt}.txt")),
    ("iplocate", lambda pt: _fetch_text_list(f"https://raw.githubusercontent.com/iplocate/free-proxy-list/main/protocols/{pt}.txt")),
    ("stormsia", lambda pt: _fetch_text_list(f"https://raw.githubusercontent.com/stormsia/proxy-list/main/{pt}.txt")),
    ("PubProxy", _fetch_pubproxy),
    ("Proxyscan", _fetch_proxyscan),
]


def fetch_all_proxies(proxy_type="http", max_workers=6):
    all_proxies = set()

    def _fetch_one(source):
        name, fetch_func = source
        try:
            proxies = [p for p in fetch_func(proxy_type) if is_valid_proxy(p)]
            console.print(f"[dim]  → {name}: {len(proxies)} proxies válidos[/dim]")
            return proxies
        except Exception as e:
            console.print(f"[dim red]  → {name}: error ({e})[/dim red]")
            return []

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(_fetch_one, src) for src in PROXY_SOURCES]
        for future in as_completed(futures):
            all_proxies.update(future.result())

    return list(all_proxies)


# --- PERSISTENCIA DE PROXIES, COOKIES Y CONFIG ---

def get_proxy_file_path():
    return os.path.join(get_base_dir(), "proxies.json")


def get_config_file_path():
    return os.path.join(get_base_dir(), "config.json")


def get_cookie_file_path():
    return os.path.join(get_base_dir(), "cookies.txt")


def validate_cookie_file(cookie_path):
    if not cookie_path or not os.path.isfile(cookie_path):
        return False
    try:
        with open(cookie_path, "r", encoding="utf-8", errors="ignore") as f:
            first_line = f.readline().strip()
            if not first_line.startswith("# Netscape HTTP Cookie File") and not first_line.startswith("# HTTP Cookie File"):
                return False
            for line in f:
                if line.strip() and not line.startswith("#") and len(line.split("\t")) >= 7:
                    return True
    except OSError:
        return False
    return False


def load_proxy_list():
    proxy_file = get_proxy_file_path()
    if os.path.exists(proxy_file):
        try:
            with open(proxy_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get("http", []), data.get("socks4", []), data.get("socks5", [])
        except Exception:
            pass
    return [], [], []


def save_proxy_list(http_proxies, socks4_proxies, socks5_proxies):
    try:
        with open(get_proxy_file_path(), "w", encoding="utf-8") as f:
            json.dump(
                {"http": http_proxies, "socks4": socks4_proxies, "socks5": socks5_proxies},
                f,
                indent=2,
            )
        return True
    except Exception:
        return False


def refresh_proxies(proxy_type="http"):
    console.print(f"[bold cyan]🌐 Consultando fuentes para proxies {proxy_type.upper()}...[/bold cyan]")
    new_proxies = fetch_all_proxies(proxy_type)

    if new_proxies:
        console.print(f"[bold green]✅ Total únicos válidos: {len(new_proxies)}[/bold green]")
        http_p, socks4_p, socks5_p = load_proxy_list()
        if proxy_type == "http":
            save_proxy_list(new_proxies, socks4_p, socks5_p)
        elif proxy_type == "socks4":
            save_proxy_list(http_p, new_proxies, socks5_p)
        else:
            save_proxy_list(http_p, socks4_p, new_proxies)
        _proxy_ping_cache.pop(proxy_type, None)
    else:
        console.print("[bold red]❌ No se obtuvieron proxies de ninguna fuente.[/bold red]")

    return new_proxies


def get_random_proxy(proxy_type="http"):
    http_p, socks4_p, socks5_p = load_proxy_list()
    proxies = {"http": http_p, "socks4": socks4_p, "socks5": socks5_p}.get(proxy_type, [])
    if not proxies:
        proxies = refresh_proxies(proxy_type)
    return random.choice(proxies) if proxies else None


# --- PING / LATENCIA ---

def test_proxy_ping(proxy, proxy_type="http", timeout=PING_TIMEOUT):
    if proxy_type in ("socks4", "socks5") and not SOCKS_AVAILABLE:
        return None
    proxy_url = f"{proxy_type}://{proxy}"
    proxies = {"http": proxy_url, "https": proxy_url}
    try:
        with requests.Session() as session:
            start = time.monotonic()
            r = session.get(
                PING_TEST_URL,
                proxies=proxies,
                timeout=timeout,
                headers={"User-Agent": get_random_user_agent()},
                allow_redirects=False,
            )
            elapsed = (time.monotonic() - start) * 1000.0
            if r.status_code in (200, 204, 301, 302):
                return elapsed
    except Exception:
        return None
    return None


def test_proxies_batch(proxies, proxy_type="http", max_workers=PING_MAX_WORKERS,
                       timeout=PING_TIMEOUT, progress=None, task_id=None):
    results = {}
    if not proxies:
        return results

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_proxy = {
            executor.submit(test_proxy_ping, p, proxy_type, timeout): p
            for p in proxies
        }
        for future in as_completed(future_to_proxy):
            proxy = future_to_proxy[future]
            try:
                results[proxy] = future.result()
            except Exception:
                results[proxy] = None
            if progress is not None and task_id is not None:
                progress.update(task_id, advance=1)
    return results


def _sample_proxies(proxies, limit=MAX_PROXIES_TO_TEST):
    if len(proxies) <= limit:
        return proxies
    return random.sample(proxies, limit)


def get_best_proxy(proxy_type="http", force_test=False):
    http_p, socks4_p, socks5_p = load_proxy_list()
    proxies = {"http": http_p, "socks4": socks4_p, "socks5": socks5_p}.get(proxy_type, [])

    if not proxies:
        proxies = refresh_proxies(proxy_type)
    if not proxies:
        return None

    cache = _proxy_ping_cache.get(proxy_type, {})
    if not force_test:
        cached_valid = {p: ping for p, ping in cache.items() if p in proxies and ping is not None}
        if cached_valid:
            return min(cached_valid, key=cached_valid.get)

    sample = _sample_proxies(proxies)
    console.print(f"[cyan]🔍 Testeando {len(sample)} de {len(proxies)} proxies {proxy_type.upper()}...[/cyan]")

    with Progress(
        TextColumn("[bold blue]{task.description}"),
        BarColumn(bar_width=None, style="black", complete_style="cyan"),
        "[progress.percentage]{task.percentage:>3.0f}%",
        console=console,
        transient=True,
    ) as progress:
        task_id = progress.add_task(f"Probando {proxy_type.upper()}...", total=len(sample))
        results = test_proxies_batch(sample, proxy_type, progress=progress, task_id=task_id)

    _proxy_ping_cache[proxy_type] = results
    valid = {p: ping for p, ping in results.items() if ping is not None}
    return min(valid, key=valid.get) if valid else None


def get_cached_ping(proxy_type, proxy):
    return _proxy_ping_cache.get(proxy_type, {}).get(proxy)


def safe_move_file(src, dst):
    """Mueve archivos evitando PermissionError en almacenamiento compartido de Android."""
    try:
        shutil.move(src, dst)
    except PermissionError:
        shutil.copyfile(src, dst)
        os.remove(src)


def scan_android_media(filepath):
    """Notifica a la galería de Android si termux-api está instalado."""
    if shutil.which("termux-media-scan"):
        try:
            subprocess.run(
                ["termux-media-scan", filepath],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        except Exception:
            pass


# --- CLASE PRINCIPAL ---

class DownloaderCLI:
    def __init__(self):
        self.url = ""
        self.video_resolution = "720p"
        self.video_format = "mp4"
        self.audio_format = "mp3"
        self.embed_metadata = True
        self.allow_playlist = False
        self.use_cookies = False
        self.cookie_path = get_cookie_file_path()

        termux_storage = os.path.expanduser("~/storage/downloads")
        self.output_path = termux_storage if os.path.exists(termux_storage) else os.path.expanduser("~")

        self.use_proxy = False
        self.proxy_type = "http"
        self.proxy_selection = "best"
        self.has_ffmpeg = shutil.which("ffmpeg") is not None

        self.load_config()

    def load_config(self):
        cfg_file = get_config_file_path()
        if not os.path.exists(cfg_file):
            return
        try:
            with open(cfg_file, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            self.video_resolution = cfg.get("video_resolution", self.video_resolution)
            self.video_format = cfg.get("video_format", self.video_format)
            self.audio_format = cfg.get("audio_format", self.audio_format)
            self.embed_metadata = cfg.get("embed_metadata", self.embed_metadata)
            self.allow_playlist = cfg.get("allow_playlist", self.allow_playlist)
            self.use_cookies = cfg.get("use_cookies", self.use_cookies)
            self.cookie_path = cfg.get("cookie_path", self.cookie_path)
            self.use_proxy = cfg.get("use_proxy", self.use_proxy)
            self.proxy_type = cfg.get("proxy_type", self.proxy_type)
            self.proxy_selection = cfg.get("proxy_selection", self.proxy_selection)
            saved_out = cfg.get("output_path")
            if saved_out and os.path.isdir(saved_out):
                self.output_path = saved_out
        except Exception:
            pass

    def save_config(self):
        cfg = {
            "video_resolution": self.video_resolution,
            "video_format": self.video_format,
            "audio_format": self.audio_format,
            "embed_metadata": self.embed_metadata,
            "allow_playlist": self.allow_playlist,
            "use_cookies": self.use_cookies,
            "cookie_path": self.cookie_path,
            "output_path": self.output_path,
            "use_proxy": self.use_proxy,
            "proxy_type": self.proxy_type,
            "proxy_selection": self.proxy_selection,
        }
        try:
            with open(get_config_file_path(), "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2)
        except Exception:
            pass

    def print_header(self):
        ffmpeg_badge = "[green]FFmpeg OK[/green]" if self.has_ffmpeg else "[yellow]Sin FFmpeg (pkg install ffmpeg)[/yellow]"
        banner = (
            "[bold cyan]⚡ TERMUX MULTI-DOWNLOADER PRO ⚡[/bold cyan]\n"
            f"[dim]Multi-Proxy · Menor Ping · Cookies · {ffmpeg_badge}[/dim]"
        )
        console.print(Panel(banner, border_style="cyan", expand=False))

    def _proxy_display(self):
        if not self.use_proxy:
            return "[bold red]NO[/bold red]"
        mode = "Menor Ping" if self.proxy_selection == "best" else "Aleatorio"
        cache = _proxy_ping_cache.get(self.proxy_type, {})
        valid = {p: ping for p, ping in cache.items() if ping is not None}
        if self.proxy_selection == "best" and valid:
            best = min(valid, key=valid.get)
            return f"[bold green]SÍ ({self.proxy_type.upper()} · {mode})[/bold green]\n[dim]Mejor: {best} ({valid[best]:.0f} ms)[/dim]"
        return f"[bold green]SÍ ({self.proxy_type.upper()} · {mode})[/bold green]\n[dim]Sin testear todavía[/dim]"

    def _cookie_display(self):
        if not self.use_cookies:
            return "[dim]Desactivadas[/dim]"
        if validate_cookie_file(self.cookie_path):
            return f"[bold green]Activas[/bold green] [dim]({os.path.basename(self.cookie_path)})[/dim]"
        return "[bold red]Activas (archivo inválido o no encontrado)[/bold red]"

    def render_dashboard(self):
        console.clear()
        self.print_header()

        table = Table(title="📌 Configuración Actual", show_header=True, header_style="bold magenta")
        table.add_column("Parámetro", style="bold white", width=20)
        table.add_column("Valor", style="yellow")

        url_display = self.url if len(self.url) <= 45 else f"{self.url[:42]}..."
        extra = []
        if self.embed_metadata:
            extra.append("Metadatos")
        if self.allow_playlist:
            extra.append("Playlists")

        table.add_row("🔗 URL", url_display or "[dim]No ingresada[/dim]")
        table.add_row("📁 Carpeta", self.output_path)
        table.add_row("🎬 Video / Audio", f"{self.video_resolution} ({self.video_format.upper()}) | {self.audio_format.upper()}")
        table.add_row("⚙️ Extras", ", ".join(extra) if extra else "[dim]Ninguno[/dim]")
        table.add_row("🍪 Cookies", self._cookie_display())
        table.add_row("🛡️ Proxy", self._proxy_display())
        console.print(table)

        menu_table = Table(show_header=False, box=None)
        menu_table.add_column("Opción", style="bold cyan")
        menu_table.add_column("Descripción", style="bold white")

        menu_table.add_row("[1]", "Modificar URL")
        menu_table.add_row("[2]", "Cambiar Carpeta Destino")
        menu_table.add_row("[3]", "Configurar Calidad, Formatos y Extras")
        menu_table.add_row("[4]", "Ajustes de Proxy")
        menu_table.add_row("[5]", "[bold magenta]📊  Ver Lista de Proxies con Ping[/bold magenta]")
        menu_table.add_row("[6]", "🍪  Configurar Cookies (cookies.txt)")
        menu_table.add_row("-----------------", "-----------------")
        menu_table.add_row("[D]", "[bold green]⬇️  Descargar Video + Audio[/bold green]")
        menu_table.add_row("[A]", "[bold blue]🔊  Descargar Solo Audio[/bold blue]")
        menu_table.add_row("[V]", "[bold purple]🎥  Descargar Solo Video[/bold purple]")
        menu_table.add_row("[Q]", "[bold red]❌  Salir[/bold red]")

        console.print(Panel(menu_table, title="[bold yellow]Opciones[/bold yellow]", border_style="yellow"))

    def handle_menu_choice(self, choice):
        choice = choice.upper().strip()

        if choice == "1":
            self.url = Prompt.ask("[bold cyan]Ingresa la URL[/bold cyan]", default=self.url).strip()
        elif choice == "2":
            new_path = Prompt.ask("[bold cyan]Ruta de destino[/bold cyan]", default=self.output_path)
            expanded = os.path.expanduser(new_path)
            if os.path.isdir(expanded):
                self.output_path = expanded
                self.save_config()
            else:
                console.print("[bold red]❌ La ruta no existe. Ejecuta 'termux-setup-storage' si usas la SD.[/bold red]")
                time.sleep(2)
        elif choice == "3":
            self.configure_formats()
        elif choice == "4":
            self.manage_proxies()
        elif choice == "5":
            self.show_proxies_with_ping()
        elif choice == "6":
            self.configure_cookies()
        elif choice == "D":
            self.start_download(audio_only=False, video_only=False)
        elif choice == "A":
            self.start_download(audio_only=True, video_only=False)
        elif choice == "V":
            self.start_download(audio_only=False, video_only=True)
        elif choice == "Q":
            self.save_config()
            console.print("[bold yellow]👋 ¡Hasta luego![/bold yellow]")
            sys.exit(0)

    def configure_formats(self):
        console.clear()
        self.print_header()
        console.print("[bold yellow]--- CONFIGURACIÓN DE FORMATOS ---[/bold yellow]\n")

        self.video_resolution = Prompt.ask(
            "Resolución de video",
            choices=["2160p", "1440p", "1080p", "720p", "480p", "360p", "mejor"],
            default=self.video_resolution,
        )
        self.video_format = Prompt.ask(
            "Formato de video",
            choices=["mp4", "mkv", "webm"],
            default=self.video_format,
        )
        self.audio_format = Prompt.ask(
            "Formato de audio",
            choices=["mp3", "m4a", "wav"],
            default=self.audio_format,
        )
        self.embed_metadata = Confirm.ask("¿Incrustar metadatos y carátula?", default=self.embed_metadata)
        self.allow_playlist = Confirm.ask("¿Permitir descarga de playlists completas?", default=self.allow_playlist)
        self.save_config()

    def configure_cookies(self):
        console.clear()
        self.print_header()
        console.print("[bold yellow]--- CONFIGURACIÓN DE COOKIES ---[/bold yellow]\n")
        self.use_cookies = Confirm.ask("¿Usar archivo cookies.txt (formato Netscape)?", default=self.use_cookies)
        if self.use_cookies:
            new_path = Prompt.ask("Ruta del archivo cookies.txt", default=self.cookie_path)
            self.cookie_path = os.path.expanduser(new_path.strip())
            if validate_cookie_file(self.cookie_path):
                console.print("[bold green]✅ Archivo cookies.txt válido.[/bold green]")
            else:
                console.print("[bold red]⚠️ No existe o no tiene formato Netscape válido.[/bold red]")
            Prompt.ask("\nPresiona [enter] para continuar")
        self.save_config()

    def manage_proxies(self):
        console.clear()
        self.print_header()

        self.use_proxy = Confirm.ask("¿Activar uso de proxies?", default=self.use_proxy)
        if self.use_proxy:
            if not SOCKS_AVAILABLE:
                console.print("[yellow]⚠️ PySocks no instalado: solo HTTP disponible.[/yellow]")
                console.print("[dim]Instálalo con: pip install 'requests[socks]'[/dim]\n")

            proxy_choices = ["http", "socks4", "socks5"] if SOCKS_AVAILABLE else ["http"]
            self.proxy_type = Prompt.ask(
                "Tipo de proxy",
                choices=proxy_choices,
                default=self.proxy_type if self.proxy_type in proxy_choices else proxy_choices[0],
            )
            self.proxy_selection = Prompt.ask(
                "Modo de selección",
                choices=["best", "random"],
                default=self.proxy_selection,
            )

            if Confirm.ask("¿Descargar una lista nueva de proxies ahora?", default=False):
                refresh_proxies(self.proxy_type)
                Prompt.ask("\nPresiona [enter] para continuar")
        self.save_config()

    def show_proxies_with_ping(self):
        console.clear()
        self.print_header()

        if not SOCKS_AVAILABLE:
            console.print("[yellow]⚠️ PySocks no instalado: los tests SOCKS4/SOCKS5 se omitirán.[/yellow]\n")

        proxy_type = Prompt.ask(
            "Tipo de proxy a testear",
            choices=["http", "socks4", "socks5", "todos"],
            default=self.proxy_type,
        )
        types_to_test = ["http", "socks4", "socks5"] if proxy_type == "todos" else [proxy_type]

        http_p, socks4_p, socks5_p = load_proxy_list()
        all_lists = {"http": http_p, "socks4": socks4_p, "socks5": socks5_p}

        for ptype in types_to_test:
            if ptype in ("socks4", "socks5") and not SOCKS_AVAILABLE:
                console.print(f"[yellow]Saltando {ptype.upper()} (PySocks no instalado)[/yellow]")
                continue

            proxies = all_lists.get(ptype, [])
            if not proxies:
                console.print(f"[yellow]No hay proxies {ptype.upper()} guardados. Descargando...[/yellow]")
                proxies = refresh_proxies(ptype)

            if not proxies:
                console.print(f"[red]No se pudieron obtener proxies {ptype.upper()}[/red]")
                continue

            sample = _sample_proxies(proxies)
            console.print(f"\n[bold cyan]🔍 Testeando {len(sample)} de {len(proxies)} proxies {ptype.upper()}...[/bold cyan]")

            with Progress(
                TextColumn("[bold blue]{task.description}"),
                BarColumn(bar_width=None, style="black", complete_style="cyan"),
                "[progress.percentage]{task.percentage:>3.0f}%",
                console=console,
                transient=True,
            ) as progress:
                task_id = progress.add_task(f"Testeando {ptype.upper()}...", total=len(sample))
                results = test_proxies_batch(sample, ptype, progress=progress, task_id=task_id)

            _proxy_ping_cache[ptype] = results

            sorted_results = sorted(
                results.items(),
                key=lambda x: (x[1] is None, x[1] if x[1] is not None else float("inf")),
            )

            table = Table(title=f"Proxies {ptype.upper()} (top 50 por ping)", show_header=True, header_style="bold magenta")
            table.add_column("#", style="dim", width=4)
            table.add_column("Proxy", style="white")
            table.add_column("Ping (ms)", justify="right")
            table.add_column("Estado", justify="center")

            for i, (proxy, ping) in enumerate(sorted_results[:50], 1):
                if ping is None:
                    table.add_row(str(i), proxy, "-", "[red]✗ Fallido[/red]")
                else:
                    if ping < 500:
                        color, label = "green", "✓ Rápido"
                    elif ping < 1500:
                        color, label = "yellow", "✓ OK"
                    else:
                        color, label = "red", "✓ Lento"
                    table.add_row(str(i), proxy, f"[{color}]{ping:.0f}[/{color}]", f"[{color}]{label}[/{color}]")

            console.print(table)

            valid = [(p, ping) for p, ping in sorted_results if ping is not None]
            if valid:
                best, best_ping = valid[0]
                console.print(f"[bold green]🏆 Mejor {ptype.upper()}: {best} ({best_ping:.0f} ms) · Activos: {len(valid)}/{len(sample)}[/bold green]")
            else:
                console.print(f"[bold red]❌ Ningún proxy {ptype.upper()} respondió.[/bold red]")

        Prompt.ask("\nPresiona [enter] para volver al menú")

    def start_download(self, audio_only, video_only):
        if not self.url:
            console.print("[bold red]❌ Por favor ingresa una URL primero.[/bold red]")
            time.sleep(1.5)
            return

        console.clear()
        self.print_header()

        temp_dir = tempfile.mkdtemp(prefix="ytdlp_")
        try:
            final_output_path = os.path.abspath(self.output_path)
            os.makedirs(final_output_path, exist_ok=True)

            ydl_opts = {
                "outtmpl": os.path.join(temp_dir, "%(title)s.%(ext)s"),
                "noplaylist": not self.allow_playlist,
                "socket_timeout": 30,
                "retries": 5,
                "fragment_retries": 5,
                "quiet": True,
                "no_warnings": True,
                "http_headers": {"User-Agent": get_random_user_agent()},
            }

            if self.use_cookies:
                if validate_cookie_file(self.cookie_path):
                    ydl_opts["cookiefile"] = self.cookie_path
                    console.print(f"[cyan]🍪 Usando cookies: {os.path.basename(self.cookie_path)}[/cyan]")
                else:
                    console.print("[yellow]⚠️ cookies.txt inválido o no encontrado; continuando sin cookies.[/yellow]")

            if self.use_proxy:
                proxy = get_best_proxy(self.proxy_type) if self.proxy_selection == "best" else get_random_proxy(self.proxy_type)
                if proxy:
                    ping = get_cached_ping(self.proxy_type, proxy)
                    ping_str = f" [dim]({ping:.0f} ms)[/dim]" if ping else ""
                    ydl_opts["proxy"] = f"{self.proxy_type}://{proxy}"
                    console.print(f"[cyan]🛡️ Proxy {self.proxy_type.upper()}: {proxy}{ping_str}[/cyan]")
                else:
                    console.print("[yellow]⚠️ No se encontró proxy funcional, continuando sin proxy...[/yellow]")

            postprocessors = []
            fmt_res = self.video_resolution.replace("p", "")

            if audio_only:
                ydl_opts["format"] = "bestaudio/best"
                if self.has_ffmpeg:
                    postprocessors.append({
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": self.audio_format,
                        "preferredquality": "192",
                    })
                else:
                    console.print("[yellow]⚠️ Sin FFmpeg: se descargará el audio en su formato original.[/yellow]")
            elif video_only:
                ydl_opts["format"] = f"bestvideo[height<={fmt_res}]/bestvideo" if fmt_res.isdigit() else "bestvideo"
                if self.has_ffmpeg:
                    postprocessors.append({"key": "FFmpegVideoRemuxer", "preferedformat": self.video_format})
            else:
                if self.has_ffmpeg:
                    if fmt_res.isdigit():
                        ydl_opts["format"] = f"bestvideo[height<={fmt_res}]+bestaudio/best[height<={fmt_res}]/best"
                    else:
                        ydl_opts["format"] = "bestvideo+bestaudio/best"
                    ydl_opts["merge_output_format"] = self.video_format
                else:
                    ydl_opts["format"] = f"best[height<={fmt_res}]/best" if fmt_res.isdigit() else "best"
                    console.print("[yellow]⚠️ Sin FFmpeg: usando formato combinado disponible.[/yellow]")

            if self.embed_metadata and self.has_ffmpeg:
                postprocessors.append({"key": "FFmpegMetadata", "add_metadata": True})
                if (audio_only and self.audio_format in ("mp3", "m4a")) or (not audio_only and self.video_format in ("mp4", "mkv")):
                    ydl_opts["writethumbnail"] = True
                    postprocessors.append({"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"})
                    postprocessors.append({"key": "EmbedThumbnail"})

            if postprocessors:
                ydl_opts["postprocessors"] = postprocessors

            console.print("[bold yellow]⏳ Obteniendo información... (Ctrl+C para cancelar)[/bold yellow]")

            with Progress(
                TextColumn("[bold blue]{task.description}"),
                BarColumn(bar_width=None, style="black", complete_style="green"),
                "[progress.percentage]{task.percentage:>3.0f}%",
                "•",
                DownloadColumn(),
                "•",
                TransferSpeedColumn(),
                "•",
                TimeRemainingColumn(),
                console=console,
            ) as progress:
                task_id = progress.add_task("Iniciando...", total=None)
                current_file = {"name": None}

                def custom_hook(d):
                    fname = d.get("filename")
                    title = (d.get("info_dict") or {}).get("title") or "Descargando"
                    short_title = title if len(title) <= 28 else title[:27] + "…"

                    if fname and fname != current_file["name"]:
                        current_file["name"] = fname
                        progress.reset(task_id, description=f"[bold blue]{short_title}", total=None, completed=0)

                    if d["status"] == "downloading":
                        total = d.get("total_bytes") or d.get("total_bytes_estimate")
                        downloaded = d.get("downloaded_bytes") or 0
                        progress.update(
                            task_id,
                            total=total if total and total > 0 else None,
                            completed=downloaded,
                            description=f"[bold blue]{short_title}",
                        )
                    elif d["status"] == "finished":
                        total = d.get("total_bytes") or d.get("downloaded_bytes") or 1
                        progress.update(
                            task_id,
                            total=total,
                            completed=total,
                            description="[bold green]Procesando archivo...",
                        )

                ydl_opts["progress_hooks"] = [custom_hook]

                with YoutubeDL(ydl_opts) as ydl:
                    ydl.download([self.url])

            moved_files = []
            for filename in os.listdir(temp_dir):
                source_path = os.path.join(temp_dir, filename)
                if os.path.isfile(source_path) and not filename.endswith((".part", ".ytdl", ".jpg", ".webp")):
                    destination_path = os.path.join(final_output_path, filename)
                    safe_move_file(source_path, destination_path)
                    scan_android_media(destination_path)
                    moved_files.append(filename)

            if moved_files:
                console.print(f"\n[bold green]🎉 ¡Descarga completada ({len(moved_files)} archivo(s))![/bold green]")
                console.print(f"[bold cyan]📁 Guardado en: {final_output_path}[/bold cyan]\n")
            else:
                console.print("\n[bold yellow]⚠️ No se generó ningún archivo final.[/bold yellow]\n")

        except KeyboardInterrupt:
            console.print("\n[bold yellow]⏹ Descarga cancelada por el usuario.[/bold yellow]\n")
        except Exception as e:
            console.print(f"\n[bold red]❌ Error durante la descarga: {e}[/bold red]\n")
            if self.use_proxy:
                console.print("[yellow]💡 Sugerencia: re-testea proxies (opción 5) o desactiva el proxy.[/yellow]\n")
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
            Prompt.ask("Presiona [enter] para volver al menú")

    def run(self):
        while True:
            self.render_dashboard()
            choice = Prompt.ask("\n[bold cyan]Selecciona una opción[/bold cyan]")
            self.handle_menu_choice(choice)


if __name__ == "__main__":
    try:
        app = DownloaderCLI()
        app.run()
    except KeyboardInterrupt:
        console.print("\n[bold yellow]👋 ¡Hasta luego![/bold yellow]")
        sys.exit(0)
