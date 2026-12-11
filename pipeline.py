"""Automacao completa dos Shorts de curiosidades, rodando no GitHub Actions.

Faz o mesmo que os workflows do n8n (Principal + Content + Media + Publish):
  1. le a planilha curiosidades_base e pega a primeira linha pendente
  2. gera titulo, roteiro e termos de busca com o Gemini
  3. gera a narracao com o Gemini TTS
  4. escolhe clipes no Pixabay que mostrem o assunto
  5. monta o video (render.py: FFmpeg + legendas com Whisper)
  6. envia ao YouTube (privado)
  7. atualiza a linha da planilha e grava uma linha na aba logs
  8. se a fila de pendentes estiver baixa, pede ao Gemini novas curiosidades e anexa na planilha

Segredos (Settings > Secrets and variables > Actions):
  GEMINI_API_KEY, PIXABAY_KEY, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET,
  GOOGLE_REFRESH_TOKEN (planilha) e GOOGLE_REFRESH_TOKEN_YOUTUBE (envio ao YouTube)
"""
import base64
import collections
import datetime as dt
import json
import os
import pathlib
import re
import struct
import sys
import time

import requests

import render

PLANILHA = os.environ.get("SHEET_ID", "1szV7XkdVgLtLf3MbO_u3CazfbN5f5At8l6e314PTiag")
ABA_BASE = "curiosidades_base"
ABA_LOGS = "logs"
MAX_TENTATIVAS = 3
FILA_MINIMA = 30      # abaixo disso o Gemini cria novas curiosidades
NOVAS_POR_VEZ = 40
# idiomas do titulo/descricao traduzidos (ingles, espanhol, frances, alemao, italiano, hindi, indonesio, japones, arabe)
IDIOMAS = ["en", "es", "fr", "de", "it", "hi", "id", "ja", "ar"]

# Um canal do YouTube por idioma. Cada canal tem seu projeto no Google Cloud (cota propria de envio)
# e suas colunas na planilha. O GitHub roda um job por canal (variavel CANAL).
CANAIS = {
    "pt": {
        "idioma": "portugues do Brasil", "lingua": "pt-BR", "whisper": "pt",
        "estilo": "Narrador brasileiro falando portugues do Brasil, tom animado e curioso, "
                  "ritmo dinamico de video curto para redes sociais.",
        "voz_reserva": "pt-BR-AntonioNeural",  # Edge-TTS, usada so se o Gemini TTS falhar
        "youtube": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN_YOUTUBE"),
        "colunas": {"status": "status", "url": "url_publicada", "data": "data_publicacao", "erro": "erro",
                    "tentativas": "tentativas", "titulo": "titulo"},
    },
    "en": {
        "idioma": "ingles americano", "lingua": "en", "whisper": "en",
        "estilo": "Energetic American English narrator, curious and upbeat tone, "
                  "fast-paced rhythm for short social media videos.",
        "voz_reserva": "en-US-AndrewNeural",  # Edge-TTS, usada so se o Gemini TTS falhar
        "youtube": ("YT_EN_CLIENT_ID", "YT_EN_CLIENT_SECRET", "YT_EN_REFRESH_TOKEN"),
        "colunas": {"status": "status_en", "url": "url_en", "data": "data_en", "erro": "erro_en",
                    "tentativas": "tentativas_en", "titulo": "titulo_en"},
    },
}
CANAL = os.environ.get("CANAL", "pt").strip() or "pt"
if CANAL not in CANAIS:
    raise SystemExit(f"CANAL desconhecido: {CANAL}")
CFG = CANAIS[CANAL]
PRIVACIDADE = os.environ.get("PRIVACY_STATUS", "private")

MODELOS_TEXTO = ["gemini-4-hydrogen", "gemini-3.5-flash-lite"]
MODELO_VOZ = "gemini-3.8-flash-tts"
VOZ = "Puck"

