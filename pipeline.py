"""Automacao completa dos Shorts de curiosidades, rodando no GitHub Actions.

Faz o mesmo que os workflows do n8n (Principal + Content + Media + Publish):
  1. le a planilha curiosidades_base e pega a primeira linha pendente
  2. gera titulo, roteiro e termos de busca com o Gemini
  3. gera a narracao com o Gemini TTS
  4. escolhe clipes no Pixabay que mostrem o assunto
  5. monta o video (render.py: FFmpeg + legendas com Whisper)
  6. envia ao YouTube (privado) e salva uma copia no Google Drive
  7. atualiza a linha da planilha e grava uma linha na aba logs

Segredos (Settings > Secrets and variables > Actions):
  GEMINI_API_KEY, PIXABAY_KEY, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET,
  GOOGLE_REFRESH_TOKEN (planilha + Drive) e GOOGLE_REFRESH_TOKEN_YOUTUBE (envio ao YouTube)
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
PRIVACIDADE = os.environ.get("PRIVACY_STATUS", "private")

MODELOS_TEXTO = ["gemini-4-hydrogen", "gemini-3.5-flash-lite"]
MODELO_VOZ = "gemini-3.8-flash-tts"
VOZ = "Puck"
ESTILO_VOZ = ("Narrador brasileiro falando portugues do Brasil, tom animado e curioso, "
              "ritmo dinamico de video curto para redes sociais.")

PROMPT_SISTEMA = """Voce escreve roteiros de videos curtos (YouTube Shorts) de curiosidades, em portugues do Brasil.
O video e narrado por voz sintetica sobre imagens de banco de videos, sem apresentador. Tudo o que voce escrever em gancho, roteiro e final sera lido em voz alta.

Regras:
1. Use apenas os fatos que estao na curiosidade recebida. Nao invente numeros, datas, nomes ou fontes.
2. Linguagem falada e natural, frases curtas. Sem emojis, hashtags, listas, parenteses ou abreviacoes.
3. gancho: uma frase de ate 15 palavras, no estilo pedido em estilo_gancho, que faca a pessoa querer ver o resto.
4. roteiro: de 90 a 130 palavras, explicando a curiosidade e trazendo um detalhe surpreendente. Nao repita o gancho.
5. final: uma frase curta de fechamento que convide a seguir o canal para mais curiosidades.
6. titulo: ate 80 caracteres, chamativo mas fiel ao conteudo.
7. assunto: o animal, objeto ou lugar principal da curiosidade, em ingles, com 1 ou 2 palavras (ex.: "octopus", "pyramid", "honey bee").
8. termos: de 4 a 6 buscas curtas em ingles para achar videos de fundo no Pixabay. TODAS devem conter o assunto e mostrar ele de formas diferentes (ex.: "octopus underwater", "octopus tentacles", "octopus swimming", "octopus camouflage"). Nunca use buscas genericas sem o assunto (ex.: "ocean coral reef", "sea creature"), nem abstratas (ex.: "curiosity", "fact").
9. descricao: 2 frases para a descricao do YouTube.
10. tags: de 5 a 10 palavras-chave em portugues.

