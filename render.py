"""Monta um Short vertical (1080x1920) a partir do payload enviado pelo n8n.

PAYLOAD (variavel de ambiente, JSON):
  audio_url  - narracao (WAV/MP3) com link publico
  clipes     - lista de URLs de videos (Pixabay), na ordem em que aparecem
  duracao    - duracao final do video em segundos
  texto      - texto narrado (ajuda o Whisper a acertar as palavras)

Saida: out/video.mp4
"""
import json
import os
import pathlib
import random
import re
import subprocess
import sys
import time

import numpy as np
import requests
from faster_whisper import WhisperModel

W, H, FPS = 1080, 1920, 30
LEGENDA_Y = 1380
MAX_PALAVRAS = 3
MAX_CARACTERES = 18
COR_DESTAQUE = "&H0000E5FF&"

MIN_CLIPE = 2.0
FOLGA_CORTE = 1.5
ZOOM = 0.06
MUSICA_DIR = pathlib.Path("musica")
MUSICA_VOLUME = float(os.environ.get("MUSICA_VOLUME", "0.12"))

work = pathlib.Path("work")
out = pathlib.Path("out")
work.mkdir(exist_ok=True)
out.mkdir(exist_ok=True)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def baixar(url, destino):
    for tentativa in range(1, 4):
        try:
            with requests.get(url, stream=True, timeout=120,
                              headers={"User-Agent": "Mozilla/5.0"}) as r:
                r.raise_for_status()
                if "text/html" in r.headers.get("content-type", ""):
                    raise RuntimeError(f"a URL devolveu uma pagina HTML, nao um arquivo: {url}")
                with open(destino, "wb") as f:
                    for parte in r.iter_content(1 << 20):
                        f.write(parte)
            return destino
        except Exception as e:  # noqa: BLE001
            log(f"falha ao baixar ({tentativa}/3): {e}")
            if tentativa == 3:
                raise
            time.sleep(3 * tentativa)


def rodar(cmd):
    log(" ".join(str(c) for c in cmd[:6]) + " ...")
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr[-4000:], file=sys.stderr)
        raise RuntimeError(f"ffmpeg falhou ({r.returncode})")


