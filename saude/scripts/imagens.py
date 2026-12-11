# imagens.py — busca fotos VERTICAIS em 3 bancos grátis que trabalham juntos (Pexels, Pixabay e
# Openverse): exatamente UMA por cena, na mesma ordem das falas. A foto com a melhor nota vence.
#
# O Pixabay não entende frases: para "person with dry lips" ele devolve milhares de rostos
# quaisquer. Por isso cada foto recebe uma NOTA pelas palavras do termo que aparecem nas tags
# dela (Pixabay) ou na descrição (Pexels), e só entram fotos que mostram mesmo o assunto.
import os
import re
import shutil

import requests

from roteiro import ANIMAIS, IMAGEM_PROIBIDA

# Palavras que não dizem o que a foto mostra (não contam na nota nem vão para a busca)
VAZIAS = {
    "a", "an", "the", "of", "with", "on", "in", "at", "into", "for", "and", "or", "to", "from", "by",
    "person", "people", "man", "woman", "men", "women", "someone", "young", "adult", "holding",
    "looking", "showing", "having", "being", "his", "her", "their", "close", "up", "closeup", "photo",
}


def _chave(nome):
    return (os.getenv(nome) or "").strip()  # .strip() evita erro por espaço/quebra de linha no secret


def _palavras(texto):
    return [w for w in re.findall(r"[a-z]+", (texto or "").lower()) if w not in VAZIAS and len(w) > 2]


def _bate(palavra, texto_tags):
    """A palavra (ou sua raiz: 'drinking' → 'drink') aparece nas tags/descrição?"""
    raiz = palavra[:5] if len(palavra) > 5 else palavra
    return raiz in texto_tags


def _nota(palavras_termo, palavras_tema, texto_tags):
    texto_tags = (texto_tags or "").lower()
    termo = sum(1 for w in palavras_termo if _bate(w, texto_tags))
    tema = sum(1 for w in palavras_tema if _bate(w, texto_tags))
    return termo, tema


def _pexels(busca):
    chave = _chave("PEXELS_KEY")
    if not chave:
        return []
    try:
        r = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": chave},
            params={"query": busca, "per_page": 30, "orientation": "portrait"},
            timeout=30,
        )
    except requests.RequestException:
        return []
    if r.status_code != 200:
        print(f"   Pexels respondeu {r.status_code} para '{busca}'")
        return []
    return [(p["src"]["original"] + "?auto=compress&cs=tinysrgb&h=1920", p.get("alt") or "")
            for p in r.json().get("photos", [])]


def _pixabay(busca):
    chave = _chave("PIXABAY_KEY")
    if not chave:
        return []
    try:
        r = requests.get(
            "https://pixabay.com/api/",
            params={"key": chave, "q": busca[:100], "image_type": "photo", "orientation": "vertical",
                    "safesearch": "true", "per_page": 50, "order": "popular"},
            timeout=30,
        )
    except requests.RequestException:
        return []
    if r.status_code != 200:
        print(f"   Pixabay respondeu {r.status_code} para '{busca}': {r.text[:120]}")
        return []
    return [(h["largeImageURL"], h.get("tags") or "") for h in r.json().get("hits", [])]


def _openverse(busca):
    """Openverse (banco aberto, sem chave). Só domínio público (CC0/PDM): pode usar sem dar crédito."""
    try:
        r = requests.get(
            "https://api.openverse.org/v1/images/",
            params={"q": busca[:100], "license": "cc0,pdm", "aspect_ratio": "tall", "size": "large",
                    "extension": "jpg", "mature": "false", "page_size": 20},
            headers={"User-Agent": "saude-automatica/1.0"},
            timeout=30,
        )
    except requests.RequestException:
        return []
    if r.status_code != 200:
        print(f"   Openverse respondeu {r.status_code} para '{busca}'")
        return []
    saida = []
    for h in r.json().get("results", []):
        if h.get("source") == "wikimedia" or h.get("category") in ("illustration", "digitized_artwork"):
            continue  # obras de museu e desenhos: o canal usa só fotos
        tags =" ".join([h.get("title") or ""] + [t.get("name", "") for t in (h.get("tags") or [])])
        if h.get("url") and (h.get("width") or 0) <= 6000 and (h.get("height") or 0) <= 8000:
            saida.append((h["url"], tags))
    return saida