Responda somente com um objeto JSON, sem nenhum texto antes ou depois, com exatamente estas chaves:
{"titulo": "texto", "assunto": "texto", "gancho": "texto", "roteiro": "texto", "final": "texto", "termos": ["texto"], "descricao": "texto", "tags": ["texto"]}"""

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
        if r.status_code in (429, 500, 502, 503, 504) and n < tentativas:
            log(f"{url.split('?')[0]} respondeu {r.status_code}, tentando de novo ({n}/{tentativas})")
            time.sleep(espera * n)
            continue
        # numa linha so: o log do GitHub corta mensagens com varias linhas
        raise RuntimeError(f"{url.split('?')[0]} respondeu {r.status_code}: {' '.join(r.text.split())[:500]}")


# ---------------------------------------------------------------- Google
def token_google(refresh_token, nome):
    cid, sec = env("GOOGLE_CLIENT_ID"), env("GOOGLE_CLIENT_SECRET")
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
        f"termina em {cid[-12:]!r}; CLIENT_SECRET comeca com GOCSPX={sec.startswith('GOCSPX-')} tamanho={len(sec)}; "
        f"refresh token comeca com 1//={refresh_token.startswith('1//')} tamanho={len(refresh_token)}")


class Google:
    # O Google nao deixa Drive e YouTube no mesmo login: um token para planilha+Drive, outro para o YouTube.
    # Se os dois segredos estiverem trocados, cada token e usado onde tem permissao.
    def __init__(self):
        tokens = [token_google(env("GOOGLE_REFRESH_TOKEN"), "GOOGLE_REFRESH_TOKEN")]
        yt = os.environ.get("GOOGLE_REFRESH_TOKEN_YOUTUBE", "").strip()
        if yt:
            tokens.append(token_google(yt, "GOOGLE_REFRESH_TOKEN_YOUTUBE"))
        achar = lambda escopo: next((h for h, esc in tokens if escopo in esc), None)
        self.h, self.h_yt = achar("auth/spreadsheets"), achar("auth/youtube")
        if not self.h:
            raise RuntimeError("nenhum token tem permissao de planilha: refaca o Login 1 (Planilha + Drive) "
                               "e salve o token em GOOGLE_REFRESH_TOKEN")
        if not self.h_yt:
            raise RuntimeError("nenhum token tem permissao do YouTube: refaca o Login 2 (YouTube) "
                               "e salve o token em GOOGLE_REFRESH_TOKEN_YOUTUBE")

    def ler(self, aba):
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{PLANILHA}/values/{aba}"
        return pedir("GET", url, headers=self.h, params={"valueRenderOption": "UNFORMATTED_VALUE"}).json().get("values", [])

    def escrever_linha(self, aba, linha, valores):
        rng = f"{aba}!A{linha}"
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{PLANILHA}/values/{rng}"
        pedir("PUT", url, headers=self.h, params={"valueInputOption": "RAW"},
              json={"range": rng, "majorDimension": "ROWS", "values": [valores]})

    def anexar(self, aba, valores):
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{PLANILHA}/values/{aba}!A1:append"
        pedir("POST", url, headers=self.h, params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
              json={"values": [valores]})

    def enviar_youtube(self, arquivo, titulo, descricao, tags):
        meta = {
            "snippet": {"title": titulo[:100], "description": descricao[:4900], "tags": tags[:30],
                        "categoryId": "27", "defaultLanguage": "pt-BR", "defaultAudioLanguage": "pt-BR"},
            "status": {"privacyStatus": PRIVACIDADE, "selfDeclaredMadeForKids": False},
        }
        tamanho = arquivo.stat().st_size
        r = pedir("POST", "https://www.googleapis.com/upload/youtube/v3/videos",
                  params={"uploadType": "resumable", "part": "snippet,status"},
                  headers={**self.h_yt, "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(tamanho)},
                  json=meta)
        with open(arquivo, "rb") as f:
            r = pedir("PUT", r.headers["Location"], headers={**self.h_yt, "Content-Type": "video/mp4"},
                      data=f, timeout=900, tentativas=1)
        return r.json()["id"]

    def salvar_drive(self, arquivo, nome):
        meta = {"name": nome, "mimeType": "video/mp4"}
        r = pedir("POST", "https://www.googleapis.com/upload/drive/v3/files",
                  params={"uploadType": "resumable"},
                  headers={**self.h, "X-Upload-Content-Type": "video/mp4"}, json=meta)
        with open(arquivo, "rb") as f:
            pedir("PUT", r.headers["Location"], headers={"Content-Type": "video/mp4"}, data=f,
                  timeout=900, tentativas=1)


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
        "systemInstruction": {"parts": [{"text": PROMPT_SISTEMA}]},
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


def gerar_narracao(texto):
    corpo = {
        "model": MODELO_VOZ,
        "input": [{"type": "user_input", "content": [{"type": "text", "text": texto,
                   "annotations": [{"type": "speech_metadata", "style": ESTILO_VOZ}]}]}],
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
    palavras_assunto = [w for w in assunto.split() if len(w) > 2]

    def tem_assunto(texto):
        return bool(palavras_assunto) and all(w in texto for w in palavras_assunto)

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
            c = {"url": arq[0], "vertical": arq[1], "termo": idx, "pos": pos}
            if tem_assunto(" ".join(tags[:3])):
                principais.append(c)
            elif any(w in " ".join(tags) for w in palavras):
                reserva.append(c)

    def ordenar(lista):
        por_termo = collections.OrderedDict()
        for c in sorted(lista, key=lambda c: (-c["vertical"], c["pos"])):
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
    log(f'assunto "{assunto}": {len(principais)} clipes principais, usando {len(escolhidos)}')
    return [c["url"] for c in escolhidos]


# ---------------------------------------------------------------- planilha
def agora():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def main():
    g = Google()
    tabela = g.ler(ABA_BASE)
    if not tabela:
        raise RuntimeError("planilha vazia")
    cab = [str(c).strip() for c in tabela[0]]
    linha, numero = None, None
    for i, valores in enumerate(tabela[1:], start=2):
        d = {c: (valores[j] if j < len(valores) else "") for j, c in enumerate(cab)}
        if not (d.get("id") or d.get("texto_curiosidade") or d.get("titulo")):
            continue
        status = str(d.get("status", "")).strip().lower()
        try:
            tent = int(float(d.get("tentativas") or 0))
        except ValueError:
            tent = 0
        if status == "pendente" and tent < MAX_TENTATIVAS:
            linha, numero = d, i
            linha["tentativas"] = tent
            break
    if not linha:
        log("nenhuma linha pendente na planilha")
        return 0

    log(f"linha {numero} (id {linha.get('id')}): {str(linha.get('texto_curiosidade'))[:80]}")
    novo = dict(linha)
    url, erro = "", ""
    try:
        if not str(linha.get("texto_curiosidade", "")).strip():
            raise RuntimeError("linha sem texto_curiosidade")
        c = gerar_conteudo(linha)
        novo.update(titulo=c["titulo"], gancho=c["gancho"], roteiro=c["roteiro"], final=c["final"],
                    termos=", ".join(c["termos"]))
        texto = " ".join(x for x in (c["gancho"], c["roteiro"], c["final"]) if x).strip()
        audio, dur_audio = gerar_narracao(texto)
        duracao = round(dur_audio + 0.8, 2)
        clipes = escolher_clipes(c["termos"], c["assunto"], duracao)
        video = render.montar(audio, clipes, duracao, texto)

        descricao = (c["descricao"] or linha.get("texto_curiosidade") or "") + "\n\n#shorts"
        vid = g.enviar_youtube(video, c["titulo"], descricao, c["tags"])
        url = "https://youtube.com/shorts/" + vid
        log(f"publicado: {url}")
        try:
            nome = re.sub(r'[\\/:*?"<>|]', "", c["titulo"])[:80]
            g.salvar_drive(video, f"Short {linha.get('id')} - {nome}.mp4")
            log("copia salva no Drive")
        except Exception as e:  # noqa: BLE001 - a copia no Drive nao impede a publicacao
            log(f"aviso: nao consegui salvar a copia no Drive: {str(e)[:200]}")
    except Exception as e:  # noqa: BLE001
        erro = f"{type(e).__name__}: {e}"[:500]
        log("ERRO: " + erro)

    momento = agora()
    tentativas = linha["tentativas"] + 1
    publicado = bool(url)
    novo.update(
        status="publicado" if publicado else ("pendente" if tentativas < MAX_TENTATIVAS else "erro"),
        url_publicada=url,
        data_publicacao=momento if publicado else linha.get("data_publicacao", ""),
        erro="" if publicado else erro,
        tentativas=tentativas,
        atualizado_em=momento,
    )
    g.escrever_linha(ABA_BASE, numero, [novo.get(col, "") for col in cab])

    logs = g.ler(ABA_LOGS)
    cab_log = [str(c).strip() for c in (logs[0] if logs else [])] or \
        ["atualizado_em", "id", "status", "url_publicada", "data_publicacao", "erro", "tentativas", "row_number"]
    reg = {**novo, "row_number": numero}
    g.anexar(ABA_LOGS, [reg.get(col, "") for col in cab_log])
    log(f"planilha atualizada: status {novo['status']}, tentativas {tentativas}")
    return 0 if publicado else 1


if __name__ == "__main__":
    sys.exit(main())