PROMPT_SISTEMA = """Voce escreve roteiros de videos curtos (YouTube Shorts) de curiosidades, em {idioma}.
Escreva titulo, gancho, roteiro, final, descricao e tags em {idioma}, mesmo que a curiosidade recebida esteja em outro idioma.
O video e narrado por voz sintetica sobre imagens de banco de videos, sem apresentador. Tudo o que voce escrever em gancho, roteiro e final sera lido em voz alta, em sequencia, como um texto unico.

Regras:
1. A curiosidade recebida e a base: use todos os fatos dela. Voce pode complementar apenas com fatos amplamente conhecidos e bem estabelecidos sobre o mesmo assunto. Nao invente numeros, datas, nomes, lugares ou fontes que nao estejam na curiosidade. Se nao tiver certeza de um dado, deixe de fora.
2. Va direto ao ponto: nada de saudacao, apresentacao ou "voce sabia que".
3. Linguagem falada e natural. Sem emojis, hashtags, listas, parenteses ou abreviacoes.
4. gancho: uma frase de ate 15 palavras, no estilo pedido em estilo_gancho, que faca a pessoa querer ver o resto.
5. roteiro: de 80 a 110 palavras, em frases curtas de ate 12 palavras. A cada 2 ou 3 frases, uma virada que quebre a expectativa (com "mas", "so que", "e tem mais"). Deixe o detalhe mais surpreendente para o fim. Nao repita o gancho.
6. final: uma frase de ate 15 palavras, uma pergunta ligada ao assunto que faca a pessoa querer responder nos comentarios. Nao peca para seguir nem para se inscrever.
7. titulo: ate 80 caracteres, que desperte curiosidade (ou um toque de misterio ou medo, quando combinar com o assunto), mas fiel ao conteudo. Nao prometa o que o video nao mostra.
8. assunto: o animal, objeto ou lugar principal da curiosidade, em ingles, com 1 ou 2 palavras (ex.: "octopus", "pyramid", "honey bee").
9. termos: de 4 a 6 buscas curtas em ingles para achar videos de fundo no Pixabay. TODAS devem conter o assunto e mostrar ele de formas diferentes (ex.: "octopus underwater", "octopus tentacles", "octopus swimming", "octopus camouflage"). Nunca use buscas genericas sem o assunto (ex.: "ocean coral reef", "sea creature"), nem abstratas (ex.: "curiosity", "fact").
10. descricao: 2 frases para a descricao do YouTube.
11. tags: de 5 a 10 palavras-chave em {idioma}.

Responda somente com um objeto JSON, sem nenhum texto antes ou depois, com exatamente estas chaves:
{{"titulo": "texto", "assunto": "texto", "gancho": "texto", "roteiro": "texto", "final": "texto", "termos": ["texto"], "descricao": "texto", "tags": ["texto"]}}"""

GENERICAS = {"underwater", "ocean", "sea", "close", "closeup", "deep", "life", "marine", "swimming", "view",
             "water", "the", "and", "with", "in", "of", "on", "up", "blue", "creature", "nature", "wild",
             "wildlife", "animal", "slow", "motion"}
BLOQUEADAS = {"cartoon", "animation", "animated", "3d", "illustration", "christmas", "santa", "logo", "text"}

log = render.log
work = render.work


def env(nome):
    v = os.environ.get(nome, "").strip()
    if not v:
        raise RuntimeError(f"segredo {nome} nao configurado no GitHub")
    return v


COTA_DIARIA = "dailyQuotaExhausted"


def cota_diaria(texto):
    """O 429 e de cota diaria (nao volta no mesmo dia)? O de cota por minuto continua com novas tentativas."""
    t = texto or ""
    return "PerDay" in t or "per day" in t.lower() or "uploadLimitExceeded" in t or "dailyLimitExceeded" in t


def pedir(metodo, url, tentativas=4, espera=5, aceitar=(), **kw):
    """requests com novas tentativas para erros temporarios (429/5xx/rede)."""
    kw.setdefault("timeout", 180)
    for n in range(1, tentativas + 1):
        try:
            r = requests.request(metodo, url, **kw)
        except requests.RequestException as e:
            # a mensagem do requests traz a URL completa (com chaves): nao repassar
            if n == tentativas:
                raise RuntimeError(f"falha de rede em {url.split('?')[0]}: {type(e).__name__}") from None
            log(f"falha de rede ({n}/{tentativas}): {type(e).__name__}")
            time.sleep(espera * n)
            continue
        if r.status_code in aceitar or r.ok:
            return r
        if r.status_code == 429 and cota_diaria(r.text):
            # cota do DIA esgotada: tentar de novo agora nao adianta (so amanha). Falha na hora para
            # o chamador passar ao proximo modelo, em vez de perder minutos esperando.
            raise RuntimeError(f"{url.split('?')[0]} respondeu 429: cota diaria esgotada ({COTA_DIARIA})")
        if r.status_code in (429, 500, 502, 503, 504) and n < tentativas:
            log(f"{url.split('?')[0]} respondeu {r.status_code}, tentando de novo ({n}/{tentativas})")
            time.sleep(espera * n)
            continue
        # numa linha so: o log do GitHub corta mensagens com varias linhas
        raise RuntimeError(f"{url.split('?')[0]} respondeu {r.status_code}: {' '.join(r.text.split())[:500]}")