FONTES = [_pexels, _pixabay, _openverse]


def _baixar(url, caminho):
    try:
        r = requests.get(url, timeout=60)
    except requests.RequestException:
        return False
    if r.status_code == 200 and len(r.content) > 20_000:
        with open(caminho, "wb") as f:
            f.write(r.content)
        return True
    return False


def _escolher(termo, tema, usadas):
    """Lista de (url, descrição) que mostram o termo, da mais fiel para a menos fiel."""
    p_termo = _palavras(termo)
    p_tema = _palavras(tema)
    if not p_termo:
        return []
    # precisa bater com pelo menos metade das palavras do termo (mínimo 1)
    minimo = max(1, (len(p_termo) + 1) // 2)
    buscas = [termo, " ".join(p_termo)]
    if len(p_termo) > 2:
        buscas.append(" ".join(p_termo[-2:]))  # o núcleo do termo costuma estar no fim ("dry lips")
    candidatos, vistos = [], set()
    for busca in dict.fromkeys(buscas):
        resultados = [item for fonte in FONTES for item in fonte(busca)]  # todas as fontes concorrem juntas
        for url, tags in resultados:
            if url in usadas or url in vistos:
                continue
            vistos.add(url)
            if ANIMAIS.search(tags) or IMAGEM_PROIBIDA.search(tags):
                continue  # foto com animal ou conteúdo proibido: descartada
            n_termo, n_tema = _nota(p_termo, p_tema, tags)
            if n_termo >= minimo:
                candidatos.append((n_termo * 2 + n_tema, url, tags))
        if len(candidatos) >= 3:
            break
    candidatos.sort(key=lambda c: -c[0])
    return [(url, tags) for _, url, tags in candidatos]


def baixar_imagens(termos, pasta, tema=""):
    """Devolve uma lista com uma imagem por cena, na ordem (mesmo tamanho de `termos`)."""
    shutil.rmtree(pasta, ignore_errors=True)
    os.makedirs(pasta, exist_ok=True)
    tema = (tema or "").strip()
    usadas = set()
    por_cena = []

    for n, termo in enumerate(termos):
        caminho = os.path.join(pasta, f"cena_{n:02d}.jpg")
        achou = None
        tentativas = []
        if termo and not IMAGEM_PROIBIDA.search(termo) and not ANIMAIS.search(termo):  # termo proibido nunca é buscado
            tentativas.append(termo)
        if tema:
            tentativas.append(tema)  # plano B: o assunto central do vídeo
        for t in tentativas:
            for url, tags in _escolher(t, tema, usadas)[:4]:
                if IMAGEM_PROIBIDA.search(tags):
                    continue
                if _baixar(url, caminho):
                    usadas.add(url)
                    achou = (t, tags)
                    break
            if achou:
                break
        por_cena.append(caminho if achou else None)
        if achou:
            print(f"   🖼️ cena {n + 1}: '{achou[0]}' → tags: {achou[1][:70]}")
        else:
            print(f"   ⚠️ cena {n + 1}: nenhuma foto fiel para '{termo}'")

    # Cena sem foto repete a imagem vizinha, para a ordem das cenas não se perder
    if not any(por_cena):
        raise RuntimeError("Nenhuma imagem encontrada (confira PEXELS_KEY / PIXABAY_KEY)")
    for i in range(len(por_cena)):
        if por_cena[i] is None:
            anterior = next((por_cena[j] for j in range(i - 1, -1, -1) if por_cena[j]), None)
            seguinte = next((por_cena[j] for j in range(i + 1, len(por_cena)) if por_cena[j]), None)
            por_cena[i] = anterior or seguinte
    print(f"✅ {len(por_cena)} cenas com imagem")
    return por_cena
