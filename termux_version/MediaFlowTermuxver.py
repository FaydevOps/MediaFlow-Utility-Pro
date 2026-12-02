import os
import sys
import time
import json
import random
import shutil
import tempfile
import requests
import urllib.request
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from yt_dlp import YoutubeDL

# --- LIBRERÍA RICH PARA INTERFAZ VISUAL ---
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Prompt, Confirm
from rich.progress import Progress, TextColumn, BarColumn, DownloadColumn, TransferSpeedColumn, TimeRemainingColumn
from rich import print as rprint

console = Console()

# Manejo seguro de browser_cookie3
try:
    import browser_cookie3
    COOKIES_AVAILABLE = True
except ImportError:
    COOKIES_AVAILABLE = False

# Manejo seguro de PySocks (necesario para SOCKS4/SOCKS5 en requests y yt-dlp)
try:
    import socks  # noqa: F401
    SOCKS_AVAILABLE = True
except ImportError:
    SOCKS_AVAILABLE = False

# Caché en memoria de pings: {tipo_proxy: {proxy: ping_ms_o_None}}
_proxy_ping_cache = {}

PING_TEST_URL = "https://www.gstatic.com/generate_204"
PING_TIMEOUT = 5
PING_MAX_WORKERS = 25

# --- DEFINICIÓN DE FUENTES MÚLTIPLES DE PROXIES ---
# Cada fuente es un dict con: nombre, tipo de retorno ('txt' o 'json'), y una función fetch.
# La función fetch recibe (proxy_type) y debe devolver una lista de strings "ip:port".

def _fetch_proxyscrape_v4(proxy_type):
    """ProxyScrape v4: text o JSON con metadatos."""
    try:
        params = {
            'request': 'display_proxies',
            'protocol': proxy_type,  # http | socks4 | socks5
            'proxy_format': 'ipport',
            'format': 'text',
            'timeout': 10000,
        }
        url = "https://api.proxyscrape.com/v4/free-proxy-list/get"
        headers = {'User-Agent': get_random_user_agent()}
        r = requests.get(url, params=params, headers=headers, timeout=15)
        if r.status_code == 200:
            lines = [p.strip() for p in r.text.splitlines() if p.strip()]
            return lines
    except Exception:
        pass
    return []

def _fetch_geonode(proxy_type):
    """GeoNode API: JSON paginado."""
    try:
        url = "https://proxylist.geonode.com/api/proxy-list"
        params = {
            'protocols': proxy_type,
            'limit': 500,
            'page': 1,
            'sort_by': 'lastChecked',
            'sort_type': 'desc',
        }
        r = requests.get(url, params=params, timeout=15,
                         headers={'User-Agent': get_random_user_agent()})
        if r.status_code == 200:
            data = r.json()
            proxies = []
            for item in data.get('data', []):
                ip = item.get('ip')
                port = item.get('port')
                if ip and port:
                    proxies.append(f"{ip}:{port}")
            return proxies
    except Exception:
        pass
    return []

def _fetch_proxifly(proxy_type):
    """Proxifly: lista cruda en GitHub (texto plano)."""
    try:
        # Proxifly usa rutas separadas por protocolo
        url = f"https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/{proxy_type}.txt"
        r = requests.get(url, timeout=15)
        if r.status_code == 200:
            return [line.strip() for line in r.text.splitlines()
                    if line.strip() and ':' in line]
    except Exception:
        pass
    return []

def _fetch_thespeedx(proxy_type):
    """TheSpeedX: listas en GitHub (texto plano)."""
    try:
        url = f"https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/{proxy_type}.txt"
        r = requests.get(url, timeout=15)
        if r.status_code == 200:
            return [line.strip() for line in r.text.splitlines()
                    if line.strip() and ':' in line]
    except Exception:
        pass
    return []

def _fetch_monosans(proxy_type):
    """Monosans: listas en GitHub (texto plano)."""
    try:
        url = f"https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/{proxy_type}.txt"
        r = requests.get(url, timeout=15)
        if r.status_code == 200:
            return [line.strip() for line in r.text.splitlines()
                    if line.strip() and ':' in line]
    except Exception:
        pass
    return []