# ---------------------------------------------------------------- Google
def letra(n):
    """Numero da coluna (0 = A) para letra da planilha."""
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def token_google(refresh_token, nome, cliente=("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")):
    cid, sec = env(cliente[0]), env(cliente[1])
    achado = re.search(r"1//[0-9A-Za-z_\-]+", refresh_token)
    if achado:
        refresh_token = achado.group(0)
    r = pedir("POST", "https://oauth2.googleapis.com/token", aceitar=(400, 401, 403), data={
        "client_id": cid, "client_secret": sec,
        "refresh_token": refresh_token, "grant_type": "refresh_token",
    })
    if r.ok:
        escopos = r.json().get("scope", "")
        log(f"login Google ({nome}) ok, permissoes: {escopos}")
        return {"Authorization": "Bearer " + r.json()["access_token"]}, escopos
    # diagnostico sem expor os valores: so formato e tamanho
    try:
        j = r.json()
        motivo = f"{j.get('error')} / {j.get('error_description')}"
    except ValueError:
        motivo = "resposta sem JSON"
    raise RuntimeError(
        f"login Google ({nome}) recusado: HTTP {r.status_code} {motivo}. "
        f"CLIENT_ID formato ok={bool(re.fullmatch(r'\d+-[a-z0-9]+\.apps\.googleusercontent\.com', cid))} "
        f"= {cid!r}; CLIENT_SECRET comeca com GOCSPX={sec.startswith('GOCSPX-')} tamanho={len(sec)}; "
        f"refresh token comeca com 1//={refresh_token.startswith('1//')} tamanho={len(refresh_token)}")


