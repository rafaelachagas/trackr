import os
import json
import math
import random
import re
import shutil
import unicodedata
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
import requests
from flask import Flask, request, jsonify
from faster_whisper import WhisperModel

# Serviço de transcrição self-hosted (Whisper) — roda na VPS, ilimitado e gratuito.
# Recebe um video_url (ex.: vídeo da Biblioteca de Anúncios da Meta), baixa e transcreve.

APIKEY = os.environ.get("TRANSCRITOR_APIKEY", "")
MODEL_SIZE = os.environ.get("WHISPER_MODEL", "small")   # tiny/base/small/medium
COMPUTE = os.environ.get("WHISPER_COMPUTE", "int8")     # int8 é o mais leve em CPU

app = Flask(__name__)

# Carrega o modelo uma vez (fica em memória entre requests).
print(f"[transcritor] carregando modelo {MODEL_SIZE} ({COMPUTE})...", flush=True)
model = WhisperModel(MODEL_SIZE, device="cpu", compute_type=COMPUTE)
print("[transcritor] pronto.", flush=True)

TRANSCRIBE_LOCK = threading.Lock()

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"

# Extensões de mídia direta (baixa com requests). Qualquer outra coisa é tratada
# como PÁGINA de conteúdo (TikTok/Instagram/YouTube) e resolvida pelo yt-dlp.
MEDIA_EXT = (".mp4", ".mov", ".webm", ".m4a", ".mp3", ".wav", ".aac", ".ogg")


# Proxy residencial (opcional): quando setado, TUDO sai por esse IP — resolve os
# bloqueios de IP de datacenter (YouTube/Instagram). Vem do env PROXY_URL, no
# formato http://user:pass@host:port. Sem ele, funciona direto (TikTok/IG público).
PROXY_URL = os.environ.get("PROXY_URL", "").strip()


def _yt_extra(url: str):
    """YouTube bloqueia IP de datacenter ('confirm you're not a bot'). SEM proxy,
    os clients alternativos (tv/mweb) ajudam a furar. COM proxy residencial, o
    client PADRÃO funciona — e os alternativos aí dão 'page needs to be reloaded'.
    Então: com proxy, não passa extractor-args."""
    if PROXY_URL:
        return []
    low = (url or "").lower()
    if "youtube.com" in low or "youtu.be" in low:
        return ["--extractor-args", "youtube:player_client=tv,web_safari,mweb"]
    return []


