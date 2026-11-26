"""Lançador do Decup (seleção de fotos).

Roda com .venv\\Scripts\\pythonw.exe (sem janela de console):
  1. se o servidor local (http://127.0.0.1:8765) não responde, sobe `python -m decup.server --port 8765 --no-browser`
     em segundo plano, sem console, e espera responder;
  2. abre (ou traz para frente) a janela de app do Edge com perfil próprio (estado/edge-perfil);
  3. fica vigiando: quando a janela do Decup fecha e nada está sendo analisado/exportado, desliga o servidor
     depois de 1 minuto, para liberar memória e placa de vídeo.

Opções (para uso manual com .venv\\Scripts\\python.exe decup.pyw ...):
  --porta N          porta do servidor (padrão: decup.config.PORT = 8765)
  --sem-janela       só garante o servidor no ar, não abre a janela
  --nova-janela      abre outra janela mesmo se já existir uma
  --manter-servidor  não desliga o servidor ao fechar a janela
  --parar            desliga o servidor do Decup e sai
  --reiniciar        desliga e abre de novo (use depois de atualizar o código)
  --forcar           com --parar/--reiniciar: desliga mesmo com uma análise rodando
  --estado           mostra se o servidor e a janela estão no ar
  --silencioso       não mostra caixas de aviso (só registra no log)

Registro: estado/decup.log (lançador) e estado/servidor.log (saída do servidor).
Variáveis só para testes: DECUP_MODULO_SERVIDOR (troca o módulo do servidor) e DECUP_ESPERA_FECHAR_S.
"""
import argparse
import ctypes
import json
import logging
import logging.handlers
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from ctypes import wintypes
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
ESTADO = APP_DIR / "estado"
LOG_PATH = ESTADO / "decup.log"
SERVER_LOG = ESTADO / "servidor.log"
PID_PATH = ESTADO / "servidor.json"
EDGE_PROFILE = ESTADO / "edge-perfil"
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
WINDOW_SIZE = "1600,1000"
WAIT_UP_S = 20          # espera normal pelo servidor
WAIT_UP_MAX_S = 60      # se o processo continua vivo mas lento (carregando modelos), espera até aqui
GRACE_S = float(os.environ.get("DECUP_ESPERA_FECHAR_S", "60"))  # janela fechada há isto -> desliga o servidor
POLL_S = 3
SERVER_MODULE = os.environ.get("DECUP_MODULO_SERVIDOR", "decup.server")
EDGE_CANDIDATES = [
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
]

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000

log = logging.getLogger("decup.lancador")
SILENCIOSO = False

try:
    import psutil  # opcional: sem ele o lançador funciona, mas não desliga o servidor sozinho
except Exception:  # pragma: no cover
    psutil = None


# ---------------------------------------------------------------- utilidades

def setup_logging():
    ESTADO.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=512_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s [%(process)d] %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    if sys.stderr is not None and not sys.executable.lower().endswith("pythonw.exe"):
        s = logging.StreamHandler(sys.stderr)
        s.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(s)


def aviso(msg, erro=True):
    """Caixa de mensagem do Windows em português (não aparece no modo --silencioso)."""
    (log.error if erro else log.info)(msg.replace("\n", " "))
    if SILENCIOSO:
        return
    flags = (0x10 if erro else 0x40) | 0x10000 | 0x40000  # ícone | MB_SETFOREGROUND | MB_TOPMOST
    try:
        ctypes.windll.user32.MessageBoxW(None, msg, "Decup", flags)
    except Exception:
        pass


def default_port():
    """Lê PORT de decup/config.py sem importar o pacote (o lançador não deve carregar nada pesado)."""
    try:
        import re
        txt = (APP_DIR / "decup" / "config.py").read_text(encoding="utf-8")
        m = re.search(r"^PORT\s*=\s*(\d+)", txt, re.M)
        return int(m.group(1)) if m else DEFAULT_PORT
    except Exception:
        return DEFAULT_PORT


def url(port):
    return f"http://{HOST}:{port}"


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # nunca usar proxy do sistema para 127.0.0.1


def http_get(port, path="/", timeout=1.5):
    """(status, corpo) ou None se ninguém respondeu."""
    try:
        with _opener.open(url(port) + path, timeout=timeout) as r:
            return r.status, r.read(200_000)
    except urllib.error.HTTPError as e:  # respondeu, ainda que com erro
        return e.code, b""
    except Exception:
        return None