class Google:
    # Planilha: token GOOGLE_REFRESH_TOKEN. YouTube: token do canal (cada canal tem seu cliente OAuth).
    # O Google nao deixa Drive e YouTube no mesmo login. Se os dois tokens do canal pt estiverem trocados,
    # cada um e usado onde tem permissao.
    def __init__(self):
        tokens = [token_google(env("GOOGLE_REFRESH_TOKEN"), "GOOGLE_REFRESH_TOKEN")]
        cid, sec, ref = CFG["youtube"]
        yt = os.environ.get(ref, "").strip()
        if yt:
            tokens.append(token_google(yt, ref, (cid, sec)))
        achar = lambda escopo: next((h for h, esc in tokens if escopo in esc), None)
        self.h = achar("auth/spreadsheets")
        self.h_yt = next((h for h, esc in reversed(tokens) if "auth/youtube" in esc), None)
        if not self.h:
            raise RuntimeError("nenhum token tem permissao de planilha: refaca o Login 1 (Planilha + Drive) "
                               "e salve o token em GOOGLE_REFRESH_TOKEN")
        if not self.h_yt:
            raise RuntimeError(f"nenhum token tem permissao do YouTube: refaca o login do YouTube do canal "
                               f"{CANAL} e salve o token em {ref}")

    def escrever_celulas(self, aba, linha, valores):
        """Grava so as colunas indicadas ({numero_coluna: valor}), sem mexer nas outras."""
        dados = [{"range": f"{aba}!{letra(col)}{linha}", "values": [[v]]} for col, v in valores.items()]
        pedir("POST", f"https://sheets.googleapis.com/v4/spreadsheets/{PLANILHA}/values:batchUpdate",
              headers=self.h, json={"valueInputOption": "RAW", "data": dados})

    def ler(self, aba):
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{PLANILHA}/values/{aba}"
        return pedir("GET", url, headers=self.h, params={"valueRenderOption": "UNFORMATTED_VALUE"}).json().get("values", [])

    def anexar(self, aba, valores):
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{PLANILHA}/values/{aba}!A1:append"
        pedir("POST", url, headers=self.h, params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
              json={"values": [valores]})

    def enviar_youtube(self, arquivo, titulo, descricao, tags, traducoes=None):
        meta = {
            "snippet": {"title": titulo[:100], "description": descricao[:4900], "tags": tags[:30],
                        "categoryId": "27", "defaultLanguage": CFG["lingua"], "defaultAudioLanguage": CFG["lingua"]},
            "status": {"privacyStatus": PRIVACIDADE, "selfDeclaredMadeForKids": False},
        }
        partes = "snippet,status"
        if traducoes:  # titulo e descricao no idioma de quem assiste
            meta["localizations"] = traducoes
            partes += ",localizations"
        tamanho = arquivo.stat().st_size
        r = pedir("POST", "https://www.googleapis.com/upload/youtube/v3/videos",
                  params={"uploadType": "resumable", "part": partes},
                  headers={**self.h_yt, "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(tamanho)},
                  json=meta)
        with open(arquivo, "rb") as f:
            r = pedir("PUT", r.headers["Location"], headers={**self.h_yt, "Content-Type": "video/mp4"},
                      data=f, timeout=900, tentativas=1)
        return r.json()["id"]

    def anexar_varias(self, aba, linhas):
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{PLANILHA}/values/{aba}!A1:append"
        pedir("POST", url, headers=self.h, params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
              json={"values": linhas})


# ---------------------------------------------------------------- Gemini
def achar_roteiro(v, prof=0):
    if prof > 8 or v is None:
        return None
    if isinstance(v, str):
        s = re.sub(r"^`{3}(?:json)?\s*|`{3}\s*$", "", v.strip(), flags=re.I)
        if s.startswith("{"):
            try:
                return achar_roteiro(json.loads(s), prof + 1)
            except ValueError:
                return None
        return None
    if isinstance(v, list):
        for x in v:
            r = achar_roteiro(x, prof + 1)
            if r:
                return r
        return None
    if isinstance(v, dict):
        if "roteiro" in v and "gancho" in v:
            return v
        for x in v.values():
            r = achar_roteiro(x, prof + 1)
            if r:
                return r
    return None


def gerar_conteudo(linha):
    chave = env("GEMINI_API_KEY")
    pedido = "Escreva o roteiro para esta curiosidade:\n" + json.dumps({
        "categoria": linha.get("categoria", ""),
        "texto_curiosidade": linha["texto_curiosidade"],
        "estilo_gancho": linha.get("estilo_gancho") or "pergunta intrigante",
    }, ensure_ascii=False, indent=2)
    corpo = {
        "systemInstruction": {"parts": [{"text": PROMPT_SISTEMA.format(idioma=CFG["idioma"])}]},
        "contents": [{"role": "user", "parts": [{"text": pedido}]}],
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 16384},
    }
    ultimo = None
    for modelo in MODELOS_TEXTO:
        try:
            r = pedir("POST", f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
                      headers={"x-goog-api-key": chave}, json=corpo, tentativas=5, espera=5)
            dados = r.json()
            fim = (dados.get("candidates") or [{}])[0].get("finishReason")
            if fim in ("SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "MAX_TOKENS"):
                raise RuntimeError(f"Gemini parou a resposta: {fim}")
            c = achar_roteiro(dados)
            if not c:
                raise RuntimeError("Gemini nao devolveu o roteiro em JSON")
            log(f"roteiro gerado com {modelo}")
            break
        except RuntimeError as e:
            ultimo = e
            log(f"{modelo} falhou: {str(e)[:200]}")
    else:
        raise ultimo

    for k in ("titulo", "gancho", "roteiro", "final"):
        if not str(c.get(k, "")).strip():
            raise RuntimeError("campo vazio no roteiro: " + k)
    lista = lambda x: [str(s).strip() for s in (x if isinstance(x, list) else str(x or "").split(",")) if str(s).strip()]
    termos = lista(c.get("termos"))
    if not termos:
        raise RuntimeError("Gemini nao devolveu termos de busca")
    return {
        "titulo": str(c["titulo"])[:95],
        "gancho": c["gancho"], "roteiro": c["roteiro"], "final": c["final"],
        "assunto": str(c.get("assunto", "")).strip().lower(),
        "termos": termos[:6],
        "descricao": c.get("descricao", ""),
        "tags": lista(c.get("tags")),
    }


def traduzir(titulo, descricao):
    """Titulo e descricao em outros idiomas (o YouTube mostra conforme o idioma de quem assiste)."""
    idiomas = [x for x in (["pt-BR"] if CANAL != "pt" else []) + IDIOMAS if x != CFG["lingua"]]
    pedido = ("Traduza o titulo e a descricao deste YouTube Short de curiosidades para cada idioma da lista, "
              "de forma natural e chamativa para um nativo (nao literal). Mantenha hashtags como #shorts. "
              f"Titulo com no maximo 90 caracteres.\nIdiomas: {', '.join(idiomas)}\n"
              f"Titulo: {titulo}\nDescricao: {descricao}\n"
              'Responda apenas com JSON no formato {"en": {"titulo": "...", "descricao": "..."}, ...}')
    corpo = {"contents": [{"role": "user", "parts": [{"text": pedido}]}],
             "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 8192}}
    for modelo in reversed(MODELOS_TEXTO):  # o modelo leve basta para traduzir
        try:
            r = pedir("POST", f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
                      headers={"x-goog-api-key": env("GEMINI_API_KEY")}, json=corpo, tentativas=3, espera=5)
            partes = (r.json().get("candidates") or [{}])[0].get("content", {}).get("parts", [])
            texto = "".join(p.get("text", "") for p in partes if not p.get("thought"))
            dados = json.loads(re.sub(r"^`{3}(?:json)?\s*|`{3}\s*$", "", texto.strip(), flags=re.I))
            saida = {}
            for lang in idiomas:
                d = dados.get(lang) if isinstance(dados, dict) else None
                if isinstance(d, dict) and str(d.get("titulo", "")).strip():
                    saida[lang] = {"title": str(d["titulo"]).strip()[:100],
                                   "description": str(d.get("descricao", "")).strip()[:4900]}
            if saida:
                log(f"titulo traduzido para {len(saida)} idiomas ({modelo})")
                return saida
        except (RuntimeError, ValueError, AttributeError) as e:
            log(f"{modelo} falhou ao traduzir: {str(e)[:200]}")
    return {}


def gerar_narracao(texto):
    """Voz do Gemini TTS; se ele falhar (cota, erro, audio vazio), usa o Edge-TTS (gratis) para nao perder o video."""
    try:
        return narracao_gemini(texto)
    except Exception as e:  # noqa: BLE001
        log(f"aviso: Gemini TTS falhou ({str(e)[:200]}): usando a voz de reserva (Edge-TTS)")
        return narracao_edge(texto)


def narracao_edge(texto):
    import asyncio
    import subprocess

    import edge_tts

    voz = CFG["voz_reserva"]
    mp3, arq = work / "narracao_edge.mp3", work / "narracao.wav"

    async def sintetizar():
        await edge_tts.Communicate(texto, voz, rate="+5%").save(str(mp3))

    asyncio.run(sintetizar())
    r = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp3),
                        "-ac", "1", "-ar", "48000", str(arq)], capture_output=True, text=True)
    if r.returncode != 0 or not arq.exists():
        raise RuntimeError("Edge-TTS: nao consegui converter o audio: " + r.stderr[-300:])
    with open(arq, "rb") as f:
        cab = f.read(44)
    taxa = struct.unpack("<I", cab[28:32])[0] or 96000
    duracao = round((arq.stat().st_size - 44) / taxa, 2)
    if duracao < 3:
        raise RuntimeError(f"narracao de reserva muito curta ({duracao} s)")
    log(f"narracao (reserva Edge-TTS, voz {voz}): {duracao} s")
    return arq, duracao