def _fetch_iplocate(proxy_type):
    """iplocate/free-proxy-list: listas en GitHub (texto plano)."""
    try:
        url = f"https://raw.githubusercontent.com/iplocate/free-proxy-list/main/protocols/{proxy_type}.txt"
        r = requests.get(url, timeout=15)
        if r.status_code == 200:
            return [line.strip() for line in r.text.splitlines()
                    if line.strip() and ':' in line]
    except Exception:
        pass
    return []

def _fetch_stormsia(proxy_type):
    """stormsia/proxy-list: listas en GitHub (texto plano)."""
    try:
        url = f"https://raw.githubusercontent.com/stormsia/proxy-list/main/{proxy_type}.txt"
        r = requests.get(url, timeout=15)
        if r.status_code == 200:
            return [line.strip() for line in r.text.splitlines()
                    if line.strip() and ':' in line]
    except Exception:
        pass
    return []

def _fetch_pubproxy(proxy_type):
    """PubProxy: devuelve JSON con un proxy por llamada."""
    try:
        url = f"http://pubproxy.com/api/proxy?format=json&type={proxy_type}&limit=50"
        r = requests.get(url, timeout=15,
                         headers={'User-Agent': get_random_user_agent()})
        if r.status_code == 200:
            data = r.json()
            proxies = []
            for item in data.get('data', []):
                ipport = item.get('ipPort')
                if ipport:
                    proxies.append(ipport)
            return proxies
    except Exception:
        pass
    return []

def _fetch_proxyscan(proxy_type):
    """Proxyscan.io: JSON con lista de proxies."""
    try:
        url = f"https://www.proxyscan.io/api/proxy?type={proxy_type}&format=json&limit=100"
        r = requests.get(url, timeout=15,
                         headers={'User-Agent': get_random_user_agent()})
        if r.status_code == 200:
            data = r.json()
            proxies = []
            for item in data:
                ip = item.get('Ip')
                port = item.get('Port')
                if ip and port:
                    proxies.append(f"{ip}:{port}")
            return proxies
    except Exception:
        pass
    return []

# Lista de fuentes disponibles. Puedes comentar/descomentar según necesites.
PROXY_SOURCES = [
    ("ProxyScrape v4", _fetch_proxyscrape_v4),
    ("GeoNode", _fetch_geonode),
    ("Proxifly", _fetch_proxifly),
    ("TheSpeedX", _fetch_thespeedx),
    ("Monosans", _fetch_monosans),
    ("iplocate", _fetch_iplocate),
    ("stormsia", _fetch_stormsia),
    ("PubProxy", _fetch_pubproxy),
    ("Proxyscan", _fetch_proxyscan),
]

def fetch_all_proxies(proxy_type='http', max_workers=5):
    """
    Consulta todas las fuentes en paralelo y devuelve una lista deduplicada
    de proxies 'ip:port' para el tipo indicado.
    """
    all_proxies = set()

    def _fetch_one(source):
        name, fetch_func = source
        try:
            proxies = fetch_func(proxy_type)
            if proxies:
                console.print(f"[dim]  → {name}: {len(proxies)} proxies[/dim]")
            else:
                console.print(f"[dim]  → {name}: 0 proxies[/dim]")
            return proxies
        except Exception as e:
            console.print(f"[dim red]  → {name}: error ({e})[/dim red]")
            return []

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_source = {
            executor.submit(_fetch_one, source): source
            for source in PROXY_SOURCES
        }
        for future in as_completed(future_to_source):
            proxies = future.result()
            all_proxies.update(proxies)

    # Filtrar entradas inválidas (deben tener ':')
    valid = [p for p in all_proxies if ':' in p and len(p.split(':')) == 2]
    return valid

# --- FUNCIONES AUXILIARES (actualizadas para usar múltiples fuentes) ---

def get_random_user_agent():
    user_agents = [
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Mozilla/5.0 (Linux; Android 13; SM-S901B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36',
        'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.6167.101 Mobile Safari/537.36',
    ]
    return random.choice(user_agents)

def get_proxy_file_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "proxies.json")

def load_proxy_list():
    proxy_file = get_proxy_file_path()
    if os.path.exists(proxy_file):
        try:
            with open(proxy_file, 'r') as f:
                data = json.load(f)
                return (
                    data.get('http', []),
                    data.get('socks4', []),
                    data.get('socks5', []),
                )
        except Exception:
            pass
    return [], [], []