def _proxies():
    return {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else None


def _yt_proxy():
    return ["--proxy", PROXY_URL] if PROXY_URL else []


# Detecta se um erro foi do PROXY (sem saldo/GB, fora do ar, credencial mudou) e
# devolve um aviso claro pro usuário saber que é só recarregar. Senão, None.
def _erro_proxy(txt: str):
    low = (txt or "").lower()
    marcas = ["proxy", "407 ", "proxyerror", "tunnel connection failed",
              "unable to connect to proxy", "cannot connect to proxy",
              "failed to establish a new connection", "econnrefused",
              "remote end closed connection", "max retries exceeded"]
    if any(m in low for m in marcas):
        return ("⚠️ PROXY: o proxy residencial falhou — provavelmente acabou o "
                "saldo (GB) ou ele caiu. Recarregue o proxy (IPRoyal) e tente de novo.")
    return None


def _cookies_file(ig_cookie: str):
    """Monta um cookies.txt (Netscape) com o sessionid do Instagram, pra o
    yt-dlp entrar como a conta logada. Devolve o caminho ou None."""
    if not ig_cookie:
        return None
    val = ig_cookie.strip()
    if val.startswith("sessionid="):
        val = val.split("=", 1)[1]
    fd, path = tempfile.mkstemp(suffix=".txt")
    with os.fdopen(fd, "w") as f:
        f.write("# Netscape HTTP Cookie File\n")
        f.write(".instagram.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\t%s\n" % val)
    return path


def _ytdlp_audio_wav(url: str, cookies: str = None) -> str:
    """Baixa o áudio de uma página de conteúdo via yt-dlp e converte pra wav
    16k mono (o que o Whisper quer). Tenta ANÔNIMO primeiro (sem login); só usa
    o cookie como reserva se o conteúdo exigir login. Assim transcrever um link
    público funciona mesmo sem conta conectada."""
    d = tempfile.mkdtemp()
    try:
        def _run(with_cookies):
            cmd = ["yt-dlp", "-f", "bestaudio/best", "--no-playlist", "--no-warnings",
                   "--user-agent", UA] + _yt_extra(url) + _yt_proxy() + ["-o", os.path.join(d, "src.%(ext)s"), url]
            if with_cookies and cookies:
                cmd += ["--cookies", cookies]
            # 2h de teto: aguenta baixar o áudio de um vídeo de várias horas.
            return subprocess.run(cmd, capture_output=True, timeout=7200)
        r = _run(False)
        srcs = [f for f in os.listdir(d) if f.startswith("src.")]
        if (r.returncode != 0 or not srcs) and cookies:
            r = _run(True)  # reserva: com a conta conectada
            srcs = [f for f in os.listdir(d) if f.startswith("src.")]
        if r.returncode != 0 or not srcs:
            err = r.stderr[-400:].decode(errors="ignore")
            raise RuntimeError(_erro_proxy(err) or ("yt-dlp: " + err))
        src = os.path.join(d, srcs[0])
        fd, wav = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        r2 = subprocess.run(["ffmpeg", "-y", "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", wav],
                            capture_output=True, timeout=7200)
        if r2.returncode != 0 or os.path.getsize(wav) < 1000:
            raise RuntimeError("ffmpeg: " + r2.stderr[-200:].decode(errors="ignore"))
        return wav
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _ytdlp_video_mp4(url: str, cookies: str = None) -> str:
    """Baixa o vídeo (mp4) de uma página de conteúdo via yt-dlp."""
    d = tempfile.mkdtemp()
    try:
        cmd = ["yt-dlp", "-f", "mp4/bestvideo+bestaudio/best", "--no-playlist", "--no-warnings",
               "--merge-output-format", "mp4", "--user-agent", UA] + _yt_extra(url) + _yt_proxy() + ["-o", os.path.join(d, "v.%(ext)s"), url]
        if cookies:
            cmd += ["--cookies", cookies]
        r = subprocess.run(cmd, capture_output=True, timeout=7200)
        vs = [f for f in os.listdir(d) if f.startswith("v.")]
        if r.returncode != 0 or not vs:
            err = r.stderr[-400:].decode(errors="ignore")
            raise RuntimeError(_erro_proxy(err) or ("yt-dlp: " + err))
        final = os.path.join(tempfile.gettempdir(), uuid.uuid4().hex + ".mp4")
        shutil.move(os.path.join(d, vs[0]), final)
        return final
    finally:
        shutil.rmtree(d, ignore_errors=True)


def baixar(video_url: str, cookies: str = None) -> str:
    # m3u8 (streaming HLS — padrão da VTurb) não é um arquivo: o ffmpeg junta os
    # segmentos e extrai só o áudio (wav 16k mono, o que o Whisper quer).
    if ".m3u8" in video_url.lower():
        fd, path = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        cmd = [
            "ffmpeg", "-y", "-user_agent", UA, "-i", video_url,
            "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", path,
        ]
        # 30 min de teto: sobra pra extrair o áudio de uma VSL de 1h.
        r = subprocess.run(cmd, capture_output=True, timeout=7200)
        if r.returncode != 0 or os.path.getsize(path) < 1000:
            os.path.exists(path) and os.remove(path)
            raise RuntimeError(f"ffmpeg falhou no m3u8: {r.stderr[-300:].decode(errors='ignore')}")
        return path
    # Página de conteúdo (TikTok/Instagram/YouTube/etc.) — não é mídia direta:
    # o yt-dlp resolve e baixa o áudio.
    low = video_url.lower().split("?")[0]
    if not low.endswith(MEDIA_EXT):
        return _ytdlp_audio_wav(video_url, cookies)
    r = requests.get(video_url, headers={"User-Agent": UA}, stream=True, timeout=60)
    r.raise_for_status()
    fd, path = tempfile.mkstemp(suffix=".mp4")
    with os.fdopen(fd, "wb") as f:
        for chunk in r.iter_content(chunk_size=1 << 16):
            if chunk:
                f.write(chunk)
    return path


def _versao_do_codigo():
    """Impressão digital deste arquivo.

    Serve pra responder, de fora, a pergunta que sempre volta: "o rebuild
    pegou?". Comparar com o hash do arquivo local responde sem adivinhação."""
    try:
        import hashlib
        with open(os.path.abspath(__file__), "rb") as fh:
            # Quebra de linha normalizada: o git entrega CRLF no Windows e LF
            # aqui, e sem isso o mesmo código daria hashes diferentes.
            bruto = fh.read().replace(b"\r\n", b"\n")
        return hashlib.sha256(bruto).hexdigest()[:12]
    except Exception:
        return "?"


VERSAO_CODIGO = _versao_do_codigo()


@app.get("/health")
def health():
    return jsonify(ok=True, model=MODEL_SIZE, codigo=VERSAO_CODIGO)


# ---- Transcrição assíncrona (VSLs longas estouram o timeout do site) ----
# POST/GET /transcribe_async?video_url= → {job_id}; a transcrição roda numa
# thread (respeitando a mesma trava de CPU) e o resultado fica em memória.
# GET /result?id= → {status: fila|rodando|ok|erro, texto?, erro?}.
JOBS = {}
JOBS_LOCK = threading.Lock()


def _palavras_da_transcricao(segments):
    """Lista {w, s, e, p} — palavra, início, fim (segundos) e confiança.

    É o que o Editor de Censura precisa pra mexer só no trecho de cada
    palavra. O texto corrido sai junto, montado dos mesmos segmentos."""
    palavras, partes = [], []
    for seg in segments:
        partes.append(seg.text.strip())
        for w in (seg.words or []):
            txt = (w.word or "").strip()
            if not txt:
                continue
            palavras.append({"w": txt, "s": round(float(w.start), 3),
                             "e": round(float(w.end), 3),
                             "p": round(float(w.probability or 0), 3)})
    return " ".join(partes).strip(), palavras


def _rodar_job(job_id: str, video_url: str, cookies: str = None, com_palavras: bool = False):
    with JOBS_LOCK:
        JOBS[job_id]["status"] = "fila"
    if not TRANSCRIBE_LOCK.acquire(timeout=7200):
        with JOBS_LOCK:
            JOBS[job_id].update(status="erro", erro="transcritor ocupado por mais de 2h")
        return
    path = None
    try:
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "rodando"
        path = baixar(video_url, cookies)
        if com_palavras:
            # SEM vad_filter, pelo mesmo motivo do _momentos_dinheiro: com ele
            # a palavra sai adiantada em vídeo com pausas, e aqui o instante
            # exato é o produto inteiro.
            segments, info = model.transcribe(path, language="pt", vad_filter=False,
                                              word_timestamps=True)
            texto, palavras = _palavras_da_transcricao(segments)
            extra = {"palavras": palavras}
        else:
            segments, info = model.transcribe(path, language="pt", vad_filter=True)
            texto = " ".join(s.text.strip() for s in segments).strip()
            extra = {}
        with JOBS_LOCK:
            JOBS[job_id].update(status="ok", texto=texto, idioma=info.language,
                                duracao=round(info.duration, 1), **extra)
    except Exception as e:
        with JOBS_LOCK:
            JOBS[job_id].update(status="erro", erro=f"falha ao transcrever: {e}")
    finally:
        TRANSCRIBE_LOCK.release()
        if path and os.path.exists(path):
            os.remove(path)
        if cookies and os.path.exists(cookies):
            os.remove(cookies)


def _limpar_jobs_velhos():
    corte = time.time() - 24 * 3600
    with JOBS_LOCK:
        for k in [k for k, v in JOBS.items() if v.get("criado", 0) < corte]:
            del JOBS[k]


@app.route("/transcribe_async", methods=["GET", "POST"])
def transcribe_async():
    if APIKEY and request.args.get("key") != APIKEY:
        return jsonify(error="nao autorizado"), 401
    video_url = request.args.get("video_url")
    ig_cookie = request.args.get("ig_cookie")
    com_palavras = request.args.get("words") == "1"
    if request.is_json:
        video_url = video_url or (request.json or {}).get("video_url")
        ig_cookie = ig_cookie or (request.json or {}).get("ig_cookie")
        com_palavras = com_palavras or bool((request.json or {}).get("words"))
    if not video_url:
        return jsonify(error="video_url ausente"), 400
    _limpar_jobs_velhos()
    cookies = _cookies_file(ig_cookie)
    job_id = uuid.uuid4().hex
    with JOBS_LOCK:
        JOBS[job_id] = {"status": "fila", "criado": time.time()}
    threading.Thread(target=_rodar_job, args=(job_id, video_url, cookies, com_palavras), daemon=True).start()
    return jsonify(ok=True, job_id=job_id)


@app.get("/result")
def result():
    if APIKEY and request.args.get("key") != APIKEY:
        return jsonify(error="nao autorizado"), 401
    job = JOBS.get(request.args.get("id") or "")
    if not job:
        return jsonify(error="job desconhecido (expirou ou o serviço reiniciou)"), 404
    return jsonify({k: v for k, v in job.items() if k != "criado"})


@app.get("/download")
def download():
    """Baixa uma VSL como arquivo .mp4. m3u8 (HLS) é remontado pelo ffmpeg
    (-c copy: só junta os segmentos, sem re-encodar — rápido). mp4 direto é
    repassado. Sem trava: é IO, não compete com a CPU do Whisper."""
    if APIKEY and request.args.get("key") != APIKEY:
        return jsonify(error="nao autorizado"), 401
    video_url = request.args.get("video_url")
    if not video_url:
        return jsonify(error="video_url ausente"), 400

    from flask import Response, stream_with_context

    path = None
    try:
        low = video_url.lower().split("?")[0]
        if ".m3u8" in video_url.lower():
            fd, path = tempfile.mkstemp(suffix=".mp4")
            os.close(fd)
            cmd = ["ffmpeg", "-y", "-user_agent", UA, "-i", video_url, "-c", "copy",
                   "-bsf:a", "aac_adtstoasc", path]
            r = subprocess.run(cmd, capture_output=True, timeout=7200)
            if r.returncode != 0 or os.path.getsize(path) < 10000:
                raise RuntimeError(f"ffmpeg: {r.stderr[-300:].decode(errors='ignore')}")
        elif not low.endswith(MEDIA_EXT):
            # Página de conteúdo (TikTok/Instagram/YouTube) → yt-dlp baixa o mp4.
            cookies = _cookies_file(request.args.get("ig_cookie"))
            try:
                path = _ytdlp_video_mp4(video_url, cookies)
            finally:
                if cookies and os.path.exists(cookies):
                    os.remove(cookies)
        else:
            r = requests.get(video_url, headers={"User-Agent": UA}, stream=True, timeout=60)
            r.raise_for_status()
            fd, path = tempfile.mkstemp(suffix=".mp4")
            with os.fdopen(fd, "wb") as f:
                for chunk in r.iter_content(chunk_size=1 << 16):
                    if chunk:
                        f.write(chunk)

        tamanho = os.path.getsize(path)

        def gerar(p):
            try:
                with open(p, "rb") as f:
                    while True:
                        chunk = f.read(1 << 16)
                        if not chunk:
                            break
                        yield chunk
            finally:
                os.path.exists(p) and os.remove(p)

        return Response(
            stream_with_context(gerar(path)),
            mimetype="video/mp4",
            headers={
                "Content-Disposition": "attachment; filename=vsl-concorrente.mp4",
                "Content-Length": str(tamanho),
            },
        )
    except Exception as e:
        if path and os.path.exists(path):
            os.remove(path)
        return jsonify(error=f"falha ao baixar: {e}"), 500


@app.route("/transcribe", methods=["GET", "POST"])
def transcribe():
    if APIKEY:
        key = request.args.get("key") or (request.json or {}).get("key") if request.is_json else request.args.get("key")
        if key != APIKEY:
            return jsonify(error="nao autorizado"), 401

    video_url = request.args.get("video_url")
    if not video_url and request.is_json:
        video_url = (request.json or {}).get("video_url")
    if not video_url:
        return jsonify(error="video_url ausente"), 400

    # CPU não aguenta duas transcrições ao mesmo tempo (as duas estouram o
    # timeout). Trava global: uma roda, as outras esperam a vez (até 4 min).
    if not TRANSCRIBE_LOCK.acquire(timeout=240):
        return jsonify(error="transcritor ocupado — tente de novo em instantes"), 503
    path = None
    try:
        path = baixar(video_url)
        segments, info = model.transcribe(path, language="pt", vad_filter=True)
        texto = " ".join(s.text.strip() for s in segments).strip()
        return jsonify(ok=True, texto=texto, idioma=info.language, duracao=round(info.duration, 1))
    except Exception as e:
        return jsonify(error=f"falha ao transcrever: {e}"), 500
    finally:
        TRANSCRIBE_LOCK.release()
        if path and os.path.exists(path):
            os.remove(path)


# Scraper PRÓPRIO do Instagram: chama a API web interna deles (a mesma do site),
# com o sessionid. Muito mais confiável que o yt-dlp pra LISTAR o feed do perfil.
IG_APP_ID = "936619743392459"


def _ig_sessionid(raw: str) -> str:
    v = (raw or "").strip()
    if v.lower().startswith("sessionid="):
        v = v.split("=", 1)[1]
    return v


# --- Scraper próprio do Instagram via curl_cffi ---
# O Instagram bloqueia (429) as APIs internas quando a requisição vem do
# fingerprint TLS do requests/python. curl_cffi com impersonate="chrome" imita
# o TLS do Chrome de verdade e passa. Fluxo: (1) abre a página HTML do perfil
# (pública, 200) pra extrair o uid; (2) puxa os posts pelo /api/v1/feed/user/
# (que responde 200 com play_count/like_count) — o web_profile_info está
# entupido de 429 e não serve mais.
IG_IMPERSONATE = "chrome120"
_IG_UID_CACHE = {}


def _ig_cffi_session(sessionid: str):
    from curl_cffi import requests as cr
    uid = urllib.parse.unquote(sessionid).split(":")[0] if sessionid else ""
    kw = {"impersonate": IG_IMPERSONATE}
    if PROXY_URL:
        kw["proxies"] = {"http": PROXY_URL, "https": PROXY_URL}
    s = cr.Session(**kw)
    if sessionid:
        s.cookies.set("sessionid", sessionid, domain=".instagram.com")
        if uid:
            s.cookies.set("ds_user_id", uid, domain=".instagram.com")
    return s, uid


def _ig_uid_do_handle(s, handle: str) -> str:
    cached = _IG_UID_CACHE.get(handle.lower())
    if cached:
        return cached
    # Resolve o uid pelo @ direto (mesmo endpoint do feed, robusto).
    r = s.get(f"https://www.instagram.com/api/v1/feed/user/{handle}/username/?count=1",
              headers=_ig_headers(handle), timeout=45)
    if r.status_code == 404:
        raise RuntimeError("perfil não encontrado")
    if r.status_code != 200:
        raise RuntimeError(f"não consegui resolver o perfil ({r.status_code})")
    u = ((r.json() or {}).get("user")) or {}
    uid = str(u.get("pk") or u.get("id") or "")
    if not uid:
        raise RuntimeError("não consegui resolver o perfil")
    _IG_UID_CACHE[handle.lower()] = uid
    return uid


def _ig_feed_item_to_dict(it: dict) -> dict:
    code = it.get("code") or ""
    mt = it.get("media_type")  # 1 foto, 2 vídeo, 8 carrossel
    is_video = mt == 2
    views = it.get("play_count") or it.get("ig_play_count") or it.get("view_count")
    # thumbnail: no carrossel vem no primeiro filho
    node = it
    if mt == 8 and it.get("carousel_media"):
        node = it["carousel_media"][0]
        if node.get("media_type") == 2:
            is_video = True
            views = views or node.get("play_count") or node.get("view_count")
    cands = ((node.get("image_versions2") or {}).get("candidates")) or []
    thumb = cands[0].get("url") if cands else None
    cap = ((it.get("caption") or {}) or {}).get("text") or ""
    return {
        "id": str(it.get("pk") or it.get("id") or ""),
        "url": f"https://www.instagram.com/{'reel' if is_video else 'p'}/{code}/",
        "titulo": cap.strip()[:200],
        "views": views if is_video else None,
        "likes": it.get("like_count"),
        "comentarios": it.get("comment_count"),
        "duracao": it.get("video_duration"),
        "thumb": thumb,
        "data": it.get("taken_at"),  # unix (s) — pra filtro por período
    }


def _ig_headers(handle: str) -> dict:
    return {
        "x-ig-app-id": IG_APP_ID,
        "x-requested-with": "XMLHttpRequest",
        "Referer": f"https://www.instagram.com/{handle}/",
    }


def _ig_user_meta(u: dict) -> dict:
    return {
        "nome": u.get("full_name") or None,
        "bio": u.get("biography") or None,
        "link": u.get("external_url") or None,
    }


def _ig_feed(handle: str, sessionid: str, limit: int, cursor: str = ""):
    # Sempre pelo endpoint by-username (resolve pelo @ e é o único que pagina).
    # `cursor` = max_id pra continuar de onde parou. Devolve também o próximo
    # cursor e se ainda há mais, pra varredura de "todo o período" página a página.
    s, _ = _ig_cffi_session(sessionid)
    hh = _ig_headers(handle)
    vids, meta, max_id, more, guard = [], {}, (cursor or ""), True, 0
    while len(vids) < limit and more and guard < 14:
        guard += 1
        api = f"https://www.instagram.com/api/v1/feed/user/{handle}/username/?count=12"
        if max_id:
            api += f"&max_id={max_id}"
        r = s.get(api, headers=hh, timeout=45)
        if r.status_code == 401:
            raise RuntimeError("cookie do Instagram inválido/expirado (reconecte a conta)")
        if r.status_code == 404:
            raise RuntimeError("perfil não encontrado")
        if r.status_code != 200:
            if not vids and not cursor:
                raise RuntimeError(f"feed {r.status_code}: {r.text[:120]}")
            break
        # 200 mas HTML (parede de login) = sessão deslogada/expirada.
        ct = (r.headers.get("content-type") or "")
        if "application/json" not in ct and r.text.lstrip()[:1] in ("<",):
            raise RuntimeError("sessão do Instagram expirada/deslogada — reconecte a conta")
        try:
            data = r.json() or {}
        except Exception:
            raise RuntimeError("sessão do Instagram expirada/deslogada — reconecte a conta")
        if not meta:  # primeira página: captura nome/bio/uid
            u = data.get("user") or {}
            uid = str(u.get("pk") or u.get("id") or "")
            if uid:
                _IG_UID_CACHE[handle.lower()] = uid
            meta = _ig_user_meta(u)
            # Só confia no nome se o username do feed bater com o handle pedido —
            # senão pode ser o nome da CONTA LOGADA (viewer), não o do alvo.
            if (u.get("username") or "").lower() != handle.lower():
                meta["nome"] = None
            if not meta.get("nome"):
                meta["nome"] = handle
        novos = data.get("items") or []
        if not novos:
            more = False
            break
        for it in novos:
            vids.append(_ig_feed_item_to_dict(it))
        more = bool(data.get("more_available"))
        max_id = data.get("next_max_id") or ""
        if not max_id:
            more = False
    proximo = max_id if more else ""
    return vids, proximo, bool(more and proximo), meta


def _ig_stories(handle: str, sessionid: str):
    s, _ = _ig_cffi_session(sessionid)
    uid = _ig_uid_do_handle(s, handle)
    hh = {"x-ig-app-id": IG_APP_ID, "x-requested-with": "XMLHttpRequest",
          "Referer": f"https://www.instagram.com/{handle}/"}
    r = s.get(f"https://www.instagram.com/api/v1/feed/reels_media/?reel_ids={uid}", headers=hh, timeout=45)
    if r.status_code != 200:
        return []
    reels = ((r.json() or {}).get("reels") or {}).get(str(uid)) or {}
    itens = []
    for it in (reels.get("items") or []):
        mt = it.get("media_type")
        vv = (it.get("video_versions") or [{}])
        cands = ((it.get("image_versions2") or {}).get("candidates")) or []
        itens.append({
            "id": str(it.get("pk") or ""),
            "url": (vv[0].get("url") if mt == 2 and vv and vv[0] else None) or (cands[0].get("url") if cands else None),
            "thumb": cands[0].get("url") if cands else None,
            "duracao": it.get("video_duration"),
            "quando": it.get("taken_at"),
            "tipo": "video" if mt == 2 else "foto",
        })
    return itens


# ---- Rastreador de conteúdos: lista os vídeos mais virais de um perfil ----
# GET /perfil?url=<perfil>&limit=20&ig_cookie=<sessionid?>
# Instagram: instagrapi (API mobile) com fallback pro endpoint web. TikTok/YT: yt-dlp.
@app.get("/perfil")
def perfil():
    if APIKEY and request.args.get("key") != APIKEY:
        return jsonify(error="nao autorizado"), 401
    url = request.args.get("url")
    if not url:
        return jsonify(error="url ausente"), 400
    limit = min(max(int(request.args.get("limit", "20")), 1), 120)
    cursor = request.args.get("cursor", "")

    # Instagram → scraper próprio (API web interna), não yt-dlp.
    if "instagram.com" in url.lower():
        sid = _ig_sessionid(request.args.get("ig_cookie", ""))
        if not sid:
            return jsonify(error="Instagram não conectado (sem cookie)."), 400
        import re as _re
        m = _re.search(r"instagram\.com/([A-Za-z0-9_.]+)", url)
        handle = m.group(1) if m else ""
        if not handle:
            return jsonify(error="perfil inválido"), 400
        try:
            vids, proximo, mais, meta = _ig_feed(handle, sid, limit, cursor)
            if not (meta.get("nome")):
                meta["nome"] = handle
            return jsonify(ok=True, videos=vids, total=len(vids), perfil=meta, proximo=proximo, mais=mais,
                           com_views=sum(1 for v in vids if isinstance(v.get("views"), int)), fonte="ig-feed")
        except Exception as e:
            return jsonify(error=_erro_proxy(str(e)) or f"instagram: {e}"), 502

    cookies = _cookies_file(request.args.get("ig_cookie"))
    try:
        # dump-json (metadados completos, com view_count). playlist-end limita
        # quantos vídeos ele extrai — extração completa é ~1s por vídeo.
        # cursor = deslocamento (nº de vídeos já lidos). playlist-start/end pega a
        # próxima janela, pra varredura de "todo o período" página a página.
        off = int(cursor) if str(cursor).isdigit() else 0
        cmd = ["yt-dlp", "-J", "--flat-playlist", "--no-warnings", "--user-agent", UA]
        cmd += _yt_extra(url) + _yt_proxy()
        cmd += ["--playlist-start", str(off + 1), "--playlist-end", str(off + limit), url]
        if cookies:
            cmd += ["--cookies", cookies]
        r = subprocess.run(cmd, capture_output=True, timeout=180)
        if r.returncode != 0:
            return jsonify(error="yt-dlp: " + r.stderr[-400:].decode(errors="ignore")), 502
        data = json.loads(r.stdout.decode(errors="ignore") or "{}")
        entries = data.get("entries") or []
        vids = []
        for e in entries:
            if not e:
                continue
            vids.append({
                "id": e.get("id"),
                "url": e.get("url") or e.get("webpage_url"),
                "titulo": (e.get("title") or "").strip()[:200],
                "views": e.get("view_count"),
                "likes": e.get("like_count"),
                "comentarios": e.get("comment_count"),
                "duracao": e.get("duration"),
                "thumb": e.get("thumbnail") or (e.get("thumbnails") or [{}])[-1].get("url"),
                "data": e.get("timestamp") or e.get("release_timestamp"),
            })
        com_views = [v for v in vids if isinstance(v.get("views"), int)]
        meta = {
            "nome": data.get("uploader") or data.get("channel") or data.get("title"),
            "bio": data.get("description"),
            "link": data.get("channel_url") or data.get("uploader_url") or data.get("webpage_url"),
        }
        # Devolve na ORDEM RECENTE (do feed). O The Track ordena por views quando
        # quer a aba "virais" — assim a mesma resposta serve pro feed e pros virais.
        saida = vids[:limit]
        # se veio a janela cheia, provavelmente ainda há mais (próxima janela)
        mais = len(vids) >= limit
        proximo = str(off + len(vids)) if mais else ""
        return jsonify(ok=True, videos=saida, total=len(vids), perfil=meta, proximo=proximo, mais=mais, com_views=len(com_views))
    except Exception as e:
        return jsonify(error=f"falha no perfil: {e}"), 500
    finally:
        if cookies and os.path.exists(cookies):
            os.remove(cookies)


# ---- Stories ativos de um perfil do Instagram (efêmeros, 24h) ----
# GET /stories?url=<perfil>&ig_cookie=<sessionid>. Precisa do cookie e que a
# conta conectada consiga ver os stories (perfil público ou seguido).
@app.get("/stories")
def stories():
    if APIKEY and request.args.get("key") != APIKEY:
        return jsonify(error="nao autorizado"), 401
    url = request.args.get("url", "")
    if "instagram.com" not in url.lower():
        return jsonify(error="stories só do Instagram"), 400
    import re as _re
    m = _re.search(r"instagram\.com/([A-Za-z0-9_.]+)", url)
    handle = m.group(1) if m else ""
    if not handle:
        return jsonify(error="perfil inválido"), 400
    sid = _ig_sessionid(request.args.get("ig_cookie", ""))
    if not sid:
        return jsonify(error="Instagram não conectado (sem cookie)."), 400
    try:
        itens = _ig_stories(handle, sid)
        return jsonify(ok=True, itens=itens, total=len(itens))
    except Exception as e:
        return jsonify(ok=True, itens=[], aviso=_erro_proxy(str(e)) or f"falha nos stories: {e}")


# ---- Login do Instagram (nosso backend) ----
# POST /ig_login {username, password, code?} → loga com a instagrapi e devolve o
# sessionid pra guardar. É o "conectar conta" sem o usuário mexer em cookie.
# Se o Insta pedir 2FA, devolve {twoFactor:true} e o app manda de novo com o code.
@app.post("/ig_login")
def ig_login():
    if APIKEY and (request.args.get("key") or (request.json or {}).get("key")) != APIKEY:
        return jsonify(error="nao autorizado"), 401
    body = request.json or {}
    u = (body.get("username") or "").strip().lstrip("@")
    p = body.get("password") or ""
    code = (body.get("code") or "").strip()
    if not u or not p:
        return jsonify(error="usuário e senha são obrigatórios"), 400
    try:
        from instagrapi import Client
        from instagrapi.exceptions import TwoFactorRequired, ChallengeRequired, BadPassword
        cl = Client()
        cl.delay_range = [1, 3]
        # CRÍTICO: logar PELO PROXY, pra a sessão nascer no IP residencial BR
        # (senão nasce no IP do datacenter e o Instagram flaga na hora).
        if PROXY_URL:
            cl.set_proxy(PROXY_URL)
        try:
            cl.login(u, p, verification_code=code)
        except TwoFactorRequired:
            return jsonify(twoFactor=True, error="Conta com 2FA — digite o código do app autenticador."), 200
        sid = cl.sessionid
        if not sid:
            return jsonify(error="login sem sessionid (tenta de novo)"), 200
        return jsonify(ok=True, sessionid=sid)
    except Exception as e:
        name = e.__class__.__name__
        msg = str(e)
        low = (name + " " + msg).lower()
        if "twofactor" in low or "two_factor" in low:
            return jsonify(twoFactor=True, error="Conta com 2FA — digite o código."), 200
        if "challenge" in low or "checkpoint" in low:
            return jsonify(checkpoint=True, error="O Instagram pediu verificação (checkpoint). Abra o app do Insta, aprove o login, e tente de novo — ou desative o 2FA na conta dedicada."), 200
        if "badpassword" in low or "bad_password" in low or "incorrect" in low:
            return jsonify(error="Usuário ou senha incorretos."), 200
        return jsonify(error=f"{name}: {msg[:250]}"), 200


# ============================================================
# CAMUFLAGEM DE ÁUDIO — reprocessa o áudio de um MP4 mantendo o vídeo intacto.
# ------------------------------------------------------------
# Fluxo (o Vercel corta corpo > 4,5MB e o navegador bloqueia HTTP a partir de
# página HTTPS, então o arquivo NÃO passa pelo Next nem chega aqui por upload):
#   1. o navegador sobe o MP4 direto pro Supabase Storage (HTTPS, signed URL);
#   2. o The Track (server-side) chama esta rota passando só os PATHS + params;
#   3. aqui a gente BAIXA do Storage, roda o ffmpeg e SOBE o resultado de volta;
#   4. o navegador baixa o resultado do Storage (HTTPS).
# Só o áudio é recodificado; o vídeo é copiado sem reencode (-c:v copy).
# ============================================================
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
CAMUFLAGEM_LOCK = threading.Lock()


def _ffmpeg_disponivel() -> bool:
    try:
        return subprocess.run(["ffmpeg", "-version"], capture_output=True, timeout=10).returncode == 0
    except Exception:
        return False


# Requisito de ambiente: avisa no startup se o ffmpeg sumir do PATH.
if not _ffmpeg_disponivel():
    print("[camuflagem] AVISO: ffmpeg não encontrado no PATH — a camuflagem de áudio não vai funcionar.", flush=True)


def _clamp(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


# Monta a cadeia de filtros de áudio do ffmpeg a partir dos parâmetros. Cada
# efeito é opcional — só entra quando difere do neutro.
def _filtro_audio(pitch_steps, time_stretch, eq_gain_db, reverb_wet):
    filtros = []
    if abs(time_stretch - 1.0) > 1e-3:
        filtros.append(f"atempo={time_stretch:.3f}")
    if abs(pitch_steps) > 1e-3:
        ratio = 1 + (pitch_steps * 100) / 1200
        novo_rate = int(round(44100 * ratio))   # valor numérico (não expressão) p/ robustez
        # asetrate mexe no tom TOCANDO MAIS RÁPIDO — sozinho ele encurta o
        # áudio (1,5 semitom = 12% mais curto!). O atempo inverso devolve a
        # duração original; sem isso o vídeo sai cortado no fim.
        filtros.append(f"asetrate={novo_rate},aresample=44100,atempo={1 / ratio:.4f}")
    if eq_gain_db != 0:
        filtros.append(f"equalizer=f=2000:width_type=o:width=2:g={eq_gain_db}")
    if reverb_wet > 0:
        delay = max(1, int(reverb_wet * 80))
        filtros.append(f"aecho=0.8:{reverb_wet:.2f}:{delay}:{reverb_wet:.2f}")
    return ",".join(filtros) if filtros else "anull"


def _storage_baixar(bucket, path, dest):
    url = f"{SUPABASE_URL}/storage/v1/object/{bucket}/{urllib.parse.quote(path)}"
    with requests.get(url, headers={"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}, stream=True, timeout=300) as r:
        if r.status_code != 200:
            raise RuntimeError(f"storage GET {r.status_code}: {r.text[:200]}")
        with open(dest, "wb") as fh:
            for chunk in r.iter_content(1024 * 256):
                if chunk:
                    fh.write(chunk)


def _storage_subir(bucket, path, src, content_type="video/mp4"):
    url = f"{SUPABASE_URL}/storage/v1/object/{bucket}/{urllib.parse.quote(path)}"
    with open(src, "rb") as fh:
        r = requests.post(url, headers={
            "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
            "content-type": content_type,
            "x-upsert": "true",
        }, data=fh, timeout=300)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"storage PUT {r.status_code}: {r.text[:200]}")


def _storage_apagar(bucket, path):
    # Supabase apaga por LISTA de prefixes (DELETE no bucket, não no path).
    try:
        requests.delete(f"{SUPABASE_URL}/storage/v1/object/{bucket}",
                        headers={"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}", "content-type": "application/json"},
                        json={"prefixes": [path]}, timeout=30)
    except Exception:
        pass


@app.route("/audio_camouflage", methods=["POST"])
def audio_camouflage():
    # Auth: só o The Track (server-side) chama esta rota — mesma chave do serviço.
    key = request.args.get("key") or (request.get_json(silent=True) or {}).get("key")
    if APIKEY and key != APIKEY:
        return jsonify(error="nao autorizado"), 401
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return jsonify(error="storage não configurado no servidor"), 500

    body = request.get_json(silent=True) or {}
    bucket = body.get("bucket") or "camuflagem"
    inp = body.get("input_path")
    outp = body.get("output_path")
    if not inp or not outp:
        return jsonify(error="input_path/output_path ausentes"), 400

    # Clamp server-side — nunca confia no range que veio do cliente.
    pitch = _clamp(body.get("pitch_steps"), -6, 6, 0.0)
    tempo = _clamp(body.get("time_stretch"), 0.85, 1.15, 1.0)
    ruido = _clamp(body.get("noise_volume"), 0.0, 0.30, 0.0)
    eq = int(round(_clamp(body.get("eq_gain_db"), -12, 12, 0)))
    reverb = _clamp(body.get("reverb_wet"), 0.0, 0.40, 0.0)

    # CPU: uma por vez (o box também roda Whisper). Espera a vez até 3 min.
    if not CAMUFLAGEM_LOCK.acquire(timeout=180):
        return jsonify(error="processador ocupado — tente de novo em instantes"), 503

    tmp = tempfile.mkdtemp(prefix="camuf_")
    entrada = os.path.join(tmp, "in.mp4")
    saida = os.path.join(tmp, "out.mp4")
    try:
        _storage_baixar(bucket, inp, entrada)
        filtro = _filtro_audio(pitch, tempo, eq, reverb)
        if ruido > 0:
            cmd = [
                "ffmpeg", "-i", entrada,
                "-f", "lavfi", "-i", "anoisesrc=c=white:amplitude=0.03",
                "-filter_complex",
                f"[0:a]{filtro}[main];[1:a]volume={ruido:.2f}[noise];[main][noise]amix=inputs=2:duration=first[out]",
                "-map", "0:v", "-map", "[out]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                saida, "-y",
            ]
        else:
            cmd = [
                "ffmpeg", "-i", entrada,
                "-map", "0:v", "-map", "0:a",
                "-c:v", "copy", "-af", filtro,
                "-c:a", "aac", "-b:a", "192k",
                saida, "-y",
            ]
        r = subprocess.run(cmd, capture_output=True, timeout=600)
        if r.returncode != 0 or not os.path.exists(saida):
            return jsonify(error="ffmpeg: " + r.stderr[-400:].decode(errors="ignore")), 500
        _storage_subir(bucket, outp, saida)
        _storage_apagar(bucket, inp)   # não guarda o original enviado
        return jsonify(ok=True)
    except subprocess.TimeoutExpired:
        return jsonify(error="processamento excedeu o tempo limite"), 504
    except Exception as e:
        return jsonify(error=f"falha: {e}"), 500
    finally:
        CAMUFLAGEM_LOCK.release()
        shutil.rmtree(tmp, ignore_errors=True)



# ============================================================
# CAMUFLAGEM COMPLETA — vídeo + imagem, com camadas de proteção.
# ------------------------------------------------------------
# Mesmo fluxo de storage do /audio_camouflage (o arquivo nunca passa pelo Next).
# Além do áudio, aqui mexemos no vídeo: ruído imperceptível, micro-pulsos de
# brilho, variação de matiz/saturação e sobreposições (camada de entrada, de
# saída e contexto visual). Tudo escalado pela "intensidade" (1–10).
# ============================================================
ASSETS_DIR = os.environ.get("CAMUFLAGEM_ASSETS", "/app/assets")


def _bool(v, default=False):
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    return str(v).lower() in ("1", "true", "sim", "yes", "on")


def _ffprobe(path):
    """(largura, altura, duração) — com defaults sãos se o probe falhar."""
    try:
        r = subprocess.run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1", path,
        ], capture_output=True, timeout=60)
        vals = [x for x in r.stdout.decode(errors="ignore").split() if x]
        w, h = int(float(vals[0])), int(float(vals[1]))
        d = float(vals[2]) if len(vals) > 2 else 0.0
        return (w - w % 2, h - h % 2, d)
    except Exception:
        return (720, 1280, 0.0)


def _duracao(path):
    """Duração de QUALQUER arquivo, com ou sem vídeo.

    O `_ffprobe` acima pede `-select_streams v:0` porque nasceu pra criativo;
    num MP3 de locução não existe faixa de vídeo e ele devolvia zero, o que
    derrubava a montagem logo no início.
    """
    try:
        r = subprocess.run([
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1", path,
        ], capture_output=True, timeout=60)
        return float((r.stdout.decode(errors="ignore").strip() or "0") or 0)
    except Exception:
        return 0.0


def _fps(path):
    """Taxa de quadros MÉDIA do vídeo. Arquivo de celular/gravação de tela
    costuma ser VFR (taxa variável): players de navegador lidam bem, muitos
    players de desktop tocam acelerado. Forçar CFR na saída resolve."""
    try:
        r = subprocess.run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=avg_frame_rate", "-of", "default=nw=1:nk=1", path,
        ], capture_output=True, timeout=60)
        txt = r.stdout.decode(errors="ignore").strip()
        num, _, den = txt.partition("/")
        val = float(num) / float(den or 1)
        return val if 1 < val <= 120 else 0.0
    except Exception:
        return 0.0