def narracao_gemini(texto):
    corpo = {
        "model": MODELO_VOZ,
        "input": [{"type": "user_input", "content": [{"type": "text", "text": texto,
                   "annotations": [{"type": "speech_metadata", "style": CFG["estilo"]}]}]}],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": VOZ}]},
    }
    r = pedir("POST", "https://generativelanguage.googleapis.com/v1beta/interactions",
              headers={"x-goog-api-key": env("GEMINI_API_KEY"), "Api-Revision": "2026-05-20"},
              json=corpo, tentativas=5, espera=5)
    res = r.json()
    audios = [c for s in res.get("steps", []) for c in (s.get("content") or [])
              if isinstance(c, dict) and c.get("type") == "audio" and c.get("data")]
    if not audios:
        raise RuntimeError("Gemini TTS nao devolveu audio: " + json.dumps(res)[:300])
    buf = base64.b64decode(audios[-1]["data"])
    if buf[:4] != b"RIFF":  # PCM puro: 24 kHz, mono, 16 bits
        buf = (b"RIFF" + struct.pack("<I", 36 + len(buf)) + b"WAVEfmt "
               + struct.pack("<IHHIIHH", 16, 1, 1, 24000, 48000, 2, 16)
               + b"data" + struct.pack("<I", len(buf)) + buf)
    taxa = struct.unpack("<I", buf[28:32])[0] or 48000
    duracao = round((len(buf) - 44) / taxa, 2)
    if duracao < 3:
        raise RuntimeError(f"narracao muito curta ({duracao} s)")
    arq = work / "narracao.wav"
    arq.write_bytes(buf)
    log(f"narracao: {duracao} s")
    return arq, duracao


# ---------------------------------------------------------------- Pixabay
def escolher_clipes(termos, assunto, duracao):
    chave = env("PIXABAY_KEY")
    termos = [t.lower() for t in termos]
    if not assunto:
        cont = collections.Counter(w for t in termos for w in {w for w in t.split() if len(w) > 2 and w not in GENERICAS})
        assunto = cont.most_common(1)[0][0] if cont else ""
    # "the sun" -> ["sun"]: palavras genericas ("the", "and"...) nao aparecem nas tags e derrubavam o filtro
    palavras_assunto = [w for w in assunto.split() if len(w) > 2 and w not in GENERICAS] \
        or [w for w in assunto.split() if len(w) > 2]

    def contem(texto, w):
        """Palavra inteira, com plural: "sun" casa com "sun", mas nao com "sunlight" nem "sunset"."""
        return re.search(rf"\b{re.escape(w)}(?:s|es)?\b", texto) is not None

    def tem_assunto(texto):
        return bool(palavras_assunto) and all(contem(texto, w) for w in palavras_assunto)

    def nota(tags, palavras_termo):
        """Quanto o clipe mostra o que a cena pede: assunto entre as 3 primeiras tags vale mais,
        depois assunto em qualquer tag, depois cada palavra do termo de busca encontrada nas tags."""
        todas = " ".join(tags)
        return (3 * tem_assunto(" ".join(tags[:3])) + 2 * tem_assunto(todas)
                + sum(1 for w in palavras_termo if contem(todas, w)))

    def melhor_arquivo(h):
        vs = [v for v in (h.get("videos") or {}).values() if v and v.get("url") and v.get("width") and v.get("height")]
        vert = sorted([v for v in vs if v["height"] > v["width"] and v["height"] >= 1280], key=lambda v: abs(v["height"] - 1920))
        hor = sorted([v for v in vs if 1080 <= v["height"] <= 2160], key=lambda v: -v["height"])
        v = (vert or hor or [None])[0]
        return (v["url"], 1 if vert else 0) if v else None

    principais, reserva, vistos = [], [], set()
    for idx, termo in enumerate(termos):
        r = pedir("GET", "https://pixabay.com/api/videos/", tentativas=3, espera=3,
                  params={"key": chave, "q": termo, "min_height": 1080, "safesearch": "true", "per_page": 20})
        palavras = [w for w in termo.split() if len(w) > 2 and w not in GENERICAS] or [w for w in termo.split() if len(w) > 2]
        for pos, h in enumerate(r.json().get("hits", [])):
            if h["id"] in vistos:
                continue
            tags = [s.strip() for s in str(h.get("tags", "")).lower().split(",") if s.strip()]
            if BLOQUEADAS & set(tags):
                continue
            arq = melhor_arquivo(h)
            if not arq:
                continue
            vistos.add(h["id"])
            c = {"url": arq[0], "vertical": arq[1], "termo": idx, "pos": pos, "nota": nota(tags, palavras)}
            if tem_assunto(" ".join(tags)):
                principais.append(c)
            elif any(contem(" ".join(tags), w) for w in palavras):
                reserva.append(c)

    def ordenar(lista):
        por_termo = collections.OrderedDict()
        # o mais fiel primeiro; entre notas iguais, vertical e depois a ordem do Pixabay
        for c in sorted(lista, key=lambda c: (-c["nota"], -c["vertical"], c["pos"])):
            por_termo.setdefault(c["termo"], []).append(c)
        filas, saida = list(por_termo.values()), []
        while any(filas):
            for f in filas:
                if f:
                    saida.append(f.pop(0))
        return saida

    alvo = max(4, round(duracao / 5))
    escolhidos = ordenar(principais)[:alvo]
    if len(escolhidos) < 3:
        escolhidos = (escolhidos + ordenar(reserva))[:max(3, min(alvo, len(escolhidos) + len(reserva)))]
    if len(escolhidos) < 2:
        raise RuntimeError(f'Pixabay devolveu poucos videos de "{assunto}" ({len(escolhidos)}) para: {", ".join(termos)}')
    log(f'assunto "{assunto}" ({" ".join(palavras_assunto)}): {len(principais)} clipes principais, '
        f'{len(reserva)} de reserva, usando {len(escolhidos)} (notas: {[c["nota"] for c in escolhidos]})')
    return [c["url"] for c in escolhidos]