def save_proxy_list(http_proxies, socks4_proxies, socks5_proxies):
    proxy_file = get_proxy_file_path()
    proxy_data = {
        'http': http_proxies,
        'socks4': socks4_proxies,
        'socks5': socks5_proxies,
    }
    try:
        with open(proxy_file, 'w') as f:
            json.dump(proxy_data, f, indent=2)
        return True
    except Exception:
        return False

def refresh_proxies(proxy_type='http'):
    """Descarga proxies de TODAS las fuentes y los guarda."""
    console.print(f"[bold cyan]🌐 Consultando múltiples fuentes para proxies {proxy_type.upper()}...[/bold cyan]")
    new_proxies = fetch_all_proxies(proxy_type)

    if new_proxies:
        console.print(f"[bold green]✅ Total únicos obtenidos: {len(new_proxies)}[/bold green]")
        http_p, socks4_p, socks5_p = load_proxy_list()
        if proxy_type == 'http':
            save_proxy_list(new_proxies, socks4_p, socks5_p)
        elif proxy_type == 'socks4':
            save_proxy_list(http_p, new_proxies, socks5_p)
        else:
            save_proxy_list(http_p, socks4_p, new_proxies)
        _proxy_ping_cache.pop(proxy_type, None)
    else:
        console.print("[bold red]❌ No se obtuvieron proxies de ninguna fuente.[/bold red]")

    return new_proxies

def get_random_proxy(proxy_type='http'):
    http_p, socks4_p, socks5_p = load_proxy_list()
    all_lists = {'http': http_p, 'socks4': socks4_p, 'socks5': socks5_p}
    proxies = all_lists.get(proxy_type, [])

    if not proxies:
        proxies = refresh_proxies(proxy_type)

    return random.choice(proxies) if proxies else None

# --- PING / LATENCIA ---

def test_proxy_ping(proxy, proxy_type='http', timeout=PING_TIMEOUT):
    if proxy_type in ('socks4', 'socks5') and not SOCKS_AVAILABLE:
        return None
    proxy_url = f"{proxy_type}://{proxy}"
    proxies = {'http': proxy_url, 'https': proxy_url}
    try:
        start = time.time()
        r = requests.get(
            PING_TEST_URL,
            proxies=proxies,
            timeout=timeout,
            headers={'User-Agent': get_random_user_agent()},
        )
        elapsed = (time.time() - start) * 1000.0
        if r.status_code in (200, 204, 301, 302):
            return elapsed
    except Exception:
        return None
    return None

