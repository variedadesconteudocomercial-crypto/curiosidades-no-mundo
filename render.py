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
import re
import subprocess
import sys
import time

import numpy as np
import requests
from faster_whisper import WhisperModel

W, H, FPS = 1080, 1920, 30
LEGENDA_Y = 1380          # altura do centro da legenda (72% da tela)
MAX_PALAVRAS = 3          # palavras por bloco de legenda
MAX_CARACTERES = 18
COR_DESTAQUE = "&H0000E5FF&"   # amarelo (formato BGR do ASS)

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
    """Decodifica a narracao com o ffmpeg (16 kHz, mono) sem depender do PyAV."""
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(audio),
         "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
        capture_output=True,
    )
    if r.returncode != 0 or not r.stdout:
        print(r.stderr.decode(errors="replace")[-2000:], file=sys.stderr)
        raise RuntimeError("nao consegui ler o audio da narracao")
    return np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768.0


IDIOMA = "pt"  # idioma da narracao (o pipeline troca conforme o canal)


def legendas(audio, texto, duracao):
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

    # O roteiro como referencia ajuda na grafia, mas as vezes faz o Whisper inventar uma frase
    # (aconteceu em ingles). Se vierem bem menos palavras que o roteiro, transcreve sem a referencia.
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

    # Agrupa em blocos curtos: no maximo 3 palavras, quebra em pontuacao ou pausa.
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


def main():
    payload = json.loads(os.environ["PAYLOAD"])
    log(f"job {os.environ.get('JOB_ID')}")
    audio = baixar(payload["audio_url"], work / "narracao.audio")
    montar(audio, payload.get("clipes", []), float(payload["duracao"]), payload.get("texto", ""))


def montar(audio, clipes, duracao, texto=""):
    """Gera out/video.mp4 a partir da narracao (arquivo local) e das URLs dos clipes."""
    clipes = [c for c in clipes if c]
    if len(clipes) < 2:
        raise RuntimeError("clipes insuficientes para montar o video")
    log(f"{len(clipes)} clipes, {duracao:.2f}s")

    # 1) Cada clipe vira um trecho 1080x1920 do mesmo tamanho (corta o centro, repete se for curto).
    por_clipe = duracao / len(clipes)
    trechos = []
    for i, url in enumerate(clipes):
        bruto = baixar(url, work / f"clipe{i}.mp4")
        trecho = work / f"trecho{i}.mp4"
        rodar([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-stream_loop", "-1", "-i", bruto, "-t", f"{por_clipe:.3f}", "-an",
            "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},setsar=1,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", trecho,
        ])
        trechos.append(trecho)
    lista = work / "lista.txt"
    lista.write_text("".join(f"file '{t.name}'\n" for t in trechos), encoding="utf-8")

    # 2) Legendas palavra por palavra a partir da propria narracao.
    ass = legendas(audio, texto, duracao)

    # 3) Junta os trechos, coloca a narracao e queima as legendas.
    log("montando o video final")
    rodar([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", lista,
        "-i", audio,
        "-filter_complex", f"[0:v]subtitles={ass.as_posix()}[v]",
        "-map", "[v]", "-map", "1:a",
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