# ---------------------------------------------------------------- fila
PROMPT_NOVAS = """Voce cria curiosidades VERDADEIRAS para videos do YouTube Shorts em portugues do Brasil.
Cada curiosidade tem de 3 a 4 frases curtas, entre 30 e 60 palavras no total:
- 1a frase: o fato principal, surpreendente e facil de entender.
- demais frases: detalhes de apoio concretos e verificaveis, que expliquem o fato ou tragam uma segunda surpresa.
Regras:
- So fatos bem estabelecidos e verificaveis (nada de lendas, boatos ou temas polemicos). Evite estatisticas que mudam conforme a fonte; prefira numeros consagrados.
- Assuntos que rendam boas imagens de video (animais, lugares, natureza, espaco, objetos), de preferencia com um lado intrigante ou misterioso, sem violencia grafica.
- Nao repita nem reformule nenhuma curiosidade da lista de existentes.
- Use somente estas categorias: {categorias}. Distribua entre elas.
Responda apenas com JSON: {{"curiosidades": [{{"categoria": "...", "texto_curiosidade": "..."}}]}}"""


def normalizar(t):
    t = str(t).lower()
    for a, b in zip("áàâãéêíóôõúüç", "aaaaeeiooouuc"):
        t = t.replace(a, b)
    return re.sub(r"[^a-z0-9 ]", "", re.sub(r"\s+", " ", t)).strip()


def pendentes(tabela, cab):
    n = 0
    for valores in tabela[1:]:
        d = {c: (valores[j] if j < len(valores) else "") for j, c in enumerate(cab)}
        try:
            tent = int(float(d.get("tentativas") or 0))
        except ValueError:
            tent = 0
        if str(d.get("status", "")).strip().lower() == "pendente" and tent < MAX_TENTATIVAS \
                and str(d.get("texto_curiosidade", "")).strip():
            n += 1
    return n