def test_proxies_batch(proxies, proxy_type='http', max_workers=PING_MAX_WORKERS,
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
                ping = future.result()
            except Exception:
                ping = None
            results[proxy] = ping
            if progress is not None and task_id is not None:
                progress.update(task_id, advance=1)
    return results

def get_best_proxy(proxy_type='http', force_test=False):
    http_p, socks4_p, socks5_p = load_proxy_list()
    all_lists = {'http': http_p, 'socks4': socks4_p, 'socks5': socks5_p}
    proxies = all_lists.get(proxy_type, [])

    if not proxies:
        proxies = refresh_proxies(proxy_type)
    if not proxies:
        return None

    cache = _proxy_ping_cache.get(proxy_type, {})

    if not force_test:
        cached_valid = {p: ping for p, ping in cache.items()
                        if p in proxies and ping is not None}
        if cached_valid:
            return min(cached_valid, key=cached_valid.get)

    console.print(f"[cyan]🔍 Testeando {len(proxies)} proxies {proxy_type.upper()} para elegir el de menor ping...[/cyan]")
    results = test_proxies_batch(proxies, proxy_type)
    _proxy_ping_cache[proxy_type] = results

    valid = {p: ping for p, ping in results.items() if ping is not None}
    if not valid:
        return None
    return min(valid, key=valid.get)

def get_cached_ping(proxy_type, proxy):
    return _proxy_ping_cache.get(proxy_type, {}).get(proxy)

# --- CLASE PRINCIPAL ---

class DownloaderCLI:
    def __init__(self):
        self.url = ""
        self.video_resolution = "720p"
        self.video_format = "mp4"
        self.audio_format = "mp3"

        termux_storage = os.path.expanduser("~/storage/downloads")
        if os.path.exists(termux_storage):
            self.output_path = termux_storage
        else:
            self.output_path = os.path.expanduser("~")

        self.use_proxy = False
        self.proxy_type = "http"
        self.proxy_selection = "best"

    def print_header(self):
        banner = """
[bold cyan]⚡ TERMUX MULTI-DOWNLOADER ⚡[/bold cyan]
[dim]Múltiples fuentes de proxies · selección por menor ping · SOCKS4/5[/dim]
        """
        console.print(Panel(banner.strip(), border_style="cyan", expand=False))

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

    def render_dashboard(self):
        console.clear()
        self.print_header()

        table = Table(title="📌 Configuración Actual", show_header=True, header_style="bold magenta")
        table.add_column("Parámetro", style="bold white", width=20)
        table.add_column("Valor", style="yellow")

        url_display = self.url if len(self.url) <= 45 else f"{self.url[:42]}..."

        table.add_row("🔗 URL", url_display or "[dim]No ingresada[/dim]")
        table.add_row("📁 Carpeta", self.output_path)
        table.add_row("🎬 Calidad / Formato", f"{self.video_resolution} | {self.video_format.upper()}")
        table.add_row("🔊 Formato Audio", self.audio_format.upper())
        table.add_row("🛡️ Proxy", self._proxy_display())
        console.print(table)

        menu_table = Table(show_header=False, box=None)
        menu_table.add_column("Opción", style="bold cyan")
        menu_table.add_column("Descripción", style="bold white")

        menu_table.add_row("[1]", "Modificar URL")
        menu_table.add_row("[2]", "Cambiar Carpeta Destino")
        menu_table.add_row("[3]", "Configurar Calidad y Formatos")
        menu_table.add_row("[4]", "Ajustes de Proxy")
        menu_table.add_row("[5]", "[bold magenta]📊  Ver Lista de Proxies con Ping[/bold magenta]")
        menu_table.add_row("-----------------", "-----------------")
        menu_table.add_row("[D]", "[bold green]⬇️  Descargar Video + Audio[/bold green]")
        menu_table.add_row("[A]", "[bold blue]🔊  Descargar Solo Audio[/bold blue]")
        menu_table.add_row("[V]", "[bold purple]🎥  Descargar Solo Video[/bold purple]")
        menu_table.add_row("[Q]", "[bold red]❌  Salir[/bold red]")

        console.print(Panel(menu_table, title="[bold yellow]Opciones[/bold yellow]", border_style="yellow"))

    def handle_menu_choice(self, choice):
        choice = choice.upper().strip()

        if choice == '1':
            self.url = Prompt.ask("[bold cyan]Ingresa la URL del video[/bold cyan]", default=self.url)
        elif choice == '2':
            new_path = Prompt.ask("[bold cyan]Ruta de destino[/bold cyan]", default=self.output_path)
            expanded = os.path.expanduser(new_path)
            if os.path.isdir(expanded):
                self.output_path = expanded
            else:
                console.print("[bold red]❌ La ruta no existe. Ejecuta 'termux-setup-storage' si usas la SD.[/bold red]")
                time.sleep(2)
        elif choice == '3':
            self.configure_formats()
        elif choice == '4':
            self.manage_proxies()
        elif choice == '5':
            self.show_proxies_with_ping()
        elif choice == 'D':
            self.start_download(audio_only=False, video_only=False)
        elif choice == 'A':
            self.start_download(audio_only=True, video_only=False)
        elif choice == 'V':
            self.start_download(audio_only=False, video_only=True)
        elif choice == 'Q':
            console.print("[bold yellow]👋 ¡Hasta luego![/bold yellow]")
            sys.exit(0)

    def configure_formats(self):
        console.clear()
        self.print_header()

        console.print("[bold yellow]--- CONFIGURACIÓN DE FORMATOS ---[/bold yellow]\n")
        self.video_resolution = Prompt.ask(
            "Selecciona la resolución de video",
            choices=["2160p", "1440p", "1080p", "720p", "480p", "360p", "mejor"],
            default=self.video_resolution
        )
        self.video_format = Prompt.ask(
            "Selecciona el formato del video",
            choices=["mp4", "mkv", "webm"],
            default=self.video_format
        )
        self.audio_format = Prompt.ask(
            "Selecciona el formato del audio",
            choices=["mp3", "m4a", "wav"],
            default=self.audio_format
        )

    def manage_proxies(self):
        console.clear()
        self.print_header()

        self.use_proxy = Confirm.ask("¿Deseas activar el uso de proxies?", default=self.use_proxy)
        if self.use_proxy:
            if not SOCKS_AVAILABLE:
                console.print("[yellow]⚠️ PySocks no instalado: SOCKS4/SOCKS5 no disponibles.[/yellow]")
                console.print("[dim]Instálalo con: pip install 'requests[socks]'[/dim]\n")

            proxy_choices = ["http", "socks5"] if not SOCKS_AVAILABLE else ["http", "socks4", "socks5"]
            self.proxy_type = Prompt.ask(
                "Tipo de proxy",
                choices=proxy_choices,
                default=self.proxy_type if self.proxy_type in proxy_choices else proxy_choices[0]
            )

            self.proxy_selection = Prompt.ask(
                "Modo de selección de proxy",
                choices=["best", "random"],
                default=self.proxy_selection
            )

            if Confirm.ask("¿Obtener una lista nueva de proxies de múltiples fuentes ahora?", default=False):
                refresh_proxies(self.proxy_type)
                Prompt.ask("\nPresiona [enter] para continuar")

    def show_proxies_with_ping(self):
        console.clear()
        self.print_header()

        if not SOCKS_AVAILABLE:
            console.print("[yellow]⚠️ PySocks no instalado: los tests SOCKS4/SOCKS5 se omitirán.[/yellow]\n")

        proxy_type = Prompt.ask(
            "Tipo de proxy a testear",
            choices=["http", "socks4", "socks5", "todos"],
            default=self.proxy_type
        )
        types_to_test = ['http', 'socks4', 'socks5'] if proxy_type == 'todos' else [proxy_type]

        http_p, socks4_p, socks5_p = load_proxy_list()
        all_lists = {'http': http_p, 'socks4': socks4_p, 'socks5': socks5_p}

        for ptype in types_to_test:
            if ptype in ('socks4', 'socks5') and not SOCKS_AVAILABLE:
                console.print(f"[yellow]Saltando {ptype.upper()} (PySocks no instalado)[/yellow]")
                continue

            proxies = all_lists.get(ptype, [])
            if not proxies:
                console.print(f"[yellow]No hay proxies {ptype.upper()} guardados. Descargando de múltiples fuentes...[/yellow]")
                proxies = refresh_proxies(ptype)

            if not proxies:
                console.print(f"[red]No se pudieron obtener proxies {ptype.upper()}[/red]")
                continue

            console.print(f"\n[bold cyan]🔍 Testeando {len(proxies)} proxies {ptype.upper()}...[/bold cyan]")

            with Progress(
                TextColumn("[bold blue]{task.description}"),
                BarColumn(bar_width=None, style="black", complete_style="cyan"),
                "[progress.percentage]{task.percentage:>3.0f}%",
                console=console,
                transient=True,
            ) as progress:
                task_id = progress.add_task(f"Testeando {ptype.upper()}...", total=len(proxies))
                results = test_proxies_batch(
                    proxies, ptype,
                    progress=progress, task_id=task_id
                )

            _proxy_ping_cache[ptype] = results

            sorted_results = sorted(
                results.items(),
                key=lambda x: (x[1] is None, x[1] if x[1] is not None else float('inf'))
            )

            table = Table(title=f"Proxies {ptype.upper()} (ordenados por ping)", show_header=True,
                          header_style="bold magenta")
            table.add_column("#", style="dim", width=4)
            table.add_column("Proxy", style="white")
            table.add_column("Ping (ms)", justify="right")
            table.add_column("Estado", justify="center")

            max_rows = 50
            for i, (proxy, ping) in enumerate(sorted_results[:max_rows], 1):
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

            if len(sorted_results) > max_rows:
                table.add_row("...", f"(+{len(sorted_results) - max_rows} más)", "", "")

            console.print(table)

            valid = [(p, ping) for p, ping in sorted_results if ping is not None]
            if valid:
                best, best_ping = valid[0]
                console.print(f"[bold green]🏆 Mejor proxy {ptype.upper()}: {best} ({best_ping:.0f} ms)[/bold green]")
            else:
                console.print(f"[bold red]❌ Ningún proxy {ptype.upper()} respondió correctamente.[/bold red]")

        Prompt.ask("\nPresiona [enter] para volver al menú")

    def start_download(self, audio_only, video_only):
        if not self.url:
            console.print("[bold red]❌ Por favor ingresa una URL primero.[/bold red]")
            time.sleep(1.5)
            return

        console.clear()
        self.print_header()

        temp_dir = tempfile.mkdtemp()
        try:
            final_output_path = os.path.abspath(self.output_path)
            os.makedirs(final_output_path, exist_ok=True)

            ydl_opts = {
                'outtmpl': os.path.join(temp_dir, '%(title)s.%(ext)s'),
                'noplaylist': True,
                'socket_timeout': 30,
                'retries': 5,
                'quiet': True,
            }

            if self.use_proxy:
                if self.proxy_selection == "best":
                    proxy = get_best_proxy(self.proxy_type)
                else:
                    proxy = get_random_proxy(self.proxy_type)

                if proxy:
                    ping = get_cached_ping(self.proxy_type, proxy)
                    ping_str = f" [dim]({ping:.0f} ms)[/dim]" if ping else ""
                    ydl_opts['proxy'] = f'{self.proxy_type}://{proxy}'
                    console.print(f"[cyan]🛡️ Usando Proxy {self.proxy_type.upper()}: {proxy}{ping_str}[/cyan]")
                else:
                    console.print("[bold red]⚠️ No se encontró proxy funcional, intentando sin proxy...[/bold red]")

            ydl_opts['http_headers'] = {'User-Agent': get_random_user_agent()}

            if audio_only:
                ydl_opts.update({
                    'format': 'bestaudio/best',
                    'postprocessors': [{
                        'key': 'FFmpegExtractAudio',
                        'preferredcodec': self.audio_format,
                        'preferredquality': '192',
                    }],
                })
            elif video_only:
                fmt_res = self.video_resolution.replace('p', '')
                ydl_opts['format'] = f'bestvideo[height<={fmt_res}]/bestvideo' if fmt_res.isdigit() else 'bestvideo'
            else:
                fmt_res = self.video_resolution.replace('p', '')
                if fmt_res.isdigit():
                    ydl_opts['format'] = f'bestvideo[height<={fmt_res}]+bestaudio/best[height<={fmt_res}]/best'
                else:
                    ydl_opts['format'] = 'bestvideo+bestaudio/best'
                ydl_opts['merge_output_format'] = self.video_format

            console.print("[bold yellow]⏳ Obteniendo información e iniciando descarga...[/bold yellow]")

            with Progress(
                TextColumn("[bold blue]{task.description}"),
                BarColumn(bar_width=None, style="black", complete_style="green"),
                "[progress.percentage]{task.percentage:>3.0f}%",
                "•",
                TransferSpeedColumn(),
                "•",
                TimeRemainingColumn(),
                console=console
            ) as progress:

                task_id = progress.add_task("Descargando...", total=100)

                def custom_hook(d):
                    if d['status'] == 'downloading':
                        total = d.get('total_bytes') or d.get('total_bytes_estimate') or 0
                        downloaded = d.get('downloaded_bytes', 0)
                        if total > 0:
                            percentage = (downloaded / total) * 100
                            progress.update(task_id, completed=percentage)
                    elif d['status'] == 'finished':
                        progress.update(task_id, completed=100, description="[bold green]Procesando archivo...")

                ydl_opts['progress_hooks'] = [custom_hook]

                with YoutubeDL(ydl_opts) as ydl:
                    ydl.download([self.url])

            for filename in os.listdir(temp_dir):
                source_path = os.path.join(temp_dir, filename)
                if os.path.isfile(source_path) and not filename.endswith('.part'):
                    destination_path = os.path.join(final_output_path, filename)
                    shutil.move(source_path, destination_path)

            console.print(f"\n[bold green]🎉 ¡Descarga completada con éxito![/bold green]")
            console.print(f"[bold cyan]📁 Guardado en: {final_output_path}[/bold cyan]\n")

        except Exception as e:
            console.print(f"\n[bold red]❌ Error durante la descarga: {e}[/bold red]\n")
            if self.use_proxy and self.proxy_selection == "best":
                console.print("[yellow]💡 Sugerencia: prueba a re-testear proxies (opción 5) o usa modo 'random'.[/yellow]\n")
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
            Prompt.ask("Presiona [enter] para volver al menú")

    def run(self):
        while True:
            self.render_dashboard()
            choice = Prompt.ask("\n[bold cyan]Selecciona una opción[/bold cyan]")
            self.handle_menu_choice(choice)

if __name__ == '__main__':
    try:
        app = DownloaderCLI()
        app.run()
    except KeyboardInterrupt:
        console.print("\n[bold yellow]¡Proceso cancelado por el usuario![/bold yellow]")
        sys.exit(0)