def port_busy(port, timeout=0.3):
    """Alguém escuta na porta? (no Windows, porta fechada em 127.0.0.1 demora ~2 s para recusar; o timeout curto evita isso)"""
    try:
        with socket.create_connection((HOST, port), timeout=timeout):
            return True
    except OSError:
        return False


def server_up(port):
    return port_busy(port) and http_get(port, timeout=3) is not None


def is_decup(port):
    """O servidor na porta é o Decup? (GET /api/ping -> {"app": "decup"})"""
    r = http_get(port, "/api/ping", timeout=3)
    if r is None or r[0] != 200:
        return False
    try:
        return json.loads(r[1].decode("utf-8")).get("app") == "decup"
    except Exception:
        return False


def python_console_exe():
    """python.exe da venv (o servidor roda com console oculto, herdado pelos processos filhos)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return exe.parent / "python.exe"
    venv = APP_DIR / ".venv" / "Scripts" / "python.exe"
    return venv if venv.exists() else exe


def edge_exe():
    for p in EDGE_CANDIDATES:
        if p.exists():
            return p
    return None


def pid_path(port):
    return PID_PATH if port == DEFAULT_PORT else ESTADO / f"servidor-{port}.json"


def server_log_path(port):
    return SERVER_LOG if port == DEFAULT_PORT else ESTADO / f"servidor-{port}.log"


def read_pidfile(port):
    try:
        return json.loads(pid_path(port).read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_pidfile(port, data):
    pid_path(port).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- trava de instância única (mutex do Windows)

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_k32.CreateMutexW.restype = wintypes.HANDLE
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.WaitForSingleObject.restype = wintypes.DWORD
_k32.ReleaseMutex.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]


class Mutex:
    def __init__(self, name):
        self.h = _k32.CreateMutexW(None, False, name)
        self.owned = False

    def acquire(self, timeout_s):
        r = _k32.WaitForSingleObject(self.h, int(timeout_s * 1000))
        self.owned = r in (0, 0x80)  # WAIT_OBJECT_0 ou WAIT_ABANDONED (dono anterior morreu)
        return self.owned

    def release(self):
        if self.owned:
            _k32.ReleaseMutex(self.h)
            self.owned = False


# ---------------------------------------------------------------- servidor

def server_cmdline_ok(proc):
    try:
        cmd = " ".join(proc.cmdline()).lower()
    except Exception:
        return False
    return SERVER_MODULE.lower() in cmd


def listener_pids(port):
    if psutil is None:
        return set()
    pids = set()
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
                pids.add(c.pid)
    except Exception as e:
        log.warning("não consegui listar portas: %s", e)
    return pids


def start_server(port):
    if SERVER_MODULE == "decup.server" and not (APP_DIR / "decup" / "server.py").exists():
        aviso("O servidor do Decup ainda não está instalado (falta decup\\server.py).\n"
              f"Registro: {LOG_PATH}")
        return None
    slog = server_log_path(port)
    # guarda um log anterior grande antes de começar outro (o servidor ainda não está segurando o arquivo)
    try:
        if slog.exists() and slog.stat().st_size > 5_000_000:
            old = slog.with_suffix(".anterior.log")
            if old.exists():
                old.unlink()
            slog.rename(old)
    except OSError as e:
        log.warning("não girei %s: %s", slog.name, e)
    out = open(slog, "ab", buffering=0)
    out.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} iniciando {SERVER_MODULE} na porta {port}\n".encode())
    cmd = [str(python_console_exe()), "-X", "utf8", "-m", SERVER_MODULE, "--port", str(port), "--no-browser"]
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    base_flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    proc = None
    for flags in (base_flags | CREATE_BREAKAWAY_FROM_JOB, base_flags):
        try:
            proc = subprocess.Popen(cmd, cwd=str(APP_DIR), env=env, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, creationflags=flags, close_fds=True)
            break
        except OSError as e:  # breakaway negado quando o lançador roda dentro de um "job"
            log.info("Popen com flags %#x falhou (%s); tentando sem breakaway", flags, e)
    out.close()
    if proc is None:
        aviso("Não consegui iniciar o servidor do Decup.")
        return None
    write_pidfile(port, {"pid": proc.pid, "porta": port, "modulo": SERVER_MODULE, "inicio": time.time(),
                   "por": "lancador", "cmd": cmd})
    log.info("servidor iniciado: pid %s, %s", proc.pid, " ".join(cmd))
    return proc


def wait_up(proc, port):
    t0 = time.time()
    next_note = WAIT_UP_S
    while True:
        if server_up(port):
            log.info("servidor respondeu em %.1f s", time.time() - t0)
            return True
        code = proc.poll()
        if code is not None:
            log.error("servidor saiu com código %s antes de responder", code)
            return False
        el = time.time() - t0
        if el > WAIT_UP_MAX_S:
            log.error("servidor não respondeu em %s s", WAIT_UP_MAX_S)
            return False
        if el > next_note:
            log.info("servidor ainda carregando (%.0f s)...", el)
            next_note += 10
        time.sleep(0.4)


def servidor_do_lancador(port):
    """True se o servidor no ar é o que o lançador iniciou (pid registrado vivo e dono da porta)."""
    info = read_pidfile(port)
    if info.get("por") != "lancador" or not info.get("pid") or psutil is None:
        return False
    try:
        p = psutil.Process(info["pid"])
        if not server_cmdline_ok(p):
            return False
        familia = {p.pid} | {c.pid for c in p.children(recursive=True)}
    except psutil.Error:
        return False
    return bool(listener_pids(port) & familia)


def server_log_tail(port, n=12):
    """Últimas linhas da saída do servidor, só desta tentativa (depois do último marcador =====)."""
    try:
        lines = server_log_path(port).read_text(encoding="utf-8", errors="replace").splitlines()
        for i in range(len(lines) - 1, -1, -1):
            if lines[i].startswith("===== "):
                lines = lines[i + 1:]
                break
        return "\n".join(lines[-n:])
    except Exception:
        return ""


def server_busy(port):
    """True se o servidor diz que está analisando/exportando (GET /api/progress)."""
    r = http_get(port, "/api/progress", timeout=3)
    if r is None or r[0] != 200:
        return False
    try:
        d = json.loads(r[1].decode("utf-8"))
    except Exception:
        return False
    if not isinstance(d, dict):
        return False
    if "rodando" in d:  # contrato do decup.server: {"rodando": bool, ...}
        return bool(d["rodando"])
    for k in ("running", "active", "busy", "ativo", "em_andamento", "analisando", "exportando"):
        if d.get(k):
            return True
    for k in ("status", "state", "estado", "fase", "stage"):
        v = d.get(k)
        if isinstance(v, str):
            v = v.lower()
            if v in ("running", "analyzing", "analysing", "exporting", "working", "busy", "started", "starting",
                     "analisando", "exportando", "rodando", "iniciando", "processando"):
                return True
            return False  # há um estado e ele não é de trabalho
    done = d.get("done", d.get("feitas"))
    total = d.get("total")
    if isinstance(done, (int, float)) and isinstance(total, (int, float)) and 0 < total and done < total:
        return True
    return False


def stop_server(port, only_if_ours=False):
    """Desliga o servidor do Decup (processo que escuta na porta + processo iniciado pelo lançador)."""
    info = read_pidfile(port)
    if only_if_ours and not servidor_do_lancador(port):
        log.info("servidor não foi iniciado por este lançador; não desligo")
        return False
    if psutil is None:
        pid = info.get("pid")
        if pid:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                           creationflags=CREATE_NO_WINDOW)
            log.info("taskkill no pid %s", pid)
        return True
    alvos = []
    for pid in listener_pids(port) | ({info["pid"]} if info.get("pid") else set()):
        try:
            p = psutil.Process(pid)
        except psutil.Error:
            continue
        if server_cmdline_ok(p):
            alvos.append(p)
        else:
            log.warning("pid %s na porta %s não parece ser o Decup (%s); não mexo", pid, port, p.name())
    procs = {}
    for p in alvos:
        procs[p.pid] = p
        try:
            for c in p.children(recursive=True):
                procs[c.pid] = c
        except psutil.Error:
            pass
    if not procs:
        log.info("nenhum servidor do Decup para desligar")
    for p in procs.values():
        try:
            p.terminate()
        except psutil.Error:
            pass
    gone, alive = psutil.wait_procs(list(procs.values()), timeout=8)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    if procs:
        log.info("servidor desligado (pids %s)", sorted(procs))
    try:
        pid_path(port).unlink()
    except OSError:
        pass
    return True


# ---------------------------------------------------------------- janela (Edge em modo app)

def _norm(s):
    return os.path.normcase(os.path.normpath(s)).rstrip("\\/")


def edge_profile_pids():
    """Processos do Edge que usam o perfil próprio do Decup."""
    if psutil is None:
        return set()
    alvo = _norm(str(EDGE_PROFILE))
    pids = set()
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            if (p.info["name"] or "").lower() != "msedge.exe":
                continue
            for a in p.info["cmdline"] or []:
                if a.lower().startswith("--user-data-dir=") and _norm(a.split("=", 1)[1].strip('"')) == alvo:
                    pids.add(p.pid)
                    break
        except (psutil.Error, TypeError):
            continue
    return pids


_u32 = ctypes.WinDLL("user32", use_last_error=True)
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_u32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_u32.IsWindowVisible.argtypes = [wintypes.HWND]
_u32.IsIconic.argtypes = [wintypes.HWND]
_u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.SetForegroundWindow.argtypes = [wintypes.HWND]


def app_windows(pids):
    """Janelas visíveis de nível superior pertencentes aos processos dados: [(hwnd, título)]."""
    if not pids:
        return []
    found = []

    def cb(hwnd, _):
        if not _u32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids:
            cls = ctypes.create_unicode_buffer(256)
            _u32.GetClassNameW(hwnd, cls, 256)
            n = _u32.GetWindowTextLengthW(hwnd)
            title = ctypes.create_unicode_buffer(n + 1)
            _u32.GetWindowTextW(hwnd, title, n + 1)
            if cls.value.startswith("Chrome_WidgetWin") and title.value:
                found.append((hwnd, title.value))
        return True

    _u32.EnumWindows(_WNDENUMPROC(cb), 0)
    return found


def focus_window(hwnd):
    SW_RESTORE = 9
    if _u32.IsIconic(hwnd):
        _u32.ShowWindow(hwnd, SW_RESTORE)
    return bool(_u32.SetForegroundWindow(hwnd))


def open_window(port, nova=False):
    wins = app_windows(edge_profile_pids())
    if wins and not nova:
        hwnd, title = wins[0]
        ok = focus_window(hwnd)
        log.info("janela já aberta (%s); trazida para frente: %s", title, ok)
        return True
    edge = edge_exe()
    if edge is None:
        log.warning("Edge não encontrado; abrindo no navegador padrão")
        webbrowser.open(url(port))
        return True
    EDGE_PROFILE.mkdir(parents=True, exist_ok=True)
    cmd = [str(edge), f"--app={url(port)}", f"--window-size={WINDOW_SIZE}", f"--user-data-dir={EDGE_PROFILE}",
           "--no-first-run", "--no-default-browser-check", "--disable-background-mode", "--disable-sync",
           "--lang=pt-BR"]
    for flags in (CREATE_BREAKAWAY_FROM_JOB, 0):
        try:
            subprocess.Popen(cmd, close_fds=True, creationflags=flags, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            log.info("janela aberta: %s", " ".join(cmd))
            return True
        except OSError as e:
            log.info("Edge com flags %#x falhou (%s)", flags, e)
    webbrowser.open(url(port))
    return True


# ---------------------------------------------------------------- vigia: desliga o servidor quando a janela fecha

def watch(port):
    log.info("vigia ativo: desligo o servidor %s s depois que a janela fechar (se não estiver trabalhando)", GRACE_S)
    closed_since = None
    busy_logged = False
    seen_window = False
    t_start = time.time()
    falhas = 0
    while True:
        time.sleep(POLL_S)
        if not server_up(port):
            falhas += 1
            if falhas >= 3 and not port_busy(port):
                log.info("servidor não está mais no ar; vigia encerrado")
                return
            continue  # pode ser só lentidão (análise pesada); tenta de novo
        falhas = 0
        if edge_profile_pids():
            seen_window = True
            closed_since = None
            busy_logged = False
            continue
        if not seen_window and time.time() - t_start < 30:
            continue  # Edge ainda abrindo
        if closed_since is None:
            closed_since = time.time()
            log.info("janela do Decup fechada")
        if time.time() - closed_since < GRACE_S:
            continue
        if server_busy(port):
            if not busy_logged:
                log.info("janela fechada, mas o Decup está trabalhando; espero terminar")
                busy_logged = True
            continue
        stop_server(port, only_if_ours=True)
        return


# ---------------------------------------------------------------- principal

def estado(port):
    up = server_up(port)
    info = read_pidfile(port)
    pids = edge_profile_pids()
    wins = app_windows(pids)
    linhas = [
        f"Servidor {url(port)}: {'no ar' if up else 'desligado'}",
        f"Processo registrado: {info.get('pid', '-')} (iniciado por: {info.get('por', '-')})",
        f"Escutando na porta: {sorted(listener_pids(port)) or '-'}",
        f"Janelas do Decup: {len(wins)} {[t for _, t in wins]}",
        f"Busy (/api/progress): {server_busy(port) if up else '-'}",
        f"Registro: {LOG_PATH}",
    ]
    print("\n".join(linhas))


def main(argv=None):
    global SILENCIOSO
    ap = argparse.ArgumentParser(description="Lançador do Decup")
    ap.add_argument("--porta", type=int, default=None)
    ap.add_argument("--sem-janela", action="store_true")
    ap.add_argument("--nova-janela", action="store_true")
    ap.add_argument("--manter-servidor", action="store_true")
    ap.add_argument("--parar", action="store_true")
    ap.add_argument("--reiniciar", action="store_true")
    ap.add_argument("--forcar", action="store_true", help="com --parar/--reiniciar: desliga mesmo com análise rodando")
    ap.add_argument("--estado", action="store_true")
    ap.add_argument("--silencioso", action="store_true")
    a = ap.parse_args(argv)
    SILENCIOSO = a.silencioso
    setup_logging()
    port = a.porta or default_port()

    if a.estado:
        estado(port)
        return 0
    log.info("lançador iniciado (%s) porta %s args %s", Path(sys.executable).name, port, argv or sys.argv[1:])

    trava = Mutex(f"Local\\Decup-lancador-{port}")
    if not trava.acquire(WAIT_UP_MAX_S + 30):
        aviso("Outro lançador do Decup está demorando para responder. Tente de novo em instantes.")
        return 1
    try:
        if a.parar or a.reiniciar:
            if server_up(port) and server_busy(port) and not a.forcar:
                aviso("Uma análise está rodando agora. Espere terminar (ou cancele na tela do Decup)\n"
                      "antes de desligar. Para desligar mesmo assim, use --forcar.")
                return 1
            stop_server(port)
            if a.parar:
                return 0
            for _ in range(20):
                if not port_busy(port):
                    break
                time.sleep(0.25)
        if server_up(port):
            log.info("servidor já estava no ar em %s", url(port))
        else:
            if port_busy(port):  # alguém segura a porta mas não responde HTTP (subindo ou muito ocupado)
                log.info("porta %s ocupada sem resposta HTTP; aguardando", port)
                t0 = time.time()
                while time.time() - t0 < WAIT_UP_MAX_S and not server_up(port):
                    time.sleep(0.5)
                if not server_up(port):
                    aviso(f"A porta {port} está em uso, mas ninguém responde.\n"
                          "Se for o Decup travado, reinicie com: decup.pyw --reiniciar\n"
                          f"Registro: {LOG_PATH}")
                    return 1
            else:
                proc = start_server(port)
                if proc is None:
                    return 1
                if not wait_up(proc, port):
                    tail = server_log_tail(port)
                    slog = server_log_path(port)
                    if proc.poll() is not None:
                        try:
                            pid_path(port).unlink()
                        except OSError:
                            pass
                    if proc.poll() is None:
                        aviso(f"O Decup está demorando demais para abrir (mais de {WAIT_UP_MAX_S} s).\n\n"
                              f"Veja o registro em:\n{slog}")
                    else:
                        aviso("O Decup não conseguiu iniciar.\n\nÚltimas linhas do registro:\n"
                              f"{tail[-1200:]}\n\nRegistro completo: {slog}")
                    return 1
        if not is_decup(port):
            aviso(f"A porta {port} está ocupada por outro programa (não é o Decup).\n"
                  "Feche esse programa ou abra o Decup em outra porta (--porta).")
            return 1
    finally:
        trava.release()

    if a.sem_janela:
        return 0
    open_window(port, nova=a.nova_janela)

    if a.manter_servidor or psutil is None:
        return 0
    if not servidor_do_lancador(port):
        log.info("servidor no ar não foi iniciado pelo lançador; fica ligado")
        return 0  # servidor iniciado à mão: não é o lançador que desliga
    vigia = Mutex(f"Local\\Decup-vigia-{port}")
    if not vigia.acquire(0):
        log.info("já existe um vigia; este lançador termina aqui")
        return 0
    try:
        watch(port)
    finally:
        vigia.release()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        try:
            log.exception("erro inesperado no lançador")
        finally:
            aviso(f"Erro inesperado no lançador do Decup.\nVeja {LOG_PATH}")
        sys.exit(1)