def tempo_ass(s):
    s = max(0.0, s)
    h = int(s // 3600)
    m = int(s % 3600 // 60)
    seg = s % 60
    return f"{h}:{m:02d}:{seg:05.2f}"


def limpar(palavra):
    return re.sub(r"[{}\\]", "", palavra).strip()


def carregar_audio(audio):
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(audio),
         "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
        capture_output=True,
    )
    if r.returncode != 0 or not r.stdout:
        print(r.stderr.decode(errors="replace")[-2000:], file=sys.stderr)
        raise RuntimeError("nao consegui ler o audio da narracao")
    return np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768.0


IDIOMA = "pt"


def palavras_da_narracao(audio, texto):
    """Transcreve a narracao e devolve [{"p": palavra, "ini": s, "fim": s}, ...]."""
    log("transcrevendo a narracao com Whisper")
    modelo = WhisperModel("small", device="cpu", compute_type="int8")
    som = carregar_audio(audio)

    def transcrever(prompt):
        segmentos, _ = modelo.transcribe(som, language=IDIOMA, word_timestamps=True, beam_size=5,
                                         initial_prompt=prompt)
        lista = []
        for seg in segmentos:
            for w in seg.words or []:
                p = limpar(w.word)
                if p:
                    lista.append({"p": p, "ini": float(w.start), "fim": float(w.end)})
        return lista

    esperado = len((texto or "").split())
    palavras = transcrever((texto or "")[:600] or None)
    if texto and len(palavras) < 0.6 * esperado:
        log(f"so {len(palavras)} de ~{esperado} palavras: transcrevendo de novo sem o roteiro de referencia")
        outra = transcrever(None)
        if len(outra) > len(palavras):
            palavras = outra
    log(f"{len(palavras)} palavras com tempo")
    if not palavras:
        raise RuntimeError("o Whisper nao encontrou palavras na narracao")
    return palavras


def pontos_de_corte(palavras, duracao, n):
    """Instantes (s) em que o clipe troca: ate n-1 cortes, de preferencia no fim de uma frase
    ou numa pausa da fala. O 1o clipe cobre o gancho (corta no fim da 1a frase)."""
    n = min(n, int(duracao // MIN_CLIPE))
    if n < 2:
        return []
    cands = []  # (instante, e_fim_de_frase)
    for i, w in enumerate(palavras[:-1]):
        prox = palavras[i + 1]
        fim_frase = bool(re.search(r"[.!?]$", w["p"]))
        if fim_frase or prox["ini"] - w["fim"] > 0.35:
            cands.append(((w["fim"] + prox["ini"]) / 2, fim_frase))

    cortes = []
    ultimo = 0.0

    def valido(t, restantes):
        return t - ultimo >= MIN_CLIPE and duracao - t >= MIN_CLIPE * (restantes + 1)

    for k in range(1, n):
        restantes = n - 1 - k
        if k == 1 and n >= 4:
            gancho = [t for t, fim in cands if fim and 2.5 <= t <= 8.0 and valido(t, restantes)]
            if gancho:
                cortes.append(gancho[0])
                ultimo = gancho[0]
                continue
        ideal = ultimo + (duracao - ultimo) / (n - k + 1)
        perto = [t for t, _ in cands if abs(t - ideal) <= FOLGA_CORTE and valido(t, restantes)]
        t = min(perto, key=lambda x: abs(x - ideal)) if perto else ideal
        if not valido(t, restantes):
            break
        cortes.append(t)
        ultimo = t
    return cortes


def legendas(palavras, duracao):
    blocos, atual = [], []
    for i, w in enumerate(palavras):
        atual.append(w)
        prox = palavras[i + 1] if i + 1 < len(palavras) else None
        texto_bloco = " ".join(x["p"] for x in atual)
        if (prox is None or len(atual) >= MAX_PALAVRAS
                or len(texto_bloco) >= MAX_CARACTERES
                or re.search(r"[.,!?;:]$", w["p"])
                or prox["ini"] - w["fim"] > 0.6):
            blocos.append(atual)
            atual = []

    linhas = []
    for b, bloco in enumerate(blocos):
        inicio_prox_bloco = blocos[b + 1][0]["ini"] if b + 1 < len(blocos) else duracao
        for k, w in enumerate(bloco):
            ini = w["ini"]
            if k + 1 < len(bloco):
                fim = bloco[k + 1]["ini"]
            else:
                fim = min(w["fim"] + 0.25, inicio_prox_bloco)
            if fim <= ini:
                fim = ini + 0.05
            partes = []
            for j, x in enumerate(bloco):
                t = x["p"].upper()
                if j == k:
                    t = "{\\c" + COR_DESTAQUE + "\\fscx112\\fscy112}" + t + "{\\r}"
                partes.append(t)
            linhas.append(
                f"Dialogue: 0,{tempo_ass(ini)},{tempo_ass(fim)},Legenda,,0,0,0,,"
                f"{{\\an5\\pos({W // 2},{LEGENDA_Y})}}" + " ".join(partes)
            )

    cabecalho = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Legenda,Montserrat ExtraBold,92,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,3,5,80,80,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    arq = work / "legenda.ass"
    arq.write_text(cabecalho + "\n".join(linhas) + "\n", encoding="utf-8")
    return arq


def escolher_musica():
    """Sorteia uma faixa da pasta musica/ (mp3, wav, m4a ou ogg). Sem pasta, o video sai sem musica."""
    if not MUSICA_DIR.is_dir():
        return None
    faixas = [p for p in sorted(MUSICA_DIR.iterdir()) if p.suffix.lower() in {".mp3", ".wav", ".m4a", ".ogg"}]
    return random.choice(faixas) if faixas else None


def filtro_visual(i, dur):
    """Enquadra em 1080x1920, aplica zoom lento (entra nos clipes pares, sai nos impares)
    e o visual dark: mais contraste, menos cor e vinheta nas bordas."""
    if i % 2 == 0:
        zoom = f"1+{ZOOM}*t/{dur:.2f}"
    else:
        zoom = f"{1 + ZOOM}-{ZOOM}*t/{dur:.2f}"
    return (f"fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
            f"scale=w='trunc({W}*max(1,{zoom})/2+0.5)*2':h='trunc({H}*max(1,{zoom})/2+0.5)*2':eval=frame,"
            f"crop={W}:{H},"
            f"eq=contrast=1.12:brightness=-0.05:saturation=0.8,vignette=angle=PI/5,"
            f"setsar=1,format=yuv420p")


def main():
    payload = json.loads(os.environ["PAYLOAD"])
    log(f"job {os.environ.get('JOB_ID')}")
    audio = baixar(payload["audio_url"], work / "narracao.audio")
    montar(audio, payload.get("clipes", []), float(payload["duracao"]), payload.get("texto", ""))


def montar(audio, clipes, duracao, texto=""):
    clipes = [c for c in clipes if c]
    if len(clipes) < 2:
        raise RuntimeError("clipes insuficientes para montar o video")
    log(f"{len(clipes)} clipes, {duracao:.2f}s")

    # 1) Transcreve primeiro: o tempo das palavras decide quando cada clipe troca.
    palavras = palavras_da_narracao(audio, texto)
    cortes = pontos_de_corte(palavras, duracao, len(clipes))
    clipes = clipes[:len(cortes) + 1]
    limites = [0.0] + cortes + [duracao]
    duracoes = [b - a for a, b in zip(limites, limites[1:])]
    log("duracao dos clipes: " + ", ".join(f"{d:.1f}s" for d in duracoes))

    # 2) Cada clipe vira um trecho 1080x1920 com a duracao da sua cena.
    trechos = []
    for i, url in enumerate(clipes):
        dur = duracoes[i]
        bruto = baixar(url, work / f"clipe{i}.mp4")
        trecho = work / f"trecho{i}.mp4"
        rodar([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-stream_loop", "-1", "-i", bruto, "-t", f"{dur:.3f}", "-an",
            "-vf", filtro_visual(i, dur),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", trecho,
        ])
        trechos.append(trecho)
    lista = work / "lista.txt"
    lista.write_text("".join(f"file '{t.name}'\n" for t in trechos), encoding="utf-8")

    ass = legendas(palavras, duracao)

    log("montando o video final")
    entradas = ["-f", "concat", "-safe", "0", "-i", lista, "-i", audio]
    filtro = f"[0:v]subtitles={ass.as_posix()}[v]"
    mapa_audio = "1:a"
    musica = escolher_musica()
    if musica:
        log(f"musica de fundo: {musica.name}")
        entradas += ["-stream_loop", "-1", "-i", musica]
        fim = max(0.0, duracao - 1.5)
        filtro += (f";[1:a]apad[voz];[2:a]volume={MUSICA_VOLUME},afade=t=in:d=1,"
                   f"afade=t=out:st={fim:.2f}:d=1.5[mus];"
                   "[voz][mus]amix=inputs=2:duration=first:dropout_transition=0,volume=2[a]")
        mapa_audio = "[a]"
    rodar([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        *entradas,
        "-filter_complex", filtro,
        "-map", "[v]", "-map", mapa_audio,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-t", f"{duracao:.3f}", "-movflags", "+faststart",
        out / "video.mp4",
    ])
    tamanho = (out / "video.mp4").stat().st_size / 1e6
    log(f"pronto: out/video.mp4 ({tamanho:.1f} MB)")
    return out / "video.mp4"


if __name__ == "__main__":
    main()