def _tem_audio(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                            "-show_entries", "stream=index", "-of", "csv=p=0", path],
                           capture_output=True, timeout=60)
        return bool(r.stdout.strip())
    except Exception:
        return False


def _overlay_padrao(dest, w, h, fonte=None):
    """Sem imagem de CTA enviada, a melhor sobreposição é o PRÓPRIO criativo:
    um quadro dele, borrado e levemente escurecido. Fica invisível pra quem
    assiste (nada de tela colorida aparecendo) e ainda assim altera os quadros
    de entrada/saída. O gradiente só entra se a extração falhar."""
    if fonte:
        try:
            r = subprocess.run([
                "ffmpeg", "-ss", "0.2", "-i", fonte, "-frames:v", "1",
                "-vf", "boxblur=12:2,eq=brightness=-0.03:saturation=0.95,scale=%d:%d" % (w, h),
                dest, "-y",
            ], capture_output=True, timeout=120)
            if r.returncode == 0 and os.path.exists(dest):
                return True
        except Exception:
            pass
    tentativas = (
        ["ffmpeg", "-f", "lavfi", "-i", "gradients=s=%dx%d:c0=0x0B1220:c1=0x2E90FA:n=2" % (w, h),
         "-frames:v", "1", dest, "-y"],
        ["ffmpeg", "-f", "lavfi", "-i", "color=c=0x0B1220:s=%dx%d" % (w, h),
         "-frames:v", "1", dest, "-y"],
    )
    for cmd in tentativas:
        try:
            if subprocess.run(cmd, capture_output=True, timeout=60).returncode == 0 and os.path.exists(dest):
                return True
        except Exception:
            pass
    return False


def _white_audio_entrada(dur):
    """Pista alternativa neutra: usa o asset da VPS se existir; senão sintetiza
    um murmúrio filtrado na faixa da voz — é o que transcritor/IA vai ouvir."""
    for nome in ("white_audio.m4a", "white_audio.mp3", "white_audio.wav"):
        cam = os.path.join(ASSETS_DIR, nome)
        if os.path.exists(cam):
            return ["-stream_loop", "-1", "-t", "%.2f" % max(dur, 1), "-i", cam]
    return ["-f", "lavfi", "-t", "%.2f" % max(dur, 1), "-i",
            "anoisesrc=c=brown:a=0.30,highpass=f=180,lowpass=f=3400,tremolo=f=5:d=0.7"]


# Níveis da máscara de voz: (volume do murmúrio, filtro extra na voz).
# Medido com o Whisper small em PT-BR num criativo real: leve deixou 0,8% de
# erro de transcrição, médio 1,5% e pesado 8,1% — ou seja, a copy continua
# legível nos três. O que isto entrega de fato é assinatura sonora diferente,
# não proteção contra transcrição. Está aqui porque foi pedido sabendo disso.
MASCARA_NIVEIS = {
    "leve":   (0.10, "anull"),
    "medio":  (0.26, "equalizer=f=2400:width_type=o:width=1.4:g=-6"),
    "pesado": (0.45, "equalizer=f=2400:width_type=o:width=1.4:g=-9,"
                     "equalizer=f=3200:width_type=o:width=1:g=-6,tremolo=f=7:d=0.25"),
}


def _erro_ffmpeg(r):
    """Mensagem útil a partir de uma execução falha do ffmpeg.

    Os últimos 400 caracteres do stderr costumam ser só o cabeçalho (Input,
    Stream mapping, Metadata) e não dizem nada. Aqui a gente procura as linhas
    que realmente descrevem o erro; e um código de retorno NEGATIVO significa
    morte por sinal — 9 é o matador de falta de memória, que é o caso quando
    um criativo grande estoura o teto do container."""
    if r.returncode < 0:
        sinal = -r.returncode
        if sinal == 9:
            return ("o vídeo estourou a memória disponível na VPS "
                    "(processo morto). Tente um arquivo menor ou em 1080p.")
        return "processamento interrompido pelo sistema (sinal %d)" % sinal
    err = (r.stderr or b"").decode(errors="ignore")
    chaves = ("Error", "error", "Invalid", "No such", "Conversion failed",
              "Unable to", "not found", "Cannot", "failed")
    linhas = [l.strip() for l in err.splitlines()
              if l.strip() and any(k in l for k in chaves)]
    if linhas:
        return " | ".join(linhas[-3:])[:400]
    return err[-300:] or "falhou sem mensagem (código %d)" % r.returncode


# Palavras que disparam o efeito de caixa registradora. Só menção a dinheiro,
# renda e valores — é o que o usuário pediu marcar.
RE_DINHEIRO = re.compile(
    r"\b(dinheiro|renda|rendas|reais|real|salario|salarios|lucro|lucros|"
    r"faturamento|faturar|ganho|ganhos|ganhar|ganhei|ganha|pix|grana|mil|"
    r"centavos|pagamento|investimento|comissao|\d{2,})" ,
    re.I)


def _sem_acento(t):
    t = unicodedata.normalize("NFD", t or "")
    return "".join(c for c in t if not unicodedata.combining(c))


def _regex_palavras(lista):
    """Regex a partir da lista do usuario. Tres coisas que a comparacao literal
    nao resolvia e o usuario espera:

    - "numeros"/"valores"/"valor" nao sao palavras a procurar: viram a regra de
      valores numericos (dois digitos ou mais).
    - verbo casa por radical: quem escreve "ganhar" quer "ganhei", "ganhou",
      "ganha" — a locucao quase nunca usa o infinitivo.
    - substantivo casa no singular e no plural ("renda" pega "rendas").

    Expressao de varias palavras casa pela PRIMEIRA, que e quem da o instante.
    """
    NUMERICOS = {"numero", "numeros", "valor", "valores", "quantia", "quantias"}
    partes = []
    for item in re.split(r"[,;" + chr(10) + r"]", lista or ""):
        item = _sem_acento(item).strip().lower()
        if not item:
            continue
        p = item.split()[0]
        if len(p) < 2:
            continue
        if p in NUMERICOS:
            partes.append(r"\d{2,}")
        elif len(p) > 4 and p[-2:] in ("ar", "er", "ir"):
            # verbo: radical + qualquer terminacao (ganhar -> ganh + ei/ou/a)
            partes.append(re.escape(p[:-2]) + r"[a-z]*")
        else:
            # plural: casa/casas, mulher/mulheres e profissao/profissoes.
            # A fronteira no FIM e obrigatoria, senao "mil" dispara em
            # "militar" e "extra" em "extraordinario".
            raiz = re.escape(p[:-2]) + "(?:ao|oes)" if p.endswith("ao") else re.escape(p) + "(?:es|s)?"
            partes.append(raiz + r"\b")
    if not partes:
        return RE_DINHEIRO
    return re.compile(r"\b(" + "|".join(sorted(set(partes))) + r")", re.I)


def _preparar_efeito(origem, dest):
    """Arruma o som que veio de fora pra ele tocar NO instante da marcação.

    Arquivo de banco de efeitos quase sempre tem silêncio antes do ataque —
    décimos de segundo, às vezes um segundo inteiro. Como a gente posiciona o
    início do arquivo na marcação, esse silêncio vira atraso audível: a marca
    está certa e o som chega depois. Aqui a gente corta o silêncio inicial,
    padroniza pra estéreo 44,1 kHz e limita a 3s (efeito longo borra a fala)."""
    cmd = ["ffmpeg", "-v", "error", "-i", origem, "-t", "3",
           "-af", "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0,"
                  "aformat=channel_layouts=stereo:sample_rates=44100",
           dest, "-y"]
    try:
        if subprocess.run(cmd, capture_output=True, timeout=120).returncode == 0                 and os.path.exists(dest) and os.path.getsize(dest) > 1000:
            return True
    except Exception:
        pass
    # Se não deu pra tratar, melhor usar o arquivo cru que não usar nada.
    try:
        shutil.copy(origem, dest)
        return True
    except Exception:
        return False


def _som_dinheiro(dest, enviado=None):
    """Som de caixa registradora. Usa o asset da VPS se existir; senão
    sintetiza duas notas curtas de sino, que é o "cha-ching" reconhecível."""
    # 1º o som que o usuário enviou, 2º um asset fixo na VPS, 3º o sintetizado.
    pronto = None
    if enviado and os.path.exists(enviado):
        pronto = enviado
    else:
        for nome in ("money.wav", "money.mp3", "money.m4a"):
            cam = os.path.join(ASSETS_DIR, nome)
            if os.path.exists(cam):
                pronto = cam
                break
    if pronto and _preparar_efeito(pronto, dest):
        return True
    # Duas notas com decaimento exponencial (sino de caixa registradora). O
    # `sine` + `afade` saía a -21 dBFS, baixo demais pra ser ouvido sobre a
    # locução; com aevalsrc a amplitude é explícita e o pico fica em -3 dBFS.
    cmd = ["ffmpeg", "-v", "error",
           "-f", "lavfi", "-i",
           "aevalsrc='0.85*sin(2*PI*1318*t)*exp(-9*t)':d=0.12:s=44100",
           "-f", "lavfi", "-i",
           "aevalsrc='0.85*(sin(2*PI*1976*t)+0.5*sin(2*PI*2637*t))*exp(-4.5*t)':d=0.55:s=44100",
           "-filter_complex",
           "[0][1]concat=n=2:v=0:a=1,alimiter=limit=0.95,"
           "aformat=channel_layouts=stereo:sample_rates=44100[out]",
           "-map", "[out]", dest, "-y"]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=60).returncode == 0
    except Exception:
        return False


# Últimas marcações calculadas — só pra diagnóstico via /camouflage_marks.
_ULTIMAS_MARCAS = []


def _momentos_dinheiro(entrada, tmp, rx=None, ajuste=0.0, limite=40):
    """Segundos em que a locução fala de dinheiro/valores, via Whisper com
    tempo palavra a palavra. Marcações a menos de 1,2s uma da outra viram uma
    só — senão 'mil reais' dispararia o som duas vezes coladas."""
    wav = os.path.join(tmp, "fala.wav")
    r = subprocess.run(["nice", "-n", "10", "ffmpeg", "-v", "error", "-i", entrada,
                        "-vn", "-ac", "1", "-ar", "16000", wav, "-y"],
                       capture_output=True, timeout=900)
    if r.returncode != 0 or not os.path.exists(wav):
        return []
    if not TRANSCRIBE_LOCK.acquire(timeout=600):
        return []
    try:
        # SEM vad_filter aqui, de propósito. Ele corta os silêncios pra ganhar
        # tempo e depois remapeia os tempos pro áudio original — o segmento
        # volta certo, mas a palavra dentro dele sai adiantada, e o erro
        # acumula em vídeo com pausas. Pro efeito, o que importa é o instante
        # exato da palavra, então vale pagar o tempo a mais.
        segs, _ = model.transcribe(wav, language="pt", vad_filter=False,
                                   word_timestamps=True)
        marcas = []
        detalhe = []
        for seg in segs:
            for w in (seg.words or []):
                # sem acento: o Whisper devolve "salário", a lista é "salario"
                palavra = _sem_acento(w.word)
                if (rx or RE_DINHEIRO).search(palavra):
                    t = max(0.0, float(w.start) + ajuste)
                    if not marcas or t - marcas[-1] > 1.2:
                        marcas.append(t)
                        detalhe.append({"t": round(t, 2), "palavra": (w.word or "").strip(),
                                        "bruto": round(float(w.start), 2)})
                    if len(marcas) >= limite:
                        break
            if len(marcas) >= limite:
                break
        _ULTIMAS_MARCAS.clear()
        _ULTIMAS_MARCAS.extend(detalhe)
        print("[camuflagem] marcacoes: %s" % detalhe[:15], flush=True)
        return marcas
    except Exception as e:
        print("[camuflagem] transcricao do efeito falhou: %s" % e, flush=True)
        return []
    finally:
        TRANSCRIBE_LOCK.release()
        if os.path.exists(wav):
            os.remove(wav)


def _mascara_voz_volume(nivel, f):
    """Volume do fundo e filtro extra na voz, já com o ajuste fino da barra."""
    vol, voz = MASCARA_NIVEIS.get(nivel) or MASCARA_NIVEIS["leve"]
    return vol * (0.7 + 0.6 * f), voz


def _mascara_voz_arquivo(entrada, fundo, saida, nivel, f):
    """Mesma máscara, mas com um áudio de fundo enviado pelo usuário (já em
    loop, vindo como entrada `fundo` do ffmpeg) no lugar do murmúrio
    sintetizado. Filtra na banda da voz do mesmo jeito — fora dela o fundo só
    suja o áudio sem esconder nada."""
    vol, voz = _mascara_voz_volume(nivel, f)
    return (
        "[%s]highpass=f=250,lowpass=f=3600,volume=%.3f,"
        "aformat=channel_layouts=stereo[mbab];"
        "[%s]%s[mvf];"
        "[mvf][mbab]amix=inputs=2:duration=first:normalize=0[%s]"
        % (fundo, vol, entrada, voz, saida)
    )


def _mascara_voz(entrada, saida, nivel, f):
    """Murmúrio de multidão sintetizado da PRÓPRIA locução: cópias dela
    invertidas, deslocadas e com tempo alterado, somadas e filtradas pra banda
    da voz. Soa como gente falando ao fundo (o ouvido humano descarta isso bem)
    e é o tipo de ruído que mais atrapalha reconhecedor automático.
    `f` (0,1–1,0) é o ajuste fino dentro do nível: ±30% no volume do murmúrio."""
    vol, voz = _mascara_voz_volume(nivel, f)
    return (
        "[%s]asplit=4[mv][mb1][mb2][mb3];"
        "[mb1]areverse,adelay=0|120[mr1];"
        "[mb2]areverse,atempo=0.93,adelay=380|500[mr2];"
        "[mb3]atempo=1.07,areverse,adelay=820|640[mr3];"
        "[mr1][mr2][mr3]amix=inputs=3:duration=first:normalize=1,"
        "highpass=f=250,lowpass=f=3600,volume=%.3f[mbab];"
        "[mv]%s[mvf];"
        "[mvf][mbab]amix=inputs=2:duration=first:normalize=0[%s]"
        % (entrada, vol, voz, saida)
    )


# Jobs em memória: id -> {"status": "rodando|pronto|erro", "erro": str}. O
# processo é único (gunicorn com 1 worker), então dict simples basta.
CAMUFLAGEM_JOBS = {}
CAMUFLAGEM_JOBS_LOCK = threading.Lock()


# Campos de metadado que o usuario pode escrever. O arquivo sempre sai limpo
# (-map_metadata -1); isto grava por cima, so o que foi pedido.
METADATA_OK = {"title", "artist", "album", "comment", "description", "author",
               "copyright", "genre", "date", "creation_time", "encoder", "language"}


def _args_metadata(d):
    args = []
    for chave, valor in (d or {}).items():
        c = str(chave or "").strip().lower()
        if c not in METADATA_OK:
            continue
        v = str(valor if valor is not None else "").strip()[:200]
        if not v:
            continue
        # Quebra de linha dentro de metadado quebra o container.
        v = v.replace(chr(10), " ").replace(chr(13), " ")
        args += ["-metadata", "%s=%s" % (c, v)]
    return args


def _job_set(jid, **campos):
    with CAMUFLAGEM_JOBS_LOCK:
        j = CAMUFLAGEM_JOBS.setdefault(jid, {})
        j.update(campos)
        # não deixa a memória crescer pra sempre
        if len(CAMUFLAGEM_JOBS) > 200:
            for k in list(CAMUFLAGEM_JOBS)[:100]:
                CAMUFLAGEM_JOBS.pop(k, None)