def reabastecer(g, tabela, cab):
    fila = pendentes(tabela, cab)
    if fila >= FILA_MINIMA:
        log(f"fila: {fila} curiosidades pendentes")
        return
    i_txt, i_cat, i_id = cab.index("texto_curiosidade"), cab.index("categoria"), cab.index("id")
    existentes = [str(v[i_txt]) for v in tabela[1:] if len(v) > i_txt and str(v[i_txt]).strip()]
    vistos = {normalizar(t) for t in existentes}
    cats = collections.Counter(str(v[i_cat]).strip() for v in tabela[1:] if len(v) > i_cat and str(v[i_cat]).strip())
    categorias = [c for c, _ in cats.most_common() if c != "Curiosidades"][:12] or ["Animais", "Espaço", "Ciência"]
    ids = [int(float(v[i_id])) for v in tabela[1:] if len(v) > i_id and re.fullmatch(r"\d+(\.0)?", str(v[i_id]))]
    prox = max(ids, default=0) + 1
    log(f"fila baixa ({fila} pendentes): pedindo {NOVAS_POR_VEZ} curiosidades novas ao Gemini")

    pedido = (f"Crie {NOVAS_POR_VEZ} curiosidades novas.\nCuriosidades que ja existem (nao repetir):\n"
              + "\n".join("- " + t.split(". ")[0][:120] for t in existentes))
    corpo = {
        "systemInstruction": {"parts": [{"text": PROMPT_NOVAS.format(categorias=", ".join(categorias))}]},
        "contents": [{"role": "user", "parts": [{"text": pedido}]}],
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 16384, "temperature": 1.0},
    }
    ultimo = None
    for modelo in MODELOS_TEXTO:
        try:
            r = pedir("POST", f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
                      headers={"x-goog-api-key": env("GEMINI_API_KEY")}, json=corpo, tentativas=5, espera=5)
            partes = (r.json().get("candidates") or [{}])[0].get("content", {}).get("parts", [])
            texto = "".join(p.get("text", "") for p in partes if not p.get("thought"))
            texto = re.sub(r"^`{3}(?:json)?\s*|`{3}\s*$", "", texto.strip(), flags=re.I)
            dados = json.loads(texto)
            lista = dados.get("curiosidades", []) if isinstance(dados, dict) else dados
            break
        except (RuntimeError, ValueError, AttributeError) as e:
            ultimo = e
            log(f"{modelo} falhou ao criar curiosidades: {str(e)[:200]}")
    else:
        raise ultimo

    novas = []
    for item in lista if isinstance(lista, list) else []:
        if not isinstance(item, dict):
            continue
        txt = " ".join(str(item.get("texto_curiosidade", "")).split())
        cat = str(item.get("categoria", "")).strip()
        n = normalizar(txt)
        if not (20 <= len(txt.split()) <= 90) or n in vistos:
            continue
        vistos.add(n)
        d = {"id": prox + len(novas), "categoria": cat if cat in categorias else categorias[0],
             "texto_curiosidade": txt, "status": "pendente", "tentativas": 0, "atualizado_em": agora()}
        novas.append([d.get(c, "") for c in cab])
    if not novas:
        raise RuntimeError("o Gemini nao devolveu curiosidades novas validas")
    g.anexar_varias(ABA_BASE, novas)
    tabela.extend(novas)
    log(f"{len(novas)} curiosidades novas adicionadas na planilha (ids {prox} a {prox + len(novas) - 1})")


# ---------------------------------------------------------------- planilha
def agora():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


BLOCO_CATEGORIA = int(os.environ.get("BLOCO_CATEGORIA", "15") or 15)