def _camuflar(body):
    """Faz o trabalho todo. Devolve (payload, http_status). Roda numa thread —
    nada aqui pode tocar em `request` (não há contexto de requisição)."""
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return ({"error": "storage não configurado no servidor"}, 500)

    bucket = body.get("bucket") or "camuflagem"
    inp = body.get("input_path")
    outp = body.get("output_path")
    if not inp or not outp:
        return ({"error": "input_path/output_path ausentes"}, 400)

    kind = "image" if str(body.get("kind") or "video") == "image" else "video"
    cta_path = body.get("cta_path") or None
    inten = _clamp(body.get("intensity"), 1, 10, 5)
    f = inten / 10.0   # 0,1 – 1,0

    entrada_on = _bool(body.get("entry_layer"))
    saida_on = _bool(body.get("exit_layer"))
    blindagem = _bool(body.get("invisible_shield"))
    pulsos = _bool(body.get("pulses"))
    cromatica = _bool(body.get("chroma"))
    contexto = _bool(body.get("safe_context"))
    audio_shield = _bool(body.get("audio_shield"))
    white_audio = _bool(body.get("white_audio"))
    voice_mask = _bool(body.get("voice_mask"))
    voice_mask_level = str(body.get("voice_mask_level") or "leve")
    bg_path = body.get("bg_path") or None
    money_sfx = _bool(body.get("money_sfx"))
    money_vol = _clamp(body.get("money_sfx_volume"), 1, 10, 6) / 10.0
    money_words = str(body.get("money_sfx_words") or "")
    # Ajuste fino em décimos de segundo (-10 = 1s antes, +20 = 2s depois).
    money_ajuste = _clamp(body.get("money_sfx_offset"), -10, 20, 0) / 10.0
    sfx_path = body.get("sfx_path") or None
    # Cauda preta e muda no fim (minutos -> segundos). 0 = desligada.
    cauda = _clamp(body.get("tail_seconds"), 0, 900, 0)
    # Metadados escritos no lugar dos originais (que sempre saem com -map_metadata -1).
    metadados = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}

    if not CAMUFLAGEM_LOCK.acquire(timeout=180):
        return ({"error": "processador ocupado — tente de novo em instantes"}, 503)

    tempos = {}
    tmp = tempfile.mkdtemp(prefix="camuf_")
    ext = os.path.splitext(inp)[1].lower() or (".jpg" if kind == "image" else ".mp4")
    entrada = os.path.join(tmp, "in" + ext)
    saida = os.path.join(tmp, "out" + (ext if kind == "image" else ".mp4"))
    try:
        t0 = time.time()
        _storage_baixar(bucket, inp, entrada)
        tempos["baixar"] = round(time.time() - t0, 1)
        w, h, dur = _ffprobe(entrada)

        # Teto de 1080p: criativo de anuncio nao ganha nada acima disso e o
        # encode custa por PIXEL — um 4K leva ~4x mais tempo que o mesmo em
        # 1080p. So reduz, nunca amplia.
        escala = min(1.0, 1080.0 / min(w, h), 1920.0 / max(w, h))
        if kind == "video" and escala < 0.999:
            w = max(2, int(w * escala) // 2 * 2)
            h = max(2, int(h * escala) // 2 * 2)

        # Sobreposição (CTA do usuário ou quadro padrão) — só baixa se for usar.
        precisa_ov = entrada_on or saida_on or contexto
        ov = os.path.join(tmp, "ov.png")
        if precisa_ov:
            if cta_path:
                try:
                    _storage_baixar(bucket, cta_path, ov)
                except Exception:
                    _overlay_padrao(ov, w, h, entrada)
            else:
                _overlay_padrao(ov, w, h, entrada)
            if not os.path.exists(ov):
                precisa_ov = entrada_on = saida_on = contexto = False

        # Áudio de fundo da máscara de voz (opcional). Se o download falhar,
        # a máscara cai no murmúrio sintetizado em vez de quebrar o job.
        bg = None
        if voice_mask and bg_path and kind == "video":
            bg = os.path.join(tmp, "bg" + (os.path.splitext(bg_path)[1].lower() or ".mp3"))
            try:
                _storage_baixar(bucket, bg_path, bg)
            except Exception:
                bg = None

        # Som do efeito enviado pelo usuário (opcional).
        sfx_env = None
        if money_sfx and sfx_path and kind == "video":
            sfx_env = os.path.join(tmp, "sfx" + (os.path.splitext(sfx_path)[1].lower() or ".mp3"))
            try:
                _storage_baixar(bucket, sfx_path, sfx_env)
            except Exception:
                sfx_env = None

        # --- filtros base de vídeo (valem pra imagem também) ---
        base = []
        if kind == "video" and escala < 0.999:
            base.append("scale=%d:%d:flags=fast_bilinear" % (w, h))
        if cromatica:
            base.append("hue=h=%.2f:s=%.3f" % (1.5 + 6.0 * f, 1.0 + 0.06 * f))
        if blindagem:
            base.append("noise=alls=%d:allf=t+u" % int(round(2 + 10 * f)))
        if pulsos and kind == "video":
            base.append("eq=brightness='%.4f*sin(2*PI*t/2.6)':eval=frame" % (0.006 + 0.022 * f))
        vchain = ",".join(base) if base else "null"

        # --- cadeia de sobreposições ---
        chain = ["[0:v]%s,format=yuv420p[v0]" % vchain]
        cur = "v0"
        if precisa_ov:
            # Poucos quadros: o suficiente pra mudar o início/fim do arquivo,
            # curto demais pra alguém enxergar como "tela estranha".
            dur_camada = 0.10 + 0.14 * f
            alvos = []
            if entrada_on:
                alvos.append(("full", "between(t,0,%.2f)" % dur_camada if kind == "video" else None))
            if saida_on and kind == "video" and dur > dur_camada:
                alvos.append(("full", "between(t,%.2f,%.2f)" % (max(0.0, dur - dur_camada), dur + 1)))
            if contexto:
                alvos.append(("full", "between(t,0,%.2f)" % (0.10 + 0.10 * f) if kind == "video" else None))
                alvos.append(("mark", None))

            chain.append("[1:v]scale=%d:%d:force_original_aspect_ratio=increase,"
                         "crop=%d:%d,setsar=1,format=rgba[ovbase]" % (w, h, w, h))
            n = len(alvos)
            rotulos = ["ovc%d" % i for i in range(n)]
            if n == 1:
                chain.append("[ovbase]null[%s]" % rotulos[0])
            else:
                chain.append("[ovbase]split=%d%s" % (n, "".join("[%s]" % r for r in rotulos)))

            for i, (tipo, enable) in enumerate(alvos):
                src = rotulos[i]
                if tipo == "full":
                    chain.append("[%s]colorchannelmixer=aa=0.92[ovp%d]" % (src, i))
                    pos = "0:0"
                else:
                    chain.append("[%s]scale=%d:-1,format=rgba,colorchannelmixer=aa=%.3f[ovp%d]"
                                 % (src, max(64, w // 5), 0.06 + 0.07 * f, i))
                    pos = "W-w-%d:H-h-%d" % (max(8, w // 40), max(8, h // 40))
                en = ":enable='%s'" % enable if enable else ""
                chain.append("[%s][ovp%d]overlay=%s%s[v%d]" % (cur, i, pos, en, i + 1))
                cur = "v%d" % (i + 1)

        # ---------------- IMAGEM ----------------
        if kind == "image":
            gif = ext == ".gif"
            cmd = ["ffmpeg", "-i", entrada]
            if precisa_ov:
                cmd += ["-i", ov]
            cmd += ["-filter_complex", ";".join(chain), "-map", "[%s]" % cur, "-map_metadata", "-1"]
            cmd += ["-loop", "0"] if gif else ["-frames:v", "1"]
            cmd += [saida, "-y"]
            r = subprocess.run(cmd, capture_output=True, timeout=900)
            if r.returncode != 0 or not os.path.exists(saida):
                return ({"error": _erro_ffmpeg(r)}, 500)
            tipos = {".gif": "image/gif", ".png": "image/png", ".webp": "image/webp"}
            _storage_subir(bucket, outp, saida, content_type=tipos.get(ext, "image/jpeg"))
            _storage_apagar(bucket, inp)
            if cta_path:
                _storage_apagar(bucket, cta_path)
            return ({"ok": True}, 200)

        # ---------------- VÍDEO ----------------
        tem_audio = _tem_audio(entrada)

        # Máscara de voz em passada PRÓPRIA. A `areverse` só produz som depois
        # de ler o áudio inteiro; se ela rodasse junto com o vídeo, o ffmpeg
        # empilharia todos os pacotes de vídeo na memória esperando o primeiro
        # pacote de áudio — e num criativo de 11 Mbps isso mata o processo.
        # Gerando o áudio sozinho primeiro, a memória fica limitada ao áudio.
        audio_pronto = None
        if tem_audio and (voice_mask or money_sfx):
            audio_pronto = os.path.join(tmp, "amask.m4a")
            ac = []
            if audio_shield:
                af = _filtro_audio(0.02 + 0.06 * f, 1.0, 0.0, 0.0)
                af = af + ",equalizer=f=%d:width_type=o:width=2:g=%.2f" % (
                    int(1800 + 900 * f), -(0.5 + 1.0 * f))
                ac.append("[0:a]%s[a0]" % af)
            else:
                ac.append("[0:a]anull[a0]")
            cmd_a = ["nice", "-n", "10", "ffmpeg", "-threads", "1", "-i", entrada]
            idx_a = 1
            if voice_mask:
                if bg:
                    cmd_a += ["-stream_loop", "-1", "-t", "%.2f" % max(dur or 30, 1), "-i", bg]
                    ac.append(_mascara_voz_arquivo("a0", "%d:a" % idx_a, "am", voice_mask_level, f))
                    idx_a += 1
                else:
                    ac.append(_mascara_voz("a0", "am", voice_mask_level, f))
            else:
                ac.append("[a0]anull[am]")
            saida_a = "am"

            # Efeito de caixa registradora nas menções a dinheiro/valores. As
            # marcações vêm do Whisper (tempo palavra a palavra); o som é uma
            # cópia por marcação, atrasada pro instante certo e somada por cima.
            if money_sfx:
                t0m = time.time()
                marcas = _momentos_dinheiro(entrada, tmp, _regex_palavras(money_words),
                                            money_ajuste)
                sfx = os.path.join(tmp, "cha.wav")
                if marcas and _som_dinheiro(sfx, sfx_env):
                    cmd_a += ["-i", sfx]
                    si = idx_a
                    idx_a += 1
                    n = len(marcas)
                    rot = ["sfx%d" % k for k in range(n)]
                    if n == 1:
                        ac.append("[%d:a]anull[%s]" % (si, rot[0]))
                    else:
                        ac.append("[%d:a]asplit=%d%s" % (si, n, "".join("[%s]" % r for r in rot)))
                    atrasados = []
                    for k, t in enumerate(marcas):
                        ms = int(round(t * 1000))
                        ac.append("[%s]adelay=%d|%d,volume=%.2f[d%d]" % (rot[k], ms, ms, money_vol, k))
                        atrasados.append("[d%d]" % k)
                    if n > 1:
                        ac.append("%samix=inputs=%d:duration=longest:normalize=0[chas]"
                                  % ("".join(atrasados), n))
                    else:
                        ac.append("%sanull[chas]" % atrasados[0])
                    ac.append("[am][chas]amix=inputs=2:duration=first:normalize=0[amx]")
                    saida_a = "amx"
                tempos["marcacoes"] = round(time.time() - t0m, 1)
                tempos["mencoes"] = len(marcas)

            cmd_a += ["-filter_complex", ";".join(ac), "-map", "[%s]" % saida_a,
                      "-c:a", "aac", "-b:a", "192k", audio_pronto, "-y"]
            t0 = time.time()
            ra = subprocess.run(cmd_a, capture_output=True, timeout=1800)
            tempos["mascara"] = round(time.time() - t0, 1)
            if ra.returncode != 0 or not os.path.exists(audio_pronto):
                print("[camuflagem] mascara falhou (rc=%d) %s"
                      % (ra.returncode, (ra.stderr or b"").decode(errors="ignore")[-2000:]), flush=True)
                return ({"error": _erro_ffmpeg(ra)}, 500)

        # A VPS tem UM núcleo. Sem `nice`, o ffmpeg monopoliza esse núcleo
        # durante todo o encode e a máquina inteira para de responder — nem o
        # /health passa, e parece que travou. Com prioridade baixa, o vídeo
        # demora um pouco mais e todo o resto continua atendendo.
        cmd = ["nice", "-n", "10", "ffmpeg", "-threads", "1", "-i", entrada]
        idx = 1
        if precisa_ov:
            cmd += ["-i", ov]
            idx += 1
        am_idx = None
        if audio_pronto:
            cmd += ["-i", audio_pronto]
            am_idx = idx
            idx += 1
        wa_idx = None
        if white_audio and tem_audio:
            cmd += _white_audio_entrada(dur or 30)
            wa_idx = idx
            idx += 1

        achain = []
        alab = "a0"   # rótulo da faixa principal no fim da cadeia de áudio
        if tem_audio and am_idx is not None:
            # Já vem mascarada (e blindada) da passada anterior: só copiar.
            achain.append("[%d:a]anull[a0]" % am_idx)
        elif tem_audio:
            if audio_shield:
                # Desvio imperceptível: no máximo ~0,08 semitom (8 cents, abaixo
                # do que o ouvido percebe) e um ombro de ±1,5dB. O suficiente pra
                # mudar a impressão digital do áudio sem mexer na voz.
                af = _filtro_audio(0.02 + 0.06 * f, 1.0, 0.0, 0.0)
                af = af + ",equalizer=f=%d:width_type=o:width=2:g=%.2f" % (
                    int(1800 + 900 * f), -(0.5 + 1.0 * f))
                achain.append("[0:a]%s[a0]" % af)
            else:
                achain.append("[0:a]anull[a0]")
        # Vale pros dois caminhos acima — com ou sem máscara, a pista
        # alternativa entra igual.
        if tem_audio and wa_idx is not None:
            achain.append("[%d:a]volume=0.9,aformat=channel_layouts=stereo[a1]" % wa_idx)

        if cauda > 0 and kind == "video":
            # tpad repete o ultimo quadro OU preenche com cor; aqui, preto.
            # O audio ganha silencio do mesmo tamanho, senao o -shortest corta a
            # cauda inteira de volta.
            chain.append("[%s]tpad=stop_mode=add:stop_duration=%.2f:color=black[vcauda]" % (cur, cauda))
            cur = "vcauda"
            if tem_audio:
                achain.append("[%s]apad=pad_dur=%.2f[acauda]" % (alab, cauda))
                alab = "acauda"
                if wa_idx is not None:
                    achain.append("[a1]apad=pad_dur=%.2f[a1cauda]" % cauda)

        cmd += ["-filter_complex", ";".join(chain + achain), "-map", "[%s]" % cur]
        if tem_audio:
            cmd += ["-map", "[%s]" % alab]
            if wa_idx is not None:
                alt = "a1cauda" if (cauda > 0 and kind == "video") else "a1"
                cmd += ["-map", "[%s]" % alt, "-shortest"]
        cmd += ["-map_metadata", "-1"]
        cmd += _args_metadata(metadados)
        cmd += ["-c:v", "libx264", "-preset", "superfast", "-crf", "23",
                "-pix_fmt", "yuv420p", "-threads", "1"]
        fps = _fps(entrada)
        if fps:
            # CFR: sem isso, um fonte VFR sai com timestamps que vários players
            # de desktop interpretam como vídeo acelerado.
            cmd += ["-fps_mode", "cfr", "-r", "%.4f" % fps, "-video_track_timescale", "90000"]
        if tem_audio:
            cmd += ["-c:a", "aac", "-b:a", "192k", "-disposition:a:0", "default"]
            if wa_idx is not None:
                cmd += ["-metadata:s:a:1", "title=alt", "-disposition:a:1", "0"]
        cmd += ["-movflags", "+faststart", saida, "-y"]

        t0 = time.time()
        r = subprocess.run(cmd, capture_output=True, timeout=3600)
        tempos["ffmpeg"] = round(time.time() - t0, 1)
        if r.returncode != 0 or not os.path.exists(saida):
            print("[camuflagem] ffmpeg falhou (rc=%d) %s"
                  % (r.returncode, (r.stderr or b"").decode(errors="ignore")[-4000:]), flush=True)
            return ({"error": _erro_ffmpeg(r)}, 500)
        t0 = time.time()
        _storage_subir(bucket, outp, saida)
        tempos["subir"] = round(time.time() - t0, 1)
        print("[camuflagem] %s %dx%d %.0fs -> %s" % (kind, w, h, dur, tempos), flush=True)
        _storage_apagar(bucket, inp)
        if cta_path:
            _storage_apagar(bucket, cta_path)
        if bg_path:
            _storage_apagar(bucket, bg_path)
        if sfx_path:
            _storage_apagar(bucket, sfx_path)
        return ({"ok": True, "tempos": tempos}, 200)
    except subprocess.TimeoutExpired:
        return ({"error": "processamento excedeu o tempo limite"}, 504)
    except Exception as e:
        return ({"error": "falha: %s" % e}, 500)
    finally:
        CAMUFLAGEM_LOCK.release()
        shutil.rmtree(tmp, ignore_errors=True)


@app.route("/camouflage", methods=["POST"])
def camouflage():
    key = request.args.get("key") or (request.get_json(silent=True) or {}).get("key")
    if APIKEY and key != APIKEY:
        return jsonify(error="nao autorizado"), 401
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return jsonify(error="storage não configurado no servidor"), 500

    body = request.get_json(silent=True) or {}

    # Modo assíncrono (padrão do app): responde na hora com um job_id e roda o
    # ffmpeg numa thread. Vídeo grande com reencode passa MUITO do tempo limite
    # de uma função serverless — quem espera é o navegador, consultando o status.
    if _bool(body.get("async"), True):
        jid = uuid.uuid4().hex
        _job_set(jid, status="rodando", erro=None)

        def _rodar():
            try:
                payload, status = _camuflar(body)
                if status == 200 and payload.get("ok"):
                    _job_set(jid, status="pronto", tempos=payload.get("tempos") or {})
                else:
                    _job_set(jid, status="erro", erro=str(payload.get("error") or "falha"))
            except Exception as e:
                _job_set(jid, status="erro", erro=f"falha: {e}")

        threading.Thread(target=_rodar, daemon=True).start()
        return jsonify(ok=True, job_id=jid), 202

    payload, status = _camuflar(body)
    return jsonify(**payload), status


@app.route("/camouflage_marks", methods=["POST"])
def camouflage_marks():
    """Diagnóstico: devolve palavra + segundo de cada gatilho, sem processar
    vídeo nenhum. Serve pra conferir a sincronia sem precisar rodar o job
    inteiro e ouvir o resultado."""
    key = request.args.get("key")
    if APIKEY and key != APIKEY:
        return jsonify(error="nao autorizado"), 401
    body = request.get_json(silent=True) or {}
    bucket = body.get("bucket") or "camuflagem"
    inp = body.get("input_path")
    if not inp:
        return jsonify(error="input_path ausente"), 400
    tmp = tempfile.mkdtemp(prefix="marcas_")
    try:
        ent = os.path.join(tmp, "in" + (os.path.splitext(inp)[1].lower() or ".mp4"))
        _storage_baixar(bucket, inp, ent)
        t0 = time.time()
        _momentos_dinheiro(ent, tmp, _regex_palavras(str(body.get("money_sfx_words") or "")),
                           _clamp(body.get("money_sfx_offset"), -10, 20, 0) / 10.0)
        return jsonify(ok=True, marcas=list(_ULTIMAS_MARCAS),
                       segundos=round(time.time() - t0, 1))
    except Exception as e:
        return jsonify(error="falha: %s" % e), 500
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.route("/camouflage_status", methods=["GET"])
def camouflage_status():
    key = request.args.get("key")
    if APIKEY and key != APIKEY:
        return jsonify(error="nao autorizado"), 401
    jid = request.args.get("job") or ""
    with CAMUFLAGEM_JOBS_LOCK:
        j = dict(CAMUFLAGEM_JOBS.get(jid) or {})
    if not j:
        return jsonify(error="job desconhecido"), 404
    return jsonify(ok=True, status=j.get("status"), erro=j.get("erro"), tempos=j.get("tempos") or {})



# ===================== MONTADOR DE CRIATIVOS =====================
# Recebe: locução (áudio pronto), roteiro com marcações, clipes de b-roll,
# fonte e estilo. Devolve: o vídeo montado.
#
# A espinha é o ÁUDIO: ele define a duração de tudo. O Whisper dá o tempo de
# cada palavra falada; as marcações do roteiro são ancoradas nesses tempos, e
# cada trecho de b-roll ocupa o intervalo entre uma marcação e a seguinte.

# ————————————————————————————————————————————————————————————
# TEMPLATES DE EDICAO — o "jeito" do video, num lugar so. O front manda
# template="produzido" e a montagem usa estes valores no lugar dos fixos.
# Template novo = entrada nova aqui (e o rotulo em lib/criativos-templates.ts).
#   zoom            : quanto o b-roll aproxima ao longo do trecho (0 = parado)
#   transicao       : como cada b-roll entra (corte | fade | flash)
#   intervalo_broll : (min, max) segundos por b-roll — marca o ritmo do corte
#   legenda_estilo  : palavra | destaque | bloco
#   legenda_destaque: cor da palavra em destaque
# ————————————————————————————————————————————————————————————
TEMPLATES = {
    "ugc_cru": {
        "zoom": "punch", "zoom_forca": 0.07, "transicao": "corte",
        "intervalo_broll": (2.0, 3.5),
        "legenda_estilo": "palavra", "legenda_destaque": "#FFFF00",
    },
    "produzido": {
        # alternado: um trecho fecha, o próximo abre. É o que tira a cara de
        # montagem automática sem custar um filtro a mais.
        "zoom": "alternado", "zoom_forca": 0.10, "transicao": "fade",
        "intervalo_broll": (3.0, 5.0),
        "legenda_estilo": "destaque", "legenda_destaque": "#FF4500",
    },
    "vsl_agressivo": {
        "zoom": "punch", "zoom_forca": 0.14, "transicao": "flash",
        "intervalo_broll": (1.5, 2.5),
        "legenda_estilo": "bloco", "legenda_destaque": "#FFFFFF",
    },
}
TEMPLATE_PADRAO = "ugc_cru"


def _template(nome, proprio=None):
    """O jeito do vídeo.

    Três prontos, e o "proprio": um dicionário vindo do site com os mesmos
    campos, pra quem quer o estilo dele e não um dos três."""
    base = dict(TEMPLATES.get(str(nome or ""), TEMPLATES[TEMPLATE_PADRAO]))
    if not isinstance(proprio, dict):
        return base
    zoom = str(proprio.get("zoom") or base["zoom"])
    if zoom not in ("nenhum", "in", "out", "punch", "alternado"):
        zoom = base["zoom"]
    base["zoom"] = zoom
    base["zoom_forca"] = _clamp(proprio.get("zoom_forca"), 0.02, 0.40,
                                base.get("zoom_forca", ZOOM_FORCA))
    transicao = str(proprio.get("transicao") or base["transicao"])
    base["transicao"] = (transicao if transicao in ("corte", "fade", "flash")
                         or transicao in TRANSICOES_CRUZADAS else base["transicao"])
    estilo = str(proprio.get("legenda_estilo") or base["legenda_estilo"])
    base["legenda_estilo"] = estilo if estilo in ("palavra", "destaque", "bloco") else base["legenda_estilo"]
    cor = str(proprio.get("legenda_destaque") or "")
    if re.fullmatch(r"#?[0-9a-fA-F]{6}", cor):
        base["legenda_destaque"] = cor if cor.startswith("#") else "#" + cor
    # Ritmo: o site manda os dois lados em segundos; o menor nunca passa o maior.
    rit = proprio.get("intervalo_broll")
    if isinstance(rit, (list, tuple)) and len(rit) == 2:
        a = _clamp(rit[0], 0.6, 20.0, base["intervalo_broll"][0])
        b = _clamp(rit[1], 0.6, 20.0, base["intervalo_broll"][1])
        base["intervalo_broll"] = (min(a, b), max(a, b))
    return base


RE_ASS_TAGS = re.compile(r"\{[^}]*\}")
# "$broll3" usa o clipe inteiro; "$broll3@1:00-1:02" usa so aquele pedaco.
RE_MARCA_CLIPE = re.compile(r"\$([\w-]+)(@[\d:.,]+(?:\s*(?:-|a|ate|até)\s*[\d:.,]+)?)?")
RE_MARCA_PASTA = re.compile(r"\[broll:\s*([\w-]+)(?:\s*x(\d+))?\s*\]", re.I)


def _palavras_da_locucao(wav):
    """Palavras faladas com tempo, do próprio áudio da locução."""
    if not TRANSCRIBE_LOCK.acquire(timeout=900):
        raise RuntimeError("transcritor ocupado")
    try:
        segs, _ = model.transcribe(wav, language="pt", vad_filter=False,
                                   word_timestamps=True)
        out = []
        for seg in segs:
            for w in (seg.words or []):
                t = (w.word or "").strip()
                if t:
                    out.append({"t": t, "ini": float(w.start), "fim": float(w.end)})
        return out
    finally:
        TRANSCRIBE_LOCK.release()


def _normaliza(p):
    p = _sem_acento(p or "").lower()
    return re.sub(r"[^a-z0-9]", "", p)


def _segundos_do_tempo(txt):
    """'1:02', '01:02', '62' ou '62.5' -> segundos. None se nao der pra ler."""
    txt = str(txt or "").strip()
    if not txt:
        return None
    try:
        if ":" in txt:
            total = 0.0
            for parte in txt.split(":"):
                total = total * 60 + float(parte.replace(",", "."))
            return total
        return float(txt.replace(",", "."))
    except ValueError:
        return None


def _janela_da_marca(bruto):
    """O pedaco do clipe pedido na marcacao: "$broll3@1:00-1:02".

    O mesmo arquivo citado duas vezes com janelas diferentes vira duas cenas
    diferentes — e a tecnica que o editor usa pra nao precisar de dois clipes.
    Sem janela, devolve (None, None) e quem decide e o sistema."""
    if not bruto or "@" not in bruto:
        return (None, None)
    pedaco = bruto.split("@", 1)[1]
    partes = re.split(r"\s*(?:-|até|ate|a)\s*", pedaco, maxsplit=1)
    ini = _segundos_do_tempo(partes[0])
    fim = _segundos_do_tempo(partes[1]) if len(partes) > 1 else None
    if ini is None:
        return (None, None)
    if fim is not None and fim <= ini:
        fim = None
    return (max(0.0, ini), fim)


def _plano_do_roteiro(roteiro, palavras):
    """Liga cada marcação do roteiro ao instante em que ela acontece no áudio.

    A marcação vive entre palavras do roteiro. Então a gente conta quantas
    palavras vêm ANTES dela e procura essa mesma posição na transcrição — a
    locução é o roteiro lido em voz alta, então as duas sequências batem quase
    palavra a palavra. Usar a posição (e não o texto todo) aguenta o Whisper
    trocar uma palavra ou outra."""
    plano = []
    contador = 0
    for linha in (roteiro or "").splitlines():
        pos = 0
        for m in re.finditer(r"\$[\w-]+(?:@[\d:.,]+(?:\s*(?:-|a|ate|até)\s*[\d:.,]+)?)?|\[broll:[^\]]*\]", linha):
            antes = linha[pos:m.start()]
            contador += len([w for w in re.split(r"\s+", antes) if _normaliza(w)])
            alvo = min(contador, len(palavras) - 1) if palavras else 0
            quando = palavras[alvo]["ini"] if palavras else 0.0
            txt = m.group(0)
            mc = RE_MARCA_CLIPE.fullmatch(txt)
            mp = RE_MARCA_PASTA.fullmatch(txt)
            if mc:
                jini, jfim = _janela_da_marca(mc.group(2))
                plano.append({"quando": quando, "tipo": "clipe", "alvo": mc.group(1),
                              "n": 1, "janela_ini": jini, "janela_fim": jfim})
            elif mp:
                plano.append({"quando": quando, "tipo": "pasta", "alvo": mp.group(1),
                              "n": max(1, min(int(mp.group(2) or 1), 6))})
            pos = m.end()
        resto = linha[pos:]
        contador += len([w for w in re.split(r"\s+", resto) if _normaliza(w)])
    plano.sort(key=lambda x: x["quando"])
    return plano


def _melhor_trecho(caminho, dur_alvo, tmp, idx):
    """Onde cortar o clipe. Sem julgar o conteúdo — o que dá pra medir é
    nitidez e movimento. Descarta as pontas (câmera sendo ligada/guardada),
    pontua janelas e devolve o início da melhor. Nitidez pesa o dobro: clipe
    tremido estraga o criativo, clipe parado só fica sem graça."""
    d = _duracao(caminho)
    if d <= dur_alvo + 0.6:
        return 0.0
    borda = min(0.5, d * 0.08)
    inicio, fim = borda, d - borda - dur_alvo
    if fim <= inicio:
        return max(0.0, (d - dur_alvo) / 2)

    def medir(t, filtro, chave):
        cmd = ["nice", "-n", "10", "ffmpeg", "-hide_banner", "-ss", "%.2f" % t,
               "-t", "%.2f" % min(1.0, dur_alvo), "-i", caminho, "-an",
               "-vf", filtro, "-f", "null", "-"]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=120)
            vals = re.findall(chave + r"=([0-9.]+)", r.stderr.decode(errors="ignore"))
            vals = [float(v) for v in vals]
            return sum(vals) / len(vals) if vals else 0.0
        except Exception:
            return 0.0

    candidatos = [inicio + (fim - inicio) * k / 4.0 for k in range(5)]
    melhor, nota_melhor = candidatos[0], -1
    for t in candidatos:
        mov = medir(t, "scale=160:-2,format=gray,signalstats,metadata=print", "YDIF")
        nit = medir(t, "scale=160:-2,format=gray,convolution='0 -1 0 -1 4 -1 0 -1 0',"
                       "signalstats,metadata=print", "YAVG")
        nota = nit * 2 + mov
        if nota > nota_melhor:
            melhor, nota_melhor = t, nota
    return melhor


ZOOM_FORCA = 0.12
TRANSICAO_DUR = 0.18


# Transicoes que precisam dos DOIS clipes na tela ao mesmo tempo.
#
# As de sempre (corte, fade, flash) sao feitas dentro de cada pedaco e os
# pedacos sao colados sem recomprimir — rapido. Estas aqui obrigam a cruzar um
# pedaco com o outro, entao o video inteiro passa por uma recompressao. E o
# preco: render bem mais demorado. So entram quando o usuario pede.
#
# O valor e o nome que o xfade do ffmpeg conhece, mais quanto dura o cruzamento.
TRANSICOES_CRUZADAS = {
    "whip":     ("hblur", 0.25),      # borrao lateral, o "chicote"
    "slide":    ("slideleft", 0.30),  # o proximo empurra o anterior
    "zoom":     ("zoomin", 0.35),     # estoura e entra no proximo
    "glitch":   ("pixelize", 0.25),   # quadrados, falha de sinal
    "dissolve": ("fade", 0.30),       # um vira o outro
}
# Corte seco dentro de uma cadeia cruzada: 0,04s e pouco mais de um quadro, o
# olho nao ve. Zero nao serve — o xfade exige duracao maior que zero.
CRUZADA_CORTE = ("fade", 0.04)
CRUZADA_FADE = ("fadeblack", 0.25)
CRUZADA_FLASH = ("fadewhite", 0.20)


def _cruzamento(nome):
    """Como esta transicao se comporta numa cadeia cruzada."""
    nome = str(nome or "corte")
    if nome in TRANSICOES_CRUZADAS:
        return TRANSICOES_CRUZADAS[nome]
    if nome == "fade":
        return CRUZADA_FADE
    if nome == "flash":
        return CRUZADA_FLASH
    return CRUZADA_CORTE


def _precisa_cruzar(trechos):
    """Alguem pediu transicao que exige os dois clipes juntos?

    O primeiro trecho nao conta: ele nao tem com quem cruzar."""
    for tr in trechos[1:]:
        if str(tr.get("transicao") or "") in TRANSICOES_CRUZADAS:
            return True
    return False


def _cadeia_xfade(partes, duracoes, trechos):
    """A cadeia de xfade que emenda os pedacos, e a duracao final.

    Cada pedaco i foi gravado com a sobra do cruzamento que vem DEPOIS dele.
    O deslocamento de cada emenda e sempre "onde a cadeia esta agora, menos a
    duracao do cruzamento" — o que faz a conta fechar exatamente na duracao da
    locucao no fim."""
    if len(partes) == 1:
        return "[0:v]null[vmix]", duracoes[0]
    passos = []
    atual = "0:v"
    acumulado = duracoes[0] + _cruzamento(trechos[1].get("transicao"))[1]
    for i in range(1, len(partes)):
        tipo, dur = _cruzamento(trechos[i].get("transicao"))
        deslocamento = max(0.0, acumulado - dur)
        saida = "x%d" % i
        passos.append("[%s][%d:v]xfade=transition=%s:duration=%.3f:offset=%.3f[%s]"
                      % (atual, i, tipo, dur, deslocamento, saida))
        # O proximo pedaco carrega a sobra do cruzamento seguinte.
        proxima = (_cruzamento(trechos[i + 1].get("transicao"))[1]
                   if i + 1 < len(partes) else 0.0)
        acumulado = acumulado + (duracoes[i] + proxima) - dur
        atual = saida
    passos.append("[%s]null[vmix]" % atual)
    return ";".join(passos), acumulado


PUNCH_DUR = 0.32      # quanto tempo o punch-in leva pra assentar
FADE_EMENDA = 0.03    # respiro de áudio nas emendas, pra não estalar


def _corta_broll(caminho, ini, dur, w, h, dest, zoom="nenhum", transicao="corte",
                 forca=None, direcao="centro", sobra=0.0, subir=0.0):
    """Um trecho do b-roll no formato de saída: recorte central, sem áudio.

    zoom:
      nenhum — quadro parado
      in     — fecha devagar ao longo do trecho
      out    — começa fechado e abre
      punch  — entra ampliado e assenta em 0,3s (o "soco" do corte)
    forca: 0.02 a 0.40 — quanto ele amplia. Sem valor, usa o padrão (12%).
    direcao: centro | cima | baixo | esquerda | direita — pra onde o
    enquadramento caminha enquanto amplia.
    transicao: corte | fade (sai do preto) | flash (sai do branco) — no começo
    do trecho. Tudo é por trecho, então o custo é o mesmo corte de hoje;
    nada de xfade entre clipes, que obrigaria renderizar tudo junto."""
    filtros = ["scale=%d:%d:force_original_aspect_ratio=increase" % (w, h),
               "crop=%d:%d" % (w, h), "fps=30"]
    d = max(0.1, float(dur))
    # Enquadramento: "sobe a pessoa, que a legenda vai embaixo". Num clipe que
    # ja esta na proporcao da saida nao sobra imagem pra deslocar, entao a
    # gente amplia o minimo necessario pra criar essa folga. Sem isso o pedido
    # simplesmente nao teria efeito, que e pior do que ampliar um pouco.
    subir = _clamp(subir, -1.0, 1.0, 0.0)
    if abs(subir) > 0.01:
        folga = 1.0 + abs(subir) * 0.22
        lw, lh = int(w * folga) // 2 * 2, int(h * folga) // 2 * 2
        # subir = 1 -> mostra a parte de CIMA do quadro (desce o recorte pra 0).
        desloc = (1.0 - subir) / 2.0
        filtros += ["scale=%d:%d" % (lw, lh),
                    "crop=%d:%d:x=(iw-%d)/2:y=(ih-%d)*%.4f" % (w, h, w, h, desloc)]
    f = _clamp(forca, 0.02, 0.40, ZOOM_FORCA)
    if zoom in ("in", "out", "punch"):
        # prog vai de 0 a 1 e diz "o quanto estou ampliado agora".
        if zoom == "in":
            prog = "(t/%.3f)" % d
        elif zoom == "out":
            prog = "(1-t/%.3f)" % d
        else:
            prog = "(1-t/%.3f)" % PUNCH_DUR
        # Vírgula escapada em vez de aspas: aspas somem no caminho em alguns
        # ambientes e a vírgula do min() quebraria a cadeia de filtros.
        clamp = r"min(1\,max(0\,%s))" % prog
        fator = r"(1+%.3f*%s)" % (f, clamp)
        filtros += ["scale=w=trunc(%d*%s/2)*2:h=trunc(%d*%s/2)*2:eval=frame"
                    % (w, fator, h, fator)]
        # A sobra do quadro ampliado é (fator-1)*lado. O recorte passeia dentro
        # dessa sobra conforme a direção; no centro fica parado no meio.
        sx, sy = "(iw-%d)/2" % w, "(ih-%d)/2" % h
        if direcao == "cima":
            sy = "(ih-%d)*(1-%s)" % (h, clamp)
        elif direcao == "baixo":
            sy = "(ih-%d)*%s" % (h, clamp)
        elif direcao == "esquerda":
            sx = "(iw-%d)*(1-%s)" % (w, clamp)
        elif direcao == "direita":
            sx = "(iw-%d)*%s" % (w, clamp)
        filtros.append("crop=%d:%d:x=%s:y=%s" % (w, h, sx, sy))
    else:
        filtros.append("crop=%d:%d" % (w, h))
    if transicao == "fade":
        filtros.append("fade=t=in:st=0:d=%.2f:color=black" % TRANSICAO_DUR)
    elif transicao == "flash":
        filtros.append("fade=t=in:st=0:d=%.2f:color=white" % TRANSICAO_DUR)
    filtros += ["setsar=1", "format=yuv420p"]
    # Sobra pro cruzamento com o proximo pedaco. O clipe pode ser curto demais
    # pra ela, e ai o ultimo quadro e congelado: sem isso o pedaco sai menor
    # que o combinado e TODAS as emendas seguintes saem fora de lugar.
    total = dur + max(0.0, sobra)
    if sobra > 0:
        filtros += ["tpad=stop_mode=clone:stop_duration=%.2f" % (sobra + 1.0),
                    "trim=duration=%.3f" % total, "setpts=PTS-STARTPTS"]
    vf = ",".join(filtros)
    def roda(antes_do_input):
        if antes_do_input:
            # Busca rapida: pula direto pro ponto antes de decodificar.
            corte = ["-ss", "%.2f" % ini, "-t", "%.2f" % total, "-i", caminho]
        else:
            # Busca lenta: decodifica desde o inicio e descarta. Gasta mais,
            # mas aguenta arquivo que a busca rapida nao consegue posicionar.
            corte = ["-i", caminho, "-ss", "%.2f" % ini, "-t", "%.2f" % total]
        cmd = (["nice", "-n", "10", "ffmpeg", "-v", "error"] + corte
               + ["-an", "-vf", vf, "-c:v", "libx264", "-preset", "superfast",
                  "-crf", "23", "-threads", "1", dest, "-y"])
        r = subprocess.run(cmd, capture_output=True, timeout=1800)
        if r.returncode == 0 and os.path.exists(dest) and os.path.getsize(dest) > 1024:
            return None
        return (r.stderr or b"").decode(errors="ignore").strip()[-400:] or "saida vazia"

    erro = roda(True)
    if erro is None:
        return None
    # Uma segunda tentativa salva o render inteiro quando o problema e so a
    # busca — e custa um corte, nao a montagem toda.
    print("[montador] 1a tentativa falhou (%s); repetindo com busca lenta" % erro[:160], flush=True)
    return roda(False)


def _ass_tempo(t):
    t = max(0.0, t)
    h = int(t // 3600); m = int((t % 3600) // 60); s = t % 60
    return "%d:%02d:%05.2f" % (h, m, s)


def _textos_fixos_ass(textos, w, h):
    """Os textos que NAO vem da transcricao — o "Dia 3" escrito por cima.

    Saem como dialogos comuns do ASS, na mesma folha da legenda, so que com
    tudo sobrescrito na propria linha (tamanho, cor, posicao, giro). Assim nao
    precisa de um segundo passe de ffmpeg: e a mesma queima. Camada 2 deixa
    eles por cima da legenda e das camadas de efeito dela."""
    linhas = []
    for item in (textos or []):
        try:
            txt = str(item.get("texto") or "").strip()
            if not txt:
                continue
            ini = max(0.0, float(item.get("ini") or 0))
            fim = float(item.get("fim") or 0)
            if fim - ini < 0.05:
                continue
            if _bool(item.get("maiusculas"), False):
                txt = txt.upper()
            # A quebra de linha do ASS e barra-N; o site manda quebra normal.
            txt = txt.replace(chr(13), chr(10)).replace(chr(10), chr(92) + "N")
            corpo = int(h * _clamp(item.get("tamanho"), 0.02, 0.45, 0.12))
            x = int(w * _clamp(item.get("x"), 0.0, 1.0, 0.5))
            y = int(h * _clamp(item.get("y"), 0.0, 1.0, 0.3))
            cor = _hex_ass(item.get("cor"), "FFFFFF")
            giro = _clamp(item.get("rotacao"), -45, 45, 0)
            borda = max(2, int(corpo * 0.07))
            anima = str(item.get("animacao") or "pop")
            if anima == "subir":
                pos = r"{\an5\move(%d,%d,%d,%d,0,160)\fad(100,0)}" % (
                    x, y + int(corpo * 0.4), x, y)
            elif anima == "lado":
                pos = r"{\an5\move(%d,%d,%d,%d,0,160)\fad(100,0)}" % (
                    x - int(corpo * 0.8), y, x, y)
            else:
                pos = r"{\an5\pos(%d,%d)}" % (x, y)
            estalo = (r"{\fscx70\fscy70\t(0,90,\fscx112\fscy112)\t(90,170,\fscx100\fscy100)}"
                      if anima == "pop" else "")
            visual = r"{\fs%d\c%s\bord%d\3c&H00000000&\shad%d\frz%.1f}" % (
                corpo, cor, borda, max(1, int(corpo * 0.03)), giro)
            linhas.append("Dialogue: 2,%s,%s,Base,,0,0,0,,%s%s%s%s"
                          % (_ass_tempo(ini), _ass_tempo(fim), pos, estalo, visual, txt))
        except Exception as e:
            print("[montador] texto fixo ignorado: %s" % e, flush=True)
    return linhas


def _legenda_ass(palavras, w, h, estilo, fonte_nome, cfg=None, textos=None):
    """Legenda queimada, no formato ASS (o libass desenha).

    Três estilos, que são três jeitos de usar o MESMO tempo por palavra:
      palavra  — uma por vez, gigante, no centro
      destaque — a frase inteira fica, a palavra falada muda de cor
      bloco    — duas linhas na base, trocando a cada frase
    """
    # Tudo o que o editor deixa ajustar. A prévia do navegador
    # (lib/criativos-legenda.ts) usa as MESMAS contas — mudou aqui, muda lá.
    cfg = cfg or {}
    cor = _hex_ass(cfg.get("cor"), "FFFFFF")
    dest = _hex_ass(cfg.get("destaque"), "B8FF00")
    escala = _clamp(cfg.get("tamanho"), 0.5, 2.0, 1.0)
    corpo = int(h * (0.085 if estilo == "palavra" else 0.05) * escala)
    y = int(h * _clamp(cfg.get("posicao"), 0.1, 0.92, 0.5 if estilo == "palavra" else 0.75))
    caixa = _bool(cfg.get("caixa"), False)
    maiusc = _bool(cfg.get("maiusculas"), estilo == "palavra")
    # animacao: pop (estala de escala) | subir | lado (desliza entrando) | nenhuma
    anima = str(cfg.get("animacao") or "pop")
    pop = anima == "pop"
    desliza = anima in ("subir", "lado")
    fundo = str(cfg.get("tipo_destaque") or "cor") == "fundo"
    por_linha = int(_clamp(cfg.get("por_linha"), 2, 10, 4 if estilo == "destaque" else 6))
    contorno = max(3, int(corpo * 0.09))
    # Aberração cromática: duas cópias fantasmas, vermelha e azul, deslocadas
    # pros lados por baixo do texto. É o "erro de impressão" que o CapCut faz.
    aberracao = _bool(cfg.get("aberracao"), False)
    # Brilho: cópia borrada atrás, na cor do destaque.
    brilho = _bool(cfg.get("brilho"), False)

    if caixa:
        # BorderStyle 3 = caixa opaca atrás do texto, com a cor do contorno.
        estilo_borda, borda, cor_borda, sombra = 3, int(corpo * 0.22), "&H33000000", 0
    else:
        estilo_borda, borda, cor_borda, sombra = 1, contorno, "&H00000000", max(1, int(corpo * 0.04))
    cab = [
        "[Script Info]", "ScriptType: v4.00+", "WrapStyle: 0",
        "PlayResX: %d" % w, "PlayResY: %d" % h, "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour,"
        " Bold, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Base,%s,%d,&H00%s,%s,%s,-1,%d,%d,%d,5,80,80,0,1"
        % (fonte_nome, corpo, cor[2:-1], cor_borda, cor_borda if caixa else "&H80000000",
           estilo_borda, borda, sombra),
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    def tag_pos(dx=0):
        """Onde o texto fica — e, se deslizar, de onde ele vem."""
        x = w // 2 + dx
        if anima == "subir":
            return (r"{\an5\move(%d,%d,%d,%d,0,130)\fad(90,0)}"
                    % (x, y + int(corpo * 0.45), x, y))
        if anima == "lado":
            return (r"{\an5\move(%d,%d,%d,%d,0,130)\fad(90,0)}"
                    % (x - int(corpo * 0.9), y, x, y))
        return r"{\an5\pos(%d,%d)}" % (x, y)

    pos = tag_pos()
    anima_linha = r"{\fscx80\fscy80\t(0,80,\fscx108\fscy108)\t(80,150,\fscx100\fscy100)}"
    anima_palavra = r"{\t(0,80,\fscx114\fscy114)\t(80,150,\fscx100\fscy100)}"
    # Quanto as cópias fantasmas saem do lugar. Abaixo de ~5% do corpo o
    # contorno do texto cobre o efeito e não se vê nada.
    desloc = max(3, int(corpo * _clamp(cfg.get("aberracao_forca"), 0.02, 0.20, 0.055)))
    borrao = max(2, int(corpo * 0.05))

    vis = [p for p in palavras if not p.get("oculta") and (p.get("t") or "").strip()]

    def texto(p):
        t = p["t"].strip()
        return t.upper() if maiusc else t

    def fim_de(lista, i):
        # Segura a palavra até a próxima começar (se o respiro for curto):
        # sem isso a legenda pisca entre uma palavra e outra.
        p = lista[i]
        fim = max(p["fim"], p["ini"] + 0.12)
        if i + 1 < len(lista) and 0 <= lista[i + 1]["ini"] - fim < 0.5:
            fim = lista[i + 1]["ini"]
        return fim

    def marcada(p, ativa):
        t = texto(p)
        if ativa and fundo and not caixa:
            return r"{\3c%s\bord%d}%s{\3c&H000000&\bord%d}" % (dest, contorno * 3, t, borda)
        if ativa or p.get("enfase"):
            return r"{\c%s}%s{\c%s}" % (dest, t, cor)
        return t

    def dialogo(ini, fim, txt, camada=1, dx=0):
        return ("Dialogue: %d,%s,%s,Base,,0,0,0,,%s%s"
                % (camada, _ass_tempo(ini), _ass_tempo(fim),
                   pos if dx == 0 else tag_pos(dx), txt))

    def camadas(ini, fim, txt):
        """O texto e, por baixo dele, as cópias de efeito.

        As fantasmas usam o texto SEM as marcações de cor — elas são manchas
        atrás, não legenda: se herdassem o destaque, virariam sujeira."""
        if not (aberracao or brilho):
            return [dialogo(ini, fim, txt)]
        plano = RE_ASS_TAGS.sub("", txt)
        fora = []
        if brilho:
            fora.append(dialogo(ini, fim,
                                r"{\bord%d\3c%s\3a&H70&\blur%d\shad0}%s"
                                % (contorno * 3, dest, borrao, plano), camada=0))
        if aberracao:
            for cor_fantasma, lado in ((r"&H0000FF&", -1), (r"&HFF0000&", 1)):
                fora.append(dialogo(ini, fim,
                                    r"{\c%s\bord0\shad0\alpha&H50&}%s" % (cor_fantasma, plano),
                                    camada=0, dx=lado * desloc))
        return fora + [dialogo(ini, fim, txt)]

    linhas = []
    if estilo == "palavra":
        for i, p in enumerate(vis):
            txt = marcada(p, False)
            if p.get("enfase"):
                txt = r"{\fscx118\fscy118}" + txt
            linhas += camadas(p["ini"], fim_de(vis, i), (anima_linha if pop else "") + txt)
    else:
        grupos = [vis[i:i + por_linha] for i in range(0, len(vis), por_linha)]
        for g in grupos:
            if estilo == "bloco":
                fim = max(g[-1]["fim"], g[0]["ini"] + 0.4)
                linhas += camadas(g[0]["ini"], fim, " ".join(marcada(p, False) for p in g))
                continue
            for k, p in enumerate(g):
                partes = []
                for j, q in enumerate(g):
                    if j == k:
                        partes.append((anima_palavra if pop else "") + marcada(q, True)
                                      + (r"{\fscx100\fscy100}" if pop else ""))
                    else:
                        partes.append(marcada(q, False))
                linhas += camadas(p["ini"], fim_de(g, k), " ".join(partes))
    return "\n".join(cab + linhas + _textos_fixos_ass(textos, w, h)) + "\n"


def _hex_ass(valor, padrao):
    """'#RRGGBB' -> '&HBBGGRR&' (o ASS guarda as cores de trás pra frente)."""
    hx = str(valor or "").lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", hx):
        hx = padrao
    hx = hx.upper()
    return "&H%s%s%s&" % (hx[4:6], hx[2:4], hx[0:2])


MONTAGEM_JOBS = {}
MONTAGEM_LOCK = threading.Lock()
MONTAGEM_TRAVA = threading.Lock()


def _mjob(jid, **campos):
    with MONTAGEM_LOCK:
        j = MONTAGEM_JOBS.setdefault(jid, {})
        j.update(campos)
        if len(MONTAGEM_JOBS) > 100:
            for k in list(MONTAGEM_JOBS)[:50]:
                MONTAGEM_JOBS.pop(k, None)


def _nome_interno_da_fonte(caminho):
    """O ASS chama a fonte pelo NOME INTERNO dela, não pelo nome do arquivo."""
    try:
        r = subprocess.run(["fc-scan", "--format", "%{family[0]}", caminho],
                           capture_output=True, timeout=30)
        nome = r.stdout.decode(errors="ignore").strip()
        if nome:
            return nome
    except Exception:
        pass
    # Sem fontconfig, deduz do nome do arquivo ("Montserrat-800.ttf").
    return re.sub(r"[-_]\d+$", "", os.path.splitext(os.path.basename(caminho))[0])


class MontagemErro(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def _projeto_automatico(body, baixar, tmp, tempos):
    """A primeira montagem: do roteiro + locução até a lista de trechos.

    O resultado é o PROJETO — o mesmo JSON que o editor abre e devolve. Daqui
    pra frente, renderizar é só obedecer o projeto."""
    loc_path = body.get("locucao_path")
    clipes = body.get("clipes") or {}     # nome -> caminho
    pastas = body.get("pastas") or {}     # pasta -> [caminhos]

    # 1. Locução — é ela que manda na duração de tudo.
    t0 = time.time()
    loc = baixar(loc_path)
    wav = os.path.join(tmp, "loc.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-i", loc, "-vn", "-ac", "1",
                    "-ar", "16000", wav, "-y"], capture_output=True, timeout=900)
    dur_total = _duracao(loc)
    if dur_total <= 0:
        raise MontagemErro("não consegui ler a duração da locução")
    tempos["locucao"] = round(time.time() - t0, 1)

    # 2. Palavras com tempo — servem pra legenda E pra ancorar as marcações.
    t0 = time.time()
    palavras = _palavras_da_locucao(wav)
    tempos["transcricao"] = round(time.time() - t0, 1)
    if not palavras:
        raise MontagemErro("não consegui reconhecer fala na locução")

    # Opcional: o video termina onde o roteiro termina, nao onde o audio
    # termina. Serve pra quando a locucao e um audio longo e a decupagem cobre
    # so o comeco — sem isso o ultimo b-roll ficaria parado na tela ate o fim.
    if _bool(body.get("terminar_no_roteiro"), False):
        quantas = len([w for w in re.split(r"\s+", body.get("roteiro") or "")
                       if _normaliza(RE_MARCA_CLIPE.sub("", RE_MARCA_PASTA.sub("", w)))])
        if 0 < quantas < len(palavras):
            # Um respiro depois da ultima palavra, pra nao cortar o fim dela.
            corte = palavras[quantas - 1]["fim"] + 0.25
            if 1.0 < corte < dur_total:
                palavras = [w for w in palavras if w["ini"] < corte]
                dur_total = corte
                print("[montador] termina no roteiro: %.2fs (%d palavras)"
                      % (dur_total, quantas), flush=True)

    # 3. Marcações do roteiro viram trechos com início e fim.
    plano = _plano_do_roteiro(body.get("roteiro") or "", palavras)

    # O nome do arquivo e o nome escrito no roteiro quase nunca batem letra por
    # letra: o arquivo e "BROLL3.mp4" e a decupagem escreve "$broll3", ou tem
    # hifen de um lado e underline do outro. Comparar as duas pontas sem
    # maiuscula, sem acento e sem separador resolve, e nao cria ambiguidade
    # nova — "broll3" e "BROLL-3" sao o mesmo clipe pra qualquer pessoa.
    def _chave(nome):
        txt = unicodedata.normalize("NFD", str(nome or ""))
        txt = "".join(ch for ch in txt if unicodedata.category(ch) != "Mn")
        return re.sub(r"[^a-z0-9]", "", txt.lower())

    clipes_norm = {}
    for nome_clipe, caminho_clipe in clipes.items():
        clipes_norm.setdefault(_chave(nome_clipe), caminho_clipe)
    pastas_norm = {}
    for nome_pasta, lista_pasta in pastas.items():
        pastas_norm.setdefault(_chave(nome_pasta), lista_pasta)
    tpl = _template(body.get("template"), body.get("template_custom"))
    ritmo_min, ritmo_max = tpl["intervalo_broll"]
    usados = {}
    trechos = []
    # Ajustes por cena vindos do site (o que a IA leu do "Context:"). A ordem e
    # a das marcacoes de clipe, que e a mesma ordem das cenas escritas.
    cenas_extra = body.get("cenas") or []
    i_cena = 0
    for i, p in enumerate(plano):
        ini = p["quando"]
        fim = plano[i + 1]["quando"] if i + 1 < len(plano) else dur_total
        if fim - ini < 0.4:
            continue
        escolhidos = []
        if p["tipo"] == "clipe":
            c = clipes.get(p["alvo"]) or clipes_norm.get(_chave(p["alvo"]))
            if c:
                escolhidos = [c]
            else:
                print("[montador] nenhum clipe chamado %r (tem: %s)"
                      % (p["alvo"], ", ".join(sorted(clipes)[:12])), flush=True)
        else:
            disp = list(pastas.get(p["alvo"]) or pastas_norm.get(_chave(p["alvo"])) or [])
            if disp:
                # Sorteio sem repetir enquanto houver clipe novo na pasta —
                # repetir b-roll no mesmo vídeo é o que mais denuncia
                # montagem automática.
                vistos = usados.setdefault(p["alvo"], set())
                novos = [c for c in disp if c not in vistos] or disp
                random.shuffle(novos)
                # Ritmo do template: um trecho de 12s com [broll: pasta] vira
                # varios clipes curtos no vsl_agressivo e poucos longos no
                # produzido. Quando o roteiro pede "xN" explicito, manda o N.
                quantos = p["n"]
                if quantos <= 1:
                    quantos = max(1, min(int(round((fim - ini) / ritmo_max)), len(novos)))
                    while quantos > 1 and (fim - ini) / quantos < ritmo_min:
                        quantos -= 1
                escolhidos = novos[:quantos]
                vistos.update(escolhidos)
        if not escolhidos:
            continue
        fatia = (fim - ini) / len(escolhidos)
        extra = {}
        if p["tipo"] == "clipe":
            if i_cena < len(cenas_extra) and isinstance(cenas_extra[i_cena], dict):
                extra = cenas_extra[i_cena]
            i_cena += 1
        for k, c in enumerate(escolhidos):
            trechos.append({"caminho": c, "ini": ini + k * fatia, "dur": fatia,
                            # So a marcacao de clipe traz janela: "$broll3@1:00-1:02".
                            "janela": p.get("janela_ini") if p["tipo"] == "clipe" else None,
                            "extra": extra})

    if not trechos:
        raise MontagemErro("nenhuma marcação de b-roll válida no roteiro")

    # A primeira marcação quase nunca está no segundo zero — ela vem
    # depois da primeira frase. Como os trechos são só emendados, sem
    # cobrir esse começo o vídeo inteiro sairia adiantado e mais curto que
    # a locução. O primeiro clipe cobre a abertura.
    if trechos[0]["ini"] > 0.4:
        trechos.insert(0, {"caminho": trechos[0]["caminho"], "ini": 0.0,
                           "dur": trechos[0]["ini"]})
    else:
        trechos[0]["dur"] += trechos[0]["ini"]
        trechos[0]["ini"] = 0.0

    # 4. O melhor pedaço de cada clipe — vira o "origem" do trecho, que o
    # editor deixa arrastar depois.
    t0 = time.time()
    # Quantas vezes cada arquivo ja entrou — e de onde. O mesmo clipe usado
    # duas vezes no MESMO ponto denuncia a montagem; usado em dois momentos
    # diferentes vira duas cenas, que e o que o editor faz a mao.
    usos = {}
    for i, tr in enumerate(trechos):
        arq = baixar(tr["caminho"])
        janela = tr.pop("janela", None)
        if janela is not None:
            # O usuario mandou de onde comecar: manda ele.
            tr["origem"] = round(max(0.0, float(janela)), 2)
        else:
            origem = _melhor_trecho(arq, tr["dur"], tmp, i)
            anteriores = usos.get(tr["caminho"]) or []
            if anteriores:
                # Ja usamos este arquivo: procura outro pedaco dele, longe o
                # bastante pra ser outra cena, e so volta ao mesmo lugar se o
                # clipe nao tiver onde mais ir.
                dur_clipe = _duracao(arq)
                passo = max(tr["dur"] * 1.5, 1.5)
                candidato = origem
                for tentativa in range(1, 6):
                    alvo = origem + passo * tentativa
                    if alvo + tr["dur"] > dur_clipe:
                        alvo = max(0.0, origem - passo * tentativa)
                    if alvo < 0 or alvo + tr["dur"] > dur_clipe:
                        continue
                    if all(abs(alvo - a) >= passo * 0.8 for a in anteriores):
                        candidato = alvo
                        break
                origem = candidato
            tr["origem"] = round(origem, 2)
        usos.setdefault(tr["caminho"], []).append(tr["origem"])
        tr["id"] = "t%d" % i
        z = tpl["zoom"]
        # "alternado" não chega no ffmpeg: aqui ele vira in/out de verdade.
        tr["zoom"] = (("in", "out")[i % 2]) if z == "alternado" else z
        tr["zoom_forca"] = tpl.get("zoom_forca", ZOOM_FORCA)
        tr["zoom_direcao"] = "centro"
        # O que veio da cena manda sobre o template — e o usuario quem escreveu.
        extra = tr.pop("extra", None) or {}
        if extra.get("zoom") in ("nenhum", "in", "out", "punch"):
            tr["zoom"] = extra["zoom"]
        tr["enquadramento"] = _clamp(extra.get("enquadramento"), -1.0, 1.0, 0.0)
        # O primeiro trecho entra sempre em corte seco: fade/flash no segundo
        # zero come o hook, que e onde o criativo ganha ou perde a pessoa.
        tr["transicao"] = "corte" if i == 0 else tpl["transicao"]
        if i > 0 and extra.get("transicao") in ("corte", "fade", "flash") + tuple(TRANSICOES_CRUZADAS):
            tr["transicao"] = extra["transicao"]
        tr["ini"] = round(tr.pop("ini"), 3)
        tr.pop("dur", None)
    tempos["analise"] = round(time.time() - t0, 1)

    estilo = str(body.get("estilo") or tpl["legenda_estilo"])
    return {
        "versao": 1,
        "criado_em": int(time.time()),
        "largura": int(body.get("largura") or 1080),
        "altura": int(body.get("altura") or 1920),
        "duracao": round(dur_total, 3),
        "locucao_path": loc_path,
        "fonte_path": body.get("fonte_path") or None,
        "roteiro": body.get("roteiro") or "",
        "template": str(body.get("template") or TEMPLATE_PADRAO),
        "legenda": {"estilo": estilo, "destaque": tpl["legenda_destaque"]},
        "palavras": [{"t": p["t"], "ini": round(p["ini"], 3), "fim": round(p["fim"], 3)}
                     for p in palavras],
        "trechos": trechos,
        "cortes": [],
        "textos": [],
        "sons": [],
        "musica_path": body.get("musica_path") or None,
        "musica_volume": _clamp(body.get("musica_volume"), 0.0, 1.0, 0.12),
    }


def _montar(body):
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return ({"error": "storage não configurado no servidor"}, 500)
    bucket = body.get("bucket") or "criativos"
    outp = body.get("output_path")
    projeto = body.get("projeto")
    projeto_path = body.get("projeto_path")
    if not outp or (not projeto and not body.get("locucao_path")):
        return ({"error": "locucao_path/output_path ausentes"}, 400)

    if not MONTAGEM_TRAVA.acquire(timeout=60):
        return ({"error": "já tem uma montagem rodando — tente em instantes"}, 503)

    tmp = tempfile.mkdtemp(prefix="montar_")
    tempos = {}
    try:
        baixados = {}

        def baixar(caminho):
            # Um clipe usado em vários trechos (ou a locução) desce uma vez só.
            if caminho not in baixados:
                ext = os.path.splitext(caminho)[1].lower() or ".bin"
                dest = os.path.join(tmp, "src%d%s" % (len(baixados), ext))
                _storage_baixar(bucket, caminho, dest)
                baixados[caminho] = dest
            return baixados[caminho]

        if not projeto:
            projeto = _projeto_automatico(body, baixar, tmp, tempos)
        projeto["saida_path"] = outp
        if projeto_path:
            arq = os.path.join(tmp, "projeto.json")
            with open(arq, "w", encoding="utf-8") as fh:
                json.dump(projeto, fh, ensure_ascii=False)
            _storage_subir(bucket, projeto_path, arq, "application/json")

        w = int(projeto.get("largura") or 1080)
        h = int(projeto.get("altura") or 1920)
        loc = baixar(projeto["locucao_path"])
        dur_total = float(projeto.get("duracao") or 0) or _duracao(loc)
        palavras = projeto.get("palavras") or []
        leg = projeto.get("legenda") or {}
        estilo = str(leg.get("estilo") or "palavra")
        fonte_path = projeto.get("fonte_path") or None

        # A duração de cada trecho sai do início do próximo: o editor mexe
        # nos inícios, e assim nunca sobra buraco nem sobreposição.
        trechos = sorted([t for t in (projeto.get("trechos") or []) if t.get("caminho")],
                         key=lambda t: float(t.get("ini") or 0))
        if not trechos:
            raise MontagemErro("o projeto não tem nenhum b-roll")
        trechos[0]["ini"] = 0.0

        # Primeiro quem entra e por quanto tempo; so depois o corte. Trecho
        # curto demais e descartado, e as transicoes contam com a lista final.
        planejados = []
        for i, tr in enumerate(trechos):
            ini = float(tr.get("ini") or 0)
            fim = float(trechos[i + 1]["ini"]) if i + 1 < len(trechos) else dur_total
            if fim - ini >= 0.05:
                planejados.append((tr, ini, fim - ini))
        if not planejados:
            return ({"error": "não consegui preparar nenhum b-roll"}, 500)

        # Transicao cruzada obriga a recomprimir o video inteiro. So vale a
        # pena quando alguem pediu de verdade.
        cruzar = _precisa_cruzar([x[0] for x in planejados])
        if cruzar:
            print("[montador] transicao cruzada: o render vai demorar mais", flush=True)

        t0 = time.time()
        partes = []
        duracoes = []
        trechos_ok = []
        for k, (tr, ini, dur) in enumerate(planejados):
            # A sobra de cada pedaco e o cruzamento que vem DEPOIS dele.
            sobra = (_cruzamento(planejados[k + 1][0].get("transicao"))[1]
                     if (cruzar and k + 1 < len(planejados)) else 0.0)
            orig = baixar(tr["caminho"])
            dest = os.path.join(tmp, "parte%03d.mp4" % k)
            # Em cadeia cruzada o fade/flash vem do proprio cruzamento; aplicar
            # tambem dentro do pedaco escureceria duas vezes.
            trans = "corte" if cruzar else str(tr.get("transicao") or "corte")
            falha = _corta_broll(orig, float(tr.get("origem") or 0), dur, w, h, dest,
                                 str(tr.get("zoom") or "nenhum"), trans,
                                 tr.get("zoom_forca"), str(tr.get("zoom_direcao") or "centro"),
                                 sobra, tr.get("enquadramento"))
            if falha is None:
                partes.append(dest)
                duracoes.append(dur)
                trechos_ok.append(tr)
            else:
                # Seguir sem o trecho entrega um video curto, com tudo depois
                # dele fora de lugar, e com cara de pronto. E o pior desfecho
                # possivel: o usuario so descobre assistindo.
                nome_clipe = os.path.basename(str(tr.get("caminho") or ""))
                raise MontagemErro(
                    "nao consegui cortar a cena %d (%s, a partir de %.1fs): %s"
                    % (k + 1, nome_clipe, float(tr.get("origem") or 0), falha), 500)
            print("[montador] trecho %d %.2f-%.2f %s @%.2f"
                  % (k, ini, ini + dur, tr["caminho"], float(tr.get("origem") or 0)), flush=True)
        if not partes:
            return ({"error": "não consegui preparar nenhum b-roll"}, 500)
        # Se algum pedaco caiu, a cadeia tem que falar dos que sobraram.
        cruzar = cruzar and _precisa_cruzar(trechos_ok)
        tempos["brolls"] = round(time.time() - t0, 1)

        # 5. Emenda os trechos. Sem cruzamento, os pedacos sao colados sem
        # recomprimir — e por isso que a montagem normal e rapida.
        base = None
        if not cruzar:
            lista = os.path.join(tmp, "lista.txt")
            with open(lista, "w", encoding="utf-8") as fh:
                for caminho_parte in partes:
                    fh.write("file " + repr(caminho_parte.replace("\\", "/")) + "\n")
            base = os.path.join(tmp, "base.mp4")
            r = subprocess.run(["nice", "-n", "10", "ffmpeg", "-v", "error", "-f", "concat",
                                "-safe", "0", "-i", lista, "-c", "copy", base, "-y"],
                               capture_output=True, timeout=1800)
            if r.returncode != 0:
                return ({"error": _erro_ffmpeg(r)}, 500)

        # 6. Legenda. Sem fonte instalada o libass não desenha nada, então a
        # fonte enviada é copiada pra uma pasta que o libass enxerga.
        fonte_nome = "Sans"
        fdir = os.path.join(tmp, "fontes")
        os.makedirs(fdir, exist_ok=True)
        if fonte_path:
            alvo = os.path.join(fdir, os.path.basename(fonte_path))
            try:
                _storage_baixar(bucket, fonte_path, alvo)
                fonte_nome = _nome_interno_da_fonte(alvo) or "Sans"
            except Exception:
                pass
        ass = os.path.join(tmp, "leg.ass")
        with open(ass, "w", encoding="utf-8") as fh:
            fh.write(_legenda_ass(palavras, w, h, estilo, fonte_nome, leg,
                                  projeto.get("textos")))

        # 7. Vídeo + legenda + locução. O -shortest corta no fim do áudio.
        t0 = time.time()
        saida = os.path.join(tmp, "final.mp4")
        vf = "ass=%s:fontsdir=%s" % (ass, fdir)
        af = "anull"
        # Trechos cortados no editor saem do vídeo inteiro — imagem, legenda e
        # voz juntas, depois de tudo montado, pra nada dessincronizar.
        cortes = [(float(c["ini"]), float(c["fim"])) for c in (projeto.get("cortes") or [])
                  if float(c.get("fim") or 0) - float(c.get("ini") or 0) > 0.05]
        if cortes:
            expr = "+".join(r"between(t\,%.3f\,%.3f)" % c for c in cortes)
            vf += ",select=not(%s),setpts=N/FRAME_RATE/TB" % expr
            af = "aselect=not(%s),asetpts=N/SR/TB" % expr
            # Emendar a onda sonora em qualquer ponto estala. Um respiro de
            # 30ms de cada lado da emenda some com o estalo sem que ninguém
            # perceba que faltou áudio ali.
            removido = 0.0
            for a, b in sorted(cortes):
                junta = a - removido
                removido += b - a
                if junta <= 0.03:
                    continue
                af += (",afade=t=out:st=%.3f:d=%.3f,afade=t=in:st=%.3f:d=%.3f"
                       % (junta - FADE_EMENDA, FADE_EMENDA, junta, FADE_EMENDA))
        # Duração que o vídeo DEVE ter: a locução menos o que foi cortado.
        esperado = max(0.1, dur_total - sum(b - a for a, b in cortes))

        # 7. Trilha de fundo (opcional). Ela entra em loop até cobrir o vídeo,
        # e abaixa sozinha quando a expert fala (sidechain) — música em volume
        # fixo ou atrapalha a voz ou não se ouve.
        mus = None
        mus_path = projeto.get("musica_path") or body.get("musica_path")
        if mus_path:
            try:
                mus = baixar(mus_path)
            except Exception as e:
                print("[montador] trilha ignorada (%s)" % e, flush=True)
                mus = None
        vol = _clamp(projeto.get("musica_volume", body.get("musica_volume")), 0.0, 1.0, 0.12)

        # As entradas do ffmpeg, nesta ordem: os pedacos de video (um so, ja
        # emendado, quando nao ha cruzamento), a locucao e, se houver, a trilha.
        entradas = []
        if cruzar:
            for caminho_parte in partes:
                entradas += ["-i", caminho_parte]
            n_video = len(partes)
        else:
            entradas += ["-i", base]
            n_video = 1
        entradas += ["-i", loc]
        i_loc = n_video
        i_prox = n_video + 1
        if mus and vol > 0:
            entradas += ["-i", mus]
            i_mus = i_prox
            i_prox += 1
        else:
            i_mus = -1

        # Efeitos sonoros pontuais (whoosh na troca, cha-ching no valor...).
        # Cada um e uma entrada propria, atrasada ate o instante dele.
        sons = []
        for item in (projeto.get("sons") or []):
            try:
                quando = float(item.get("quando") or 0)
                if quando < 0 or quando > esperado:
                    continue
                arq = baixar(item["caminho"])
            except Exception as e:
                print("[montador] som ignorado (%s)" % e, flush=True)
                continue
            sons.append((i_prox, quando, _clamp(item.get("volume"), 0.0, 2.0, 0.8)))
            entradas += ["-i", arq]
            i_prox += 1
        if len(sons) > 24:
            # Cada som e uma entrada no ffmpeg; passar disso nao melhora o
            # video e so deixa a cadeia gigante.
            print("[montador] %d sons: usando os 24 primeiros" % len(sons), flush=True)
            sons = sons[:24]

        # A parte de video da cadeia: cruzar os pedacos (quando for o caso) e,
        # por cima do resultado, a legenda e os cortes do editor.
        if cruzar:
            cadeia_v, _ = _cadeia_xfade(partes, duracoes, trechos_ok)
            video = "%s;[vmix]%s[v]" % (cadeia_v, vf)
        else:
            video = "[0:v]%s[v]" % vf

        # A cadeia de som, montada em pedacos: a voz (com a trilha, se houver)
        # produz um rotulo, e os efeitos entram por cima dele. Montar por
        # rotulo em vez de remendar texto evita o classico "troquei o [a]
        # errado" quando a cadeia muda.
        voz_rot = "avoz" if sons else "a"
        if mus and vol > 0:
            fade = min(1.5, esperado * 0.2)
            som = (
                "[%d:a]%s,asplit=2[voz][sc];"
                # aloop em amostras: -1 repete pra sempre, o atrim corta no fim.
                "[%d:a]aloop=loop=-1:size=2147483647,atrim=0:%.3f,asetpts=N/SR/TB,"
                "volume=%.3f,afade=t=in:st=0:d=0.8,afade=t=out:st=%.3f:d=%.3f[mus];"
                # A voz manda: quando ela entra, a trilha recua.
                "[mus][sc]sidechaincompress=threshold=0.03:ratio=8:attack=5:release=350[duck];"
                "[voz][duck]amix=inputs=2:duration=first:normalize=0[%s]"
            ) % (i_loc, af, i_mus, esperado, vol,
                 max(0.0, esperado - fade), fade, voz_rot)
        else:
            som = "[%d:a]%s[%s]" % (i_loc, af, voz_rot)

        if sons:
            # adelay empurra cada efeito pro instante dele; apad impede que um
            # efeito curto encurte a mixagem inteira.
            pedacos = []
            rotulos = []
            for n_entrada, quando, v_som in sons:
                rot = "s%d" % n_entrada
                pedacos.append("[%d:a]volume=%.3f,adelay=%d:all=1,apad[%s]"
                               % (n_entrada, v_som, int(round(quando * 1000)), rot))
                rotulos.append("[%s]" % rot)
            som = "%s;%s;[%s]%samix=inputs=%d:duration=first:normalize=0[a]" % (
                som, ";".join(pedacos), voz_rot, "".join(rotulos), len(rotulos) + 1)

        cadeia = "%s;%s" % (video, som)

        cmd = (["nice", "-n", "10", "ffmpeg", "-v", "error"] + entradas
               + ["-filter_complex", cadeia, "-map", "[v]", "-map", "[a]", "-shortest"])
        cmd += ["-c:v", "libx264", "-preset", "superfast", "-crf", "23",
                "-pix_fmt", "yuv420p", "-threads", "1", "-r", "30",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", saida, "-y"]
        r = subprocess.run(cmd, capture_output=True, timeout=3600)
        tempos["render"] = round(time.time() - t0, 1)
        if r.returncode != 0 or not os.path.exists(saida):
            print("[montador] ffmpeg falhou: %s"
                  % (r.stderr or b"").decode(errors="ignore")[-3000:], flush=True)
            return ({"error": _erro_ffmpeg(r)}, 500)

        # Confere o próprio trabalho antes de entregar: o vídeo tem que ter a
        # duração da locução menos o que foi cortado. Sair diferente disso
        # quer dizer que algum trecho não entrou ou que um corte comeu demais —
        # e isso aparece como voz sem imagem no fim, que é o pior defeito.
        obtido = _duracao(saida)
        if obtido > 0 and abs(obtido - esperado) > 0.6:
            # Isto ja existia, mas so no log — e log ninguem le. Video com a
            # duracao errada e video errado: melhor falhar do que entregar.
            raise MontagemErro(
                "o vídeo saiu com %.1fs e devia ter %.1fs — algum trecho não entrou"
                % (obtido, esperado), 500)

        _storage_subir(bucket, outp, saida)
        print("[montador] %dx%d %.0fs %d trecho(s) -> %s"
              % (w, h, dur_total, len(partes), tempos), flush=True)
        return ({"ok": True, "tempos": tempos, "trechos": len(partes),
                 "duracao": round(dur_total, 1)}, 200)
    except MontagemErro as e:
        return ({"error": str(e)}, e.status)
    except subprocess.TimeoutExpired:
        return ({"error": "a montagem excedeu o tempo limite"}, 504)
    except Exception as e:
        return ({"error": "falha: %s" % e}, 500)
    finally:
        MONTAGEM_TRAVA.release()
        shutil.rmtree(tmp, ignore_errors=True)


@app.route("/assemble", methods=["POST"])
def assemble():
    key = request.args.get("key")
    if APIKEY and key != APIKEY:
        return jsonify(error="nao autorizado"), 401
    body = request.get_json(silent=True) or {}
    jid = uuid.uuid4().hex
    _mjob(jid, status="rodando")

    def tarefa():
        try:
            payload, status = _montar(body)
        except Exception as e:
            payload, status = {"error": "falha: %s" % e}, 500
        if status == 200:
            _mjob(jid, status="pronto", tempos=payload.get("tempos") or {},
                  trechos=payload.get("trechos"), duracao=payload.get("duracao"))
        else:
            _mjob(jid, status="erro", erro=payload.get("error") or "falhou")

    threading.Thread(target=tarefa, daemon=True).start()
    return jsonify(ok=True, job_id=jid), 202


@app.route("/assemble_status", methods=["GET"])
def assemble_status():
    key = request.args.get("key")
    if APIKEY and key != APIKEY:
        return jsonify(error="nao autorizado"), 401
    with MONTAGEM_LOCK:
        j = dict(MONTAGEM_JOBS.get(request.args.get("job") or "") or {})
    if not j:
        return jsonify(error="job desconhecido"), 404
    return jsonify(ok=True, **j)



# ===================== EDITOR DE CENSURA — EXPORTAÇÃO =====================
# O app (app/api/censura/exportar) manda os trechos já resolvidos:
#   trechos: [{ini, fim, voz (ganho 0–2), sfx (bip|bip_grave|ruido|vento|radio|arquivo|None),
#              arquivo (path no bucket), sfx_ganho}]
#   areas:   [{x, y, w, h}] em fração do quadro — onde está a legenda queimada
#   janelas: [[ini, fim]] em que as áreas ficam borradas
#   raio_rel: raio do borrão em fração da largura do vídeo
# Os efeitos embutidos são sintetizados igual à prévia do navegador
# (lib/censura-audio.ts), por isso não dependem de arquivo.

CENSURA_JOBS = {}
CENSURA_LOCK = threading.Lock()
CENSURA_TRAVA = threading.Semaphore(1)   # 1 CPU: um render por vez


def _cjob(jid, **campos):
    with CENSURA_LOCK:
        CENSURA_JOBS.setdefault(jid, {}).update(campos)
        if len(CENSURA_JOBS) > 100:
            for k in list(CENSURA_JOBS)[:50]:
                CENSURA_JOBS.pop(k, None)


def _num(v, padrao=0.0):
    try:
        v = float(v)
        return v if v == v else padrao
    except (TypeError, ValueError):
        return padrao


def _fonte_sfx(tipo, dur):
    d = "%.3f" % max(0.03, dur)
    if tipo in ("bip", "bip_grave"):
        f = 1000 if tipo == "bip" else 500
        # aevalsrc e não "sine": o sine do ffmpeg sai com amplitude 1/8 (18 dB
        # mais baixo que o oscilador da prévia no navegador).
        return "aevalsrc='0.5*sin(2*PI*%d*t)':s=48000:d=%s" % (f, d)
    if tipo == "ruido":
        return "anoisesrc=r=48000:c=white:a=0.5:d=%s,lowpass=f=7000" % d
    if tipo == "vento":
        return "anoisesrc=r=48000:c=brown:a=0.5:d=%s,lowpass=f=500,volume=1.6" % d
    if tipo == "radio":
        return "anoisesrc=r=48000:c=white:a=0.5:d=%s,bandpass=f=1800:width_type=q:w=1.5,volume=2.5" % d
    return None


AFMT = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"


def _marcas_de_cor(path):
    """Flags do ffmpeg que copiam as marcas de cor do vídeo original pra saída."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=color_range,color_space,color_transfer,color_primaries",
                            "-of", "json", path], capture_output=True, timeout=60)
        st = (json.loads(r.stdout or b"{}").get("streams") or [{}])[0]
    except Exception:
        return []
    out = []
    for chave, flag in (("color_primaries", "-color_primaries"), ("color_transfer", "-color_trc"),
                        ("color_space", "-colorspace"), ("color_range", "-color_range")):
        v = st.get(chave)
        if v and v != "unknown" and re.match(r"^[\w-]+$", v):
            out += [flag, v]
    return out


# HDR (iPhone grava em HLG): converte pra cor normal (SDR BT.709) já na
# exportação. Só marcar o arquivo como HDR não bastava: player do Windows,
# WhatsApp e afins mostravam a imagem lavada. No teste custou ~1% de tempo.
TONEMAP_SDR = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable,"
               "zscale=t=bt709:m=bt709:r=tv,format=yuv420p")
SDR_FLAGS = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]


def _eh_hdr(marcas):
    return any(v in ("arib-std-b67", "smpte2084") for v in marcas)


def _dims_exibidas(path, tmp):
    """Largura/altura do quadro como ele aparece (já girado, se for vídeo de celular)."""
    # Não usa o _ffprobe: num PNG a duração vem "N/A", ele caía no padrão
    # 720x1280 e os borrões girados saíam menores e deslocados num vídeo 1080p.
    q = os.path.join(tmp, "quadro.png")
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", path,
                    "-frames:v", "1", q], capture_output=True, timeout=60)
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height", "-of", "csv=p=0", q],
                       capture_output=True, timeout=60)
    w, h = [int(x) for x in r.stdout.decode(errors="ignore").strip().split(",")[:2]]
    if w < 16 or h < 16:
        raise RuntimeError("não consegui ler o tamanho do vídeo")
    return (w, h)


def _borrao_girado(a, i, dims, raio_rel, atual, quando, prox):
    """Borrão girado: recorta a caixa que envolve o retângulo girado, borra e
    deixa transparente o que fica fora do retângulo (canal alfa via geq)."""
    FW, FH = dims
    rw, rh = max(4.0, _num(a["w"]) * FW), max(4.0, _num(a["h"]) * FH)
    cx, cy = (_num(a["x"]) + _num(a["w"]) / 2) * FW, (_num(a["y"]) + _num(a["h"]) / 2) * FH
    t = math.radians(max(-180.0, min(180.0, _num(a.get("rot")))))
    c, s = math.cos(t), math.sin(t)
    bw, bh = rw * abs(c) + rh * abs(s), rw * abs(s) + rh * abs(c)
    x0, y0 = max(0, int(math.floor(cx - bw / 2))), max(0, int(math.floor(cy - bh / 2)))
    x1, y1 = min(FW, int(math.ceil(cx + bw / 2))), min(FH, int(math.ceil(cy + bh / 2)))
    x0 -= x0 % 2; y0 -= y0 % 2
    cw, ch = max(2, (x1 - x0) // 2 * 2), max(2, (y1 - y0) // 2 * 2)
    raio = max(1, min(int(raio_rel * FW), min(cw, ch) // 2 - 1))
    # Ponto (X,Y) do recorte em coordenadas do retângulo (desfazendo o giro).
    dx, dy = "(X+%d-%.2f)" % (x0, cx), "(Y+%d-%.2f)" % (y0, cy)
    alfa = ("255*lte(abs(%s*%.6f+%s*%.6f),%.2f)*lte(abs(%s*%.6f-%s*%.6f),%.2f)"
            % (dx, c, dy, s, rw / 2, dy, c, dx, s, rh / 2))
    return [
        # enable: fora do tempo do borrão, boxblur e geq só repassam o quadro
        # (o geq é caro: rodando o vídeo todo, comia mais da metade da exportação).
        "[c%d]crop=%d:%d:%d:%d,boxblur=luma_radius=%d:luma_power=2:chroma_radius=%d:chroma_power=2:enable='%s',"
        "format=yuva420p,geq=lum='lum(X,Y)':cb='cb(X,Y)':cr='cr(X,Y)':a='%s':enable='%s'[b%d]"
        % (i, cw, ch, x0, y0, raio, max(1, min(raio // 2, min(cw, ch) // 4 - 1)), quando, alfa, quando, i),
        "%s[b%d]overlay=x=%d:y=%d:enable='%s'%s" % (atual, i, x0, y0, quando, prox),
    ]


def _censurar(body):
    bucket = body.get("bucket") or "criativos"
    inp, out = body.get("input_path"), body.get("output_path")
    if not inp or not out:
        return ({"error": "input_path/output_path ausente"}, 400)
    trechos = [t for t in (body.get("trechos") or []) if _num(t.get("fim")) > _num(t.get("ini"))][:2000]
    areas = [a for a in (body.get("areas") or []) if all(k in a for k in ("x", "y", "w", "h"))][:200]
    janelas = [j for j in (body.get("janelas") or []) if len(j) == 2 and _num(j[1]) > _num(j[0])][:2000]
    raio_rel = max(0.001, min(0.2, _num(body.get("raio_rel"), 0.036)))
    # Só o áudio: pula a imagem inteira (a parte pesada) e devolve um MP3 pra
    # conferir a censura em segundos.
    so_audio = bool(body.get("so_audio"))
    if so_audio:
        areas = []

    tmp = tempfile.mkdtemp(prefix="censura_")
    try:
        ent = os.path.join(tmp, "in" + (os.path.splitext(inp)[1].lower() or ".mp4"))
        _storage_baixar(bucket, inp, ent)
        tem_audio = _tem_audio(ent)
        if so_audio and not tem_audio:
            return ({"error": "esse vídeo não tem áudio"}, 400)

        args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", ent]
        partes, n_in = [], 1

        # ---- áudio ----
        mapa_audio = None
        if tem_audio and trechos:
            cad = "[0:a]" + AFMT
            for t in trechos:
                g = max(0.0, min(2.0, _num(t.get("voz"), 1.0)))
                if abs(g - 1) > 1e-3:
                    cad += ",volume=volume=%.4f:enable='between(t,%.3f,%.3f)'" % (g, _num(t["ini"]), _num(t["fim"]))
            partes.append(cad + "[voz]")

            # Arquivos de efeito: baixa cada um uma vez só e divide com asplit.
            arquivos = {}
            for t in trechos:
                c = t.get("arquivo")
                if t.get("sfx") == "arquivo" and c and c not in arquivos:
                    dest = os.path.join(tmp, "sfx%d%s" % (len(arquivos), os.path.splitext(c)[1] or ".mp3"))
                    try:
                        _storage_baixar(bucket, c, dest)
                    except Exception:
                        arquivos[c] = None   # sumiu da biblioteca: o trecho fica só com a voz editada
                        continue
                    arquivos[c] = n_in
                    args += ["-i", dest]
                    n_in += 1
            usos = {}
            for t in trechos:
                if t.get("sfx") == "arquivo" and arquivos.get(t.get("arquivo")):
                    usos[t["arquivo"]] = usos.get(t["arquivo"], 0) + 1
            rotulos = {}
            for c, k in usos.items():
                idx = arquivos[c]
                nomes = ["[f%d_%d]" % (idx, i) for i in range(k)]
                if k > 1:
                    partes.append("[%d:a]%s,asplit=%d%s" % (idx, AFMT, k, "".join(nomes)))
                else:
                    partes.append("[%d:a]%s%s" % (idx, AFMT, nomes[0]))
                rotulos[c] = nomes

            efeitos = []
            for i, t in enumerate(trechos):
                ini, fim = _num(t["ini"]), _num(t["fim"])
                dur = fim - ini
                ganho = max(0.0, min(4.0, _num(t.get("sfx_ganho"), 0.4)))
                ms = int(round(ini * 1000))
                if t.get("sfx") == "arquivo":
                    nomes = rotulos.get(t.get("arquivo") or "")
                    if not nomes:
                        continue
                    # Som enviado toca inteiro a partir da palavra (igual à prévia).
                    partes.append("%safade=t=in:d=0.015,volume=%.4f,adelay=%d:all=1[e%d]" % (nomes.pop(), ganho, ms, i))
                else:
                    fonte = _fonte_sfx(t.get("sfx"), dur)
                    if not fonte:
                        continue
                    fade = min(0.015, dur / 3)
                    partes.append("%s,aformat=sample_fmts=fltp:channel_layouts=stereo,afade=t=in:d=%.3f,"
                                  "afade=t=out:st=%.3f:d=%.3f,volume=%.4f,adelay=%d:all=1[e%d]"
                                  % (fonte, fade, max(0.0, dur - fade), fade, ganho, ms, i))
                efeitos.append("[e%d]" % i)
            if efeitos:
                partes.append("[voz]%samix=inputs=%d:normalize=0:duration=first[aout]" % ("".join(efeitos), len(efeitos) + 1))
            else:
                partes.append("[voz]anull[aout]")
            mapa_audio = "[aout]"

        # ---- vídeo: borrão na legenda queimada ----
        mapa_video = None
        # Cada área pode trazer as próprias janelas (borrão de momento);
        # sem elas, vale a lista geral (palavras censuradas).
        def _quando(a):
            js = a.get("janelas")
            js = [j for j in js if len(j) == 2 and _num(j[1]) > _num(j[0])][:2000] if isinstance(js, list) else janelas
            return "+".join("between(t,%.3f,%.3f)" % (_num(x), _num(y)) for x, y in js)
        areas = [a for a in areas if _quando(a)]
        if areas:
            k = len(areas)
            # Converte pra 8 bits UMA vez (vídeo de iPhone é 10 bits); sem isso cada
            # overlay convertia por conta própria.
            marcas = _marcas_de_cor(ent)
            hdr = _eh_hdr(marcas)
            partes.append("[0:v]%s,split=%d[base]%s" % (TONEMAP_SDR if hdr else "format=yuv420p", k + 1, "".join("[c%d]" % i for i in range(k))))
            atual = "[base]"
            dims = _dims_exibidas(ent, tmp) if any(abs(_num(a.get("rot"))) > 0.05 for a in areas) else None
            for i, a in enumerate(areas):
                if dims and abs(_num(a.get("rot"))) > 0.05:
                    prox = "[v%d]" % i
                    partes.extend(_borrao_girado(a, i, dims, raio_rel, atual, _quando(a), prox))
                    atual = prox
                    continue
                ax, ay = max(0.0, min(0.98, _num(a["x"]))), max(0.0, min(0.98, _num(a["y"])))
                aw, ah = max(0.02, min(1.0 - ax, _num(a["w"]))), max(0.02, min(1.0 - ay, _num(a["h"])))
                # Tudo em expressão do próprio quadro: funciona em vídeo girado
                # de celular (as dimensões já chegam na orientação certa).
                # Raio = raio_rel × largura do VÍDEO (w aqui é a largura do recorte).
                raio = "%.5f*w/%.5f" % (raio_rel, aw)
                partes.append(
                    "[c%d]crop=w='trunc(iw*%.5f/2)*2':h='trunc(ih*%.5f/2)*2':x='trunc(iw*%.5f/2)*2':y='trunc(ih*%.5f/2)*2',"
                    "boxblur=luma_radius='max(1,min(%s,min(w,h)/2-1))':luma_power=2:"
                    "chroma_radius='max(1,min(%s/2,min(cw,ch)/2-1))':chroma_power=2:enable='%s'[b%d]"
                    % (i, aw, ah, ax, ay, raio, raio, _quando(a), i))
                prox = "[v%d]" % i
                partes.append("%s[b%d]overlay=x='trunc(W*%.5f/2)*2':y='trunc(H*%.5f/2)*2':enable='%s'%s"
                              % (atual, i, ax, ay, _quando(a), prox))
                atual = prox
            mapa_video = atual

        if partes:
            script = os.path.join(tmp, "filtros.txt")
            with open(script, "w", encoding="utf-8") as fh:
                fh.write(";\n".join(partes))
            args += ["-filter_complex_script", script]
        if so_audio:
            args += ["-map", mapa_audio or "0:a:0", "-vn", "-c:a", "libmp3lame", "-b:a", "192k"]
            saida = os.path.join(tmp, "out.mp3")
            args += [saida]
            t0 = time.time()
            r = subprocess.run(args, capture_output=True, timeout=600)
            if r.returncode != 0 or not os.path.exists(saida):
                return ({"error": "ffmpeg: " + _erro_ffmpeg(r)}, 500)
            _storage_subir(bucket, out, saida, content_type="audio/mpeg")
            return ({"ok": True, "segundos": round(time.time() - t0, 1)}, 200)
        args += ["-map", mapa_video or "0:v:0"]
        if mapa_audio:
            args += ["-map", mapa_audio, "-c:a", "aac", "-b:a", "192k"]
        elif tem_audio:
            args += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "192k"]
        if mapa_video:
            args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", "-threads", "0"]
            # HDR já saiu convertido pra SDR no filtro; o resto mantém as marcas do original.
            args += SDR_FLAGS if hdr else marcas
        else:
            args += ["-c:v", "copy"]   # sem borrão: imagem intacta, sai em segundos
        saida = os.path.join(tmp, "out.mp4")
        args += ["-movflags", "+faststart", saida]

        t0 = time.time()
        r = subprocess.run(args, capture_output=True, timeout=1800)
        if r.returncode != 0 or not os.path.exists(saida):
            return ({"error": "ffmpeg: " + _erro_ffmpeg(r)}, 500)
        _storage_subir(bucket, out, saida)
        return ({"ok": True, "segundos": round(time.time() - t0, 1)}, 200)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.route("/censor_render", methods=["POST"])
def censor_render():
    key = request.args.get("key")
    if APIKEY and key != APIKEY:
        return jsonify(error="nao autorizado"), 401
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return jsonify(error="storage não configurado no servidor"), 500
    body = request.get_json(silent=True) or {}
    jid = uuid.uuid4().hex
    _cjob(jid, status="na_fila")

    def rodar():
        _cjob(jid, status="rodando")
        try:
            return _censurar(body)
        except Exception as e:
            return {"error": "falha: %s" % e}, 500

    def tarefa():
        # Só áudio é leve: não espera na fila atrás de uma exportação de vídeo.
        if body.get("so_audio"):
            payload, status = rodar()
        else:
            with CENSURA_TRAVA:
                payload, status = rodar()
        if status == 200:
            _cjob(jid, status="pronto", segundos=payload.get("segundos"))
        else:
            _cjob(jid, status="erro", erro=payload.get("error") or "falhou")

    threading.Thread(target=tarefa, daemon=True).start()
    return jsonify(ok=True, job_id=jid), 202


@app.route("/censor_status", methods=["GET"])
def censor_status():
    key = request.args.get("key")
    if APIKEY and key != APIKEY:
        return jsonify(error="nao autorizado"), 401
    with CENSURA_LOCK:
        j = dict(CENSURA_JOBS.get(request.args.get("job") or "") or {})
    if not j:
        return jsonify(error="job desconhecido"), 404
    return jsonify(ok=True, **j)


# ---------------------------------------------------------------------------
# Editor de Censura: "Achar no vídeo". Lê (OCR) os quadros perto de quando a
# palavra é falada e devolve onde e quando o texto aparece ESCRITO na tela —
# vira um borrão de momento já no lugar. O vídeo não é baixado inteiro: o
# ffmpeg pula direto pro trecho no Storage (requisições com Range).
# POST /censor_achar {bucket, path, ini, fim, texto} → {job_id}
# GET  /censor_status?job=  → {status, resultado?}
# ---------------------------------------------------------------------------
_OCR = None
_OCR_TRAVA = threading.Lock()


def _ocr():
    global _OCR
    if _OCR is None:
        from rapidocr_onnxruntime import RapidOCR
        _OCR = RapidOCR()
    return _OCR


def _norm_txt(s):
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    return "".join(c for c in s if c.isalnum())


def _parece(det, alvo_palavras, alvo_junto):
    """A detecção do OCR é (parte de) o texto procurado?"""
    import difflib
    d = _norm_txt(det)
    if len(d) < 2:
        return False
    if alvo_junto and (alvo_junto in d or (len(d) >= 3 and d in alvo_junto)):
        return True
    for p in alvo_palavras:
        if len(p) < 3:
            continue
        if p in d or difflib.SequenceMatcher(None, d, p).ratio() >= 0.7:
            return True
    return difflib.SequenceMatcher(None, d, alvo_junto).ratio() >= 0.6 if alvo_junto else False


def _achar_texto(body):
    bucket = body.get("bucket") or ""
    path = body.get("path") or ""
    texto = str(body.get("texto") or "")[:200]
    ini = max(0.0, _num(body.get("ini")))
    fim = max(ini + 0.1, _num(body.get("fim"), ini + 1))
    if not bucket or not path or not _norm_txt(texto):
        return {"error": "faltou vídeo ou texto"}, 400
    palavras = [_norm_txt(p) for p in texto.split() if _norm_txt(p)]
    junto = _norm_txt(texto)

    # O texto na tela costuma entrar um pouco antes da fala e sair depois.
    de = max(0.0, ini - 1.5)
    ate = min(fim + 2.5, de + 15.0)   # texto na tela dura segundos: nunca lê o vídeo inteiro
    fps = 5.0
    url = f"{SUPABASE_URL}/storage/v1/object/{bucket}/{urllib.parse.quote(path)}"
    tmp = tempfile.mkdtemp(prefix="achar-")
    try:
        args = ["ffmpeg", "-y", "-v", "error",
                "-headers", f"Authorization: Bearer {SUPABASE_SERVICE_KEY}\r\n",
                "-ss", f"{de:.3f}", "-i", url, "-t", f"{ate - de:.3f}",
                "-vf", f"fps={fps},scale='min(720,iw)':-2", "-q:v", "3",
                os.path.join(tmp, "q%04d.jpg")]
        r = subprocess.run(args, capture_output=True, timeout=300)
        quadros = sorted(f for f in os.listdir(tmp) if f.endswith(".jpg"))
        if not quadros:
            return {"error": "não consegui ler os quadros do vídeo: " + _erro_ffmpeg(r)}, 500

        from PIL import Image
        achados = []  # (t, x1, y1, x2, y2) normalizados
        vistos = []
        eng = _ocr()
        for n, f in enumerate(quadros):
            fp = os.path.join(tmp, f)
            with Image.open(fp) as im:
                W, H = im.size
            res, _ = eng(fp)
            t = de + n / fps
            caixas = []
            for item in res or []:
                box, det = item[0], item[1]
                if len(vistos) < 40 and det:
                    vistos.append(det)
                if _parece(det, palavras, junto):
                    xs = [p[0] for p in box]
                    ys = [p[1] for p in box]
                    caixas.append((min(xs) / W, min(ys) / H, max(xs) / W, max(ys) / H))
            if caixas:
                achados.append((t, min(c[0] for c in caixas), min(c[1] for c in caixas),
                                max(c[2] for c in caixas), max(c[3] for c in caixas)))
        if not achados:
            return {"achou": False, "lidos": vistos[:15]}, 200

        # Junta quadros seguidos em trechos e fica com o que mais encosta na fala.
        passo = 1.0 / fps
        trechos = []
        for a in achados:
            if trechos and a[0] - trechos[-1][-1][0] <= passo * 2.5:
                trechos[-1].append(a)
            else:
                trechos.append([a])

        def nota(tr):
            t0, t1 = tr[0][0], tr[-1][0] + passo
            sobre = max(0.0, min(t1, fim) - max(t0, ini))
            return (sobre, len(tr), -abs(t0 - ini))
        melhor = max(trechos, key=nota)
        x1 = min(a[1] for a in melhor); y1 = min(a[2] for a in melhor)
        x2 = max(a[3] for a in melhor); y2 = max(a[4] for a in melhor)
        # Folga: fonte que muda de tamanho entre quadros e borda do borrão.
        fx, fy = (x2 - x1) * 0.06 + 0.01, (y2 - y1) * 0.15 + 0.008
        x1, y1 = max(0.0, x1 - fx), max(0.0, y1 - fy)
        x2, y2 = min(1.0, x2 + fx), min(1.0, y2 + fy)
        t0 = max(0.0, melhor[0][0] - passo * 0.5)
        t1 = melhor[-1][0] + passo * 1.5
        return {"achou": True, "x": round(x1, 4), "y": round(y1, 4), "w": round(x2 - x1, 4), "h": round(y2 - y1, 4),
                "ini": round(t0, 2), "fim": round(t1, 2), "quadros": len(melhor), "total": len(quadros)}, 200
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.route("/censor_achar", methods=["POST"])
def censor_achar():
    key = request.args.get("key")
    if APIKEY and key != APIKEY:
        return jsonify(error="nao autorizado"), 401
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return jsonify(error="storage não configurado no servidor"), 500
    body = request.get_json(silent=True) or {}
    jid = uuid.uuid4().hex
    _cjob(jid, status="na_fila")

    def tarefa():
        with _OCR_TRAVA:
            _cjob(jid, status="rodando")
            try:
                payload, status = _achar_texto(body)
            except Exception as e:
                payload, status = {"error": "falha: %s" % e}, 500
        if status == 200:
            _cjob(jid, status="pronto", resultado=payload)
        else:
            _cjob(jid, status="erro", erro=payload.get("error") or "falhou")

    threading.Thread(target=tarefa, daemon=True).start()
    return jsonify(ok=True, job_id=jid), 202



# Lê o texto escrito no vídeo INTEIRO uma vez (3 quadros/s) e salva no
# Storage; o editor busca nesse resultado na hora, sem voltar aqui.
# POST /censor_ocr {bucket, path, out_path} → {job_id}; status com progresso.
def _ocr_video_todo(body, jid):
    bucket = body.get("bucket") or ""
    path = body.get("path") or ""
    out = body.get("out_path") or ""
    if not bucket or not path or not out:
        return {"error": "faltou vídeo"}, 400
    fps = 3.0
    url = f"{SUPABASE_URL}/storage/v1/object/{bucket}/{urllib.parse.quote(path)}"
    tmp = tempfile.mkdtemp(prefix="ocr-")
    try:
        _cjob(jid, fase="extraindo quadros")
        args = ["ffmpeg", "-y", "-v", "error",
                "-headers", f"Authorization: Bearer {SUPABASE_SERVICE_KEY}\r\n",
                "-i", url, "-vf", f"fps={fps},scale='min(720,iw)':-2", "-q:v", "3",
                os.path.join(tmp, "q%05d.jpg")]
        r = subprocess.run(args, capture_output=True, timeout=1200)
        quadros = sorted(f for f in os.listdir(tmp) if f.endswith(".jpg"))
        if not quadros:
            return {"error": "não consegui ler os quadros do vídeo: " + _erro_ffmpeg(r)}, 500
        from PIL import Image
        eng = _ocr()
        saida = []
        total = len(quadros)
        for n, f in enumerate(quadros):
            fp = os.path.join(tmp, f)
            with Image.open(fp) as im:
                W, H = im.size
            res, _ = eng(fp)
            dets = []
            for item in res or []:
                box, det = item[0], item[1]
                if not det or not _norm_txt(det):
                    continue
                xs = [p[0] for p in box]
                ys = [p[1] for p in box]
                dets.append([det, round(min(xs) / W, 4), round(min(ys) / H, 4), round(max(xs) / W, 4), round(max(ys) / H, 4)])
            if dets:
                saida.append({"t": round((n + 0.5) / fps, 2), "d": dets})
            if n % 5 == 0:
                _cjob(jid, fase="lendo", feito=n + 1, total=total)
            try:
                os.remove(fp)
            except OSError:
                pass
        arq = os.path.join(tmp, "ocr.json")
        with open(arq, "w", encoding="utf-8") as fh:
            json.dump({"fps": fps, "quadros": total, "itens": saida}, fh, ensure_ascii=False)
        _storage_subir(bucket, out, arq, content_type="application/json")
        return {"ok": True, "quadros": total}, 200
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.route("/censor_ocr", methods=["POST"])
def censor_ocr():
    key = request.args.get("key")
    if APIKEY and key != APIKEY:
        return jsonify(error="nao autorizado"), 401
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return jsonify(error="storage não configurado no servidor"), 500
    body = request.get_json(silent=True) or {}
    jid = uuid.uuid4().hex
    _cjob(jid, status="na_fila")

    def tarefa():
        with _OCR_TRAVA:
            _cjob(jid, status="rodando")
            try:
                payload, status = _ocr_video_todo(body, jid)
            except Exception as e:
                payload, status = {"error": "falha: %s" % e}, 500
        if status == 200:
            _cjob(jid, status="pronto", resultado=payload)
        else:
            _cjob(jid, status="erro", erro=payload.get("error") or "falhou")

    threading.Thread(target=tarefa, daemon=True).start()
    return jsonify(ok=True, job_id=jid), 202


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8082")))