def ler_data(v):
    """Data da publicacao (texto ISO ou numero de serie da planilha) -> datetime, ou None."""
    if v in (None, ""):
        return None
    try:
        return dt.datetime(1899, 12, 30) + dt.timedelta(days=float(v))
    except (TypeError, ValueError):
        pass
    try:
        return dt.datetime.fromisoformat(str(v).strip().replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def escolher_em_bloco(livres, publicadas, bloco=None):
    """Publica em BLOCOS da mesma categoria (ex.: 15 de Animais seguidas, depois 15 de Espaco...),
    para o YouTube entender o assunto do canal. Continua a categoria das ultimas publicacoes ate
    completar o bloco; depois passa para a categoria com mais curiosidades esperando na fila."""
    bloco = bloco or BLOCO_CATEGORIA
    if not livres:
        return None, None
    atual, seguidas = "", 0
    for _, cat in sorted((p for p in publicadas if p[0]), key=lambda p: p[0], reverse=True):
        if not atual:
            atual = cat
        if cat != atual:
            break
        seguidas += 1
    na_fila = collections.Counter(cat for _, _, cat in livres)
    if atual and seguidas < bloco and na_fila.get(atual):
        alvo, posicao = atual, seguidas + 1
    else:
        outras = [c for c in na_fila if c != atual] or list(na_fila)
        alvo, posicao = max(outras, key=lambda c: na_fila[c]), 1
    for numero, d, cat in livres:
        if cat == alvo:
            log(f'bloco: categoria "{alvo or "(sem categoria)"}", video {posicao} de {bloco} '
                f'({na_fila[alvo]} na fila dessa categoria)')
            return d, numero
    return None, None


def configurado():
    cid, sec, ref = CFG["youtube"]
    faltando = [n for n in (cid, sec, ref) if not os.environ.get(n, "").strip()]
    if faltando:
        log(f"canal {CANAL} ainda nao configurado (faltam os segredos {', '.join(faltando)}): nada a fazer")
        return False
    return True


def main():
    so = os.environ.get("SO_CANAL", "").strip()
    if so and so not in ("todos", CANAL):
        log(f"rodando so o canal {so}: canal {CANAL} pulado")
        return 0
    if not configurado():
        return 0
    col = CFG["colunas"]
    render.IDIOMA = CFG["whisper"]
    g = Google()
    tabela = g.ler(ABA_BASE)
    if not tabela:
        raise RuntimeError("planilha vazia")
    cab = [str(c).strip() for c in tabela[0]]
    faltam = [c for c in col.values() if c not in cab]
    if faltam:  # canal novo: cria as colunas dele no cabecalho
        cab += faltam
        g.escrever_celulas(ABA_BASE, 1, {cab.index(c): c for c in faltam})
        log(f"colunas criadas na planilha: {', '.join(faltam)}")
    if CANAL == "pt":
        try:
            reabastecer(g, tabela, cab)
        except Exception as e:  # noqa: BLE001 - nao impede a publicacao
            log(f"aviso: nao consegui criar novas curiosidades: {str(e)[:300]}")

    livres, publicadas = [], []
    for i, valores in enumerate(tabela[1:], start=2):
        d = {c: (valores[j] if j < len(valores) else "") for j, c in enumerate(cab)}
        if not str(d.get("texto_curiosidade", "")).strip():
            continue
        status = str(d.get(col["status"], "")).strip().lower()
        categoria = str(d.get("categoria", "")).strip()
        try:
            tent = int(float(d.get(col["tentativas"]) or 0))
        except ValueError:
            tent = 0
        if status == "publicado":
            publicadas.append((ler_data(d.get(col["data"])), categoria))
        # no canal pt a fila e quem tem status "pendente"; nos outros, quem ainda nao tem status
        livre = status == "pendente" or (CANAL != "pt" and status == "")
        if livre and tent < MAX_TENTATIVAS:
            d["_tent"] = tent
            livres.append((i, d, categoria))
    linha, numero = escolher_em_bloco(livres, publicadas)
    if not linha:
        log(f"nenhuma linha pendente na planilha para o canal {CANAL}")
        return 0

    log(f"canal {CANAL} | linha {numero} (id {linha.get('id')}): {str(linha.get('texto_curiosidade'))[:80]}")
    novo = {}
    url, erro = "", ""
    try:
        c = gerar_conteudo(linha)
        novo[col["titulo"]] = c["titulo"]
        if CANAL == "pt":
            novo.update(gancho=c["gancho"], roteiro=c["roteiro"], final=c["final"], termos=", ".join(c["termos"]))
        texto = " ".join(x for x in (c["gancho"], c["roteiro"], c["final"]) if x).strip()
        audio, dur_audio = gerar_narracao(texto)
        duracao = round(dur_audio + 0.8, 2)
        clipes = escolher_clipes(c["termos"], c["assunto"], duracao)
        video = render.montar(audio, clipes, duracao, texto)

        descricao = (c["descricao"] or linha.get("texto_curiosidade") or "") + "\n\n#shorts"
        try:
            traducoes = traduzir(c["titulo"], descricao)
        except Exception as e:  # noqa: BLE001 - sem traducao o video sai so no idioma do canal
            log(f"aviso: traducao falhou: {str(e)[:200]}")
            traducoes = {}
        vid = g.enviar_youtube(video, c["titulo"], descricao, c["tags"], traducoes)
        url = "https://youtube.com/shorts/" + vid
        log(f"publicado: {url}")
    except Exception as e:  # noqa: BLE001
        erro = f"{type(e).__name__}: {e}"[:500]
        log("ERRO: " + erro)

    momento = agora()
    # limite diario do YouTube/Gemini nao e culpa da curiosidade: nao conta tentativa, tenta no proximo horario
    limite = any(x in erro for x in ("uploadLimitExceeded", "quotaExceeded", "dailyLimitExceeded", COTA_DIARIA))
    if limite:
        log("limite diario atingido: a linha continua na fila sem contar tentativa")
    tentativas = linha["_tent"] + (0 if limite else 1)
    publicado = bool(url)
    status = "publicado" if publicado else ("pendente" if tentativas < MAX_TENTATIVAS else "erro")
    novo.update({
        col["status"]: status, col["url"]: url,
        col["data"]: momento if publicado else linha.get(col["data"], ""),
        col["erro"]: "" if publicado else erro, col["tentativas"]: tentativas,
    })
    if CANAL == "pt":
        novo["atualizado_em"] = momento
    # grava so as colunas deste canal: os jobs dos outros canais rodam ao mesmo tempo na mesma linha
    g.escrever_celulas(ABA_BASE, numero, {cab.index(k): v for k, v in novo.items() if k in cab})

    logs = g.ler(ABA_LOGS)
    cab_log = [str(c).strip() for c in (logs[0] if logs else [])] or \
        ["atualizado_em", "id", "status", "url_publicada", "data_publicacao", "erro", "tentativas", "row_number"]
    reg = {"atualizado_em": momento, "id": linha.get("id"), "status": status, "url_publicada": url,
           "data_publicacao": momento if publicado else "", "erro": "" if publicado else erro,
           "tentativas": tentativas, "row_number": numero, "canal": CANAL}
    g.anexar(ABA_LOGS, [reg.get(c, "") for c in cab_log])
    log(f"planilha atualizada: canal {CANAL}, status {status}, tentativas {tentativas}")
    return 0 if publicado else 1


if __name__ == "__main__":
    sys.exit(main())
