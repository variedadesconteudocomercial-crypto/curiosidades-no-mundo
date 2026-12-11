# roteiro.py — gera o roteiro em CENAS (trecho da fala + imagem) com o Gemini (grátis),
# confere as regras de segurança e cria a versão em inglês com as mesmas cenas
import json
import os
import re
import time

import requests

MODELO = (os.getenv("GEMINI_MODELO") or "gemini-3.5-flash-lite").strip()

# Formatos que se alternam a cada vídeo, para o canal não ficar "repetitivo"
FORMATOS = [
    "Mito ou verdade: comece apresentando uma crença popular sobre o tema e explique o que a ciência diz.",
    "O que acontece no seu corpo: explique de forma curiosa o que acontece no corpo em relação ao tema.",
    "3 hábitos simples: apresente 3 hábitos práticos e seguros ligados ao tema.",
    "Você sabia: abra com um fato curioso e confiável sobre o tema e explique o porquê.",
    "Erro comum: mostre um erro comum que as pessoas cometem sobre o tema e como fazer melhor.",
]

# Palavras/expressões que derrubam um vídeo de saúde. Se aparecerem, o roteiro é refeito.
PROIBIDOS = {
    "pt": [
        r"\bcur(a|ar|ou|am|ará|aria)\b",
        r"milagr",
        r"detox",
        r"\d+\s?(mg|mcg|ui|g por dia)\b",
        r"\bdosage[mn]",
        r"pare de tomar",
        r"substitu\w*\s+(o |a |os |as )?(rem[eé]dio|medica\w*|tratamento)",
        r"garantid",
        r"emagre\w*\s+r[aá]pid",
    ],
    "en": [
        r"\bcur(e|es|ed|ing)\b",
        r"miracle",
        r"detox",
        r"\d+\s?(mg|mcg|iu|grams? (a|per) day)\b",
        r"\bdosage",
        r"stop taking",
        r"replac\w*\s+(your |the )?(medicine|medication|treatment)",
        r"guarantee",
        r"lose weight fast",
    ],
}

# Imagens que não podem aparecer no canal (políticas do YouTube e regras de saúde do canal)
IMAGEM_PROIBIDA = re.compile(
    r"urin|\bpee\b|fece|faece|stool|poop|vomit|blood|bleed|wound|injur|scar\b|needle|syringe|inject|"
    r"surger|operat|hospital bed|\bsick\b|corpse|dead|naked|nude|undress|bikini|toilet|diarrh|\bpus\b|"
    r"rash|acne|pimple|pill|tablet|capsule|medicine|medication|drug|supplement|vaccine|cigarette|alcohol",
    re.IGNORECASE,
)

# Animais: o canal fala de saúde HUMANA, então nenhuma foto com bicho
# (peixe e frango ficam de fora da lista porque aparecem como comida em vídeos de alimentação)
ANIMAIS = re.compile(
    r"\b(animals?|pets?|wildlife|zoo|fauna|mammals?|primates?|monkeys?|apes?|gorillas?|chimp\w*|"
    r"macaques?|baboons?|lemurs?|orangutans?|dogs?|doggy|pupp(y|ies)|canine|cats?|kitt(y|en|ens)|feline|"
    r"horses?|pon(y|ies)|cows?|cattle|calf|bulls?|pigs?|piglets?|sheep|lambs?|goats?|rabbits?|bunn(y|ies)|"
    r"mouse|mice|rats?|hamsters?|guinea pig|squirrels?|birds?|parrots?|owls?|eagles?|ducks?|geese|goose|"
    r"hens?|roosters?|chicks|pigeons?|swans?|penguins?|aquarium|sharks?|dolphins?|whales?|seals?|"
    r"lions?|tigers?|leopards?|cheetahs?|bears?|pandas?|koalas?|elephants?|giraffes?|zebras?|deer|"
    r"foxes|fox|wol(f|ves)|kangaroos?|camels?|insects?|bees?|butterfl(y|ies)|spiders?|ants?|"
    r"snakes?|reptiles?|lizards?|frogs?|turtles?|tortoises?|crocodiles?|beasts?|paws?|fur)\b",
    re.IGNORECASE,
)

PROMPT ="""Você é roteirista de um canal educativo de saúde e bem-estar no YouTube Shorts, em português do Brasil.

Tema: {tema}
Categoria: {categoria}
Formato: {formato}

REGRAS DE SEGURANÇA (obrigatórias):
- Use apenas informação de consenso de instituições reconhecidas (OMS, Ministério da Saúde, sociedades médicas brasileiras, NHS, CDC).
- Não faça diagnóstico. Não recomende remédios, suplementos, doses nem tratamentos.
- Não prometa cura, resultado garantido nem emagrecimento.
- Não use medo nem tom alarmista para prender a atenção.
- Quando fizer sentido, diga para procurar um profissional de saúde.
- Se não houver consenso científico sobre algo, não afirme.

ESTILO:
- A primeira frase é um gancho forte e curioso (até 12 palavras), sem "Olá" e sem "Neste vídeo".
- Linguagem simples, frases curtas, tom calmo e confiante.
- Entre 110 e 140 palavras no total, somando todas as falas (cerca de 50 segundos falados).
- Sem emojis, sem hashtags, sem markdown, sem símbolos de lista: escreva do jeito que se fala.
- A última fala termina com uma frase curta convidando a seguir o canal (sem pedir like).
- Não coloque aviso legal na narração (ele já aparece na tela e na descrição).

CENAS (o vídeo troca de imagem no momento em que cada fala começa):
- Divida a narração em 6 a 8 cenas, na ordem. Cada cena tem uma "fala" (1 ou 2 frases, de 12 a 25 palavras) e uma "imagem".
- "imagem": de 2 a 3 palavras EM INGLÊS, só substantivos e adjetivos concretos, que mostram exatamente o que aquela fala diz.
  Use palavras que aparecem como etiqueta (tag) de foto em bancos de imagem, sem "person", "with", "of", "holding".
  Ex. para hidratação: "glass water", "water bottle", "dry lips", "tired headache", "drinking water woman", "fruit watermelon".
- "tema_imagem": de 2 a 3 palavras EM INGLÊS com o assunto visual central do tema (ex.: "drinking water").
- Proibido termo abstrato ou genérico ("health", "body", "science", "lifestyle", "nature", "happy people").

REGRAS DAS IMAGENS (obrigatórias, para respeitar as políticas do YouTube):
- Nada de urina, fezes, vômito, sangue, feridas, cicatrizes, espinhas, manchas na pele, agulhas, seringas, cirurgias ou hospitais.
- Nada de remédios, comprimidos, suplementos, vacinas, cigarro ou bebida alcoólica.
- Nada de nudez, roupas íntimas, corpos expostos, pessoas doentes ou cenas tristes e assustadoras.
- Nada de animais (cachorro, gato, macaco, pássaro, inseto etc.): o canal fala de saúde humana, então mostre pessoas.
- Mostre o lado positivo e seguro: pessoas comuns, alimentos, água, exercício leve, ambientes do dia a dia.

Responda SOMENTE com um JSON neste formato:
{{
  "titulo": "até 70 caracteres, honesto, sem caixa alta exagerada",
  "tema_imagem": "assunto visual central em inglês",
  "cenas": [
    {{"fala": "trecho da narração", "imagem": "termo em inglês que mostra essa fala"}}
  ],
  "descricao": "2 ou 3 frases resumindo o vídeo",
  "tags": ["8 a 12 tags em português"],
  "fonte": "instituição de referência para a informação principal"
}}"""

PROMPT_EN = """You adapt Brazilian YouTube Shorts health scripts into natural American English for an English-speaking audience.

Below is the approved Portuguese script, split into {n} numbered lines. Each line is shown over its own image, so translate it LINE BY LINE: return exactly {n} English lines, in the same order, each one saying the same thing as its Portuguese line.

RULES (mandatory):
- Keep only consensus information from recognized institutions (WHO, CDC, NHS, national medical societies). If the source is Brazilian, use an international equivalent (e.g. WHO).
- No diagnosis. Do not recommend medicines, supplements, doses or treatments.
- No promises of cure, guaranteed results or weight loss. No fear or alarmist tone.
- The first line opens with a strong, curious hook, no "Hi" and no "In this video".
- Simple words, short sentences, calm and confident tone. Between 110 and 140 words in total.
- No emojis, hashtags, markdown or list symbols: write it the way it is spoken.
- The last line ends with a short sentence inviting people to follow the channel (do not ask for likes).
- No legal disclaimer in the narration.

Portuguese title: {titulo}
Portuguese lines:
{falas}

Portuguese description: {descricao}
Source: {fonte}

Respond ONLY with JSON in this format:
{{
  "titulo": "up to 70 characters, honest, no excessive caps",
  "falas": ["exactly {n} English lines, same order"],
  "descricao": "2 or 3 sentences summarizing the video",
  "tags": ["8 to 12 tags in English"],
  "fonte": "reference institution for the main information"
}}"""


def _chamar_gemini(prompt):
    chave = os.environ["GEMINI_API_KEY"].strip()  # .strip() evita erro 401 por espaço/quebra de linha no secret
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODELO}:generateContent?key={chave}"
    corpo = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.9},
    }
    for tentativa in range(5):
        r = requests.post(url, json=corpo, timeout=120)
        if r.status_code in (429, 500, 503):  # limite ou servidor ocupado: espera e tenta de novo
            time.sleep(20 * (tentativa + 1))
            continue
        r.raise_for_status()
        texto = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        texto = texto.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
        return json.loads(texto)
    raise RuntimeError("Gemini não respondeu depois de 5 tentativas")


def _limpar_falas(lista):
    return [" ".join(str(f).split()) for f in lista if str(f).strip()]


def problemas(dados, idioma="pt", n_cenas=None):
    """Lista o que está errado no roteiro (vazio = aprovado)."""
    erros = [f"campo vazio: {c}" for c in ("titulo", "falas", "descricao", "tags", "fonte") if not dados.get(c)]
    if idioma == "pt" and not dados.get("tema_imagem"):
        erros.append("campo vazio: tema_imagem")
    if erros:
        return erros
    falas = dados["falas"]
    if idioma == "pt" and not 4 <= len(falas) <= 10:
        erros.append(f"{len(falas)} cenas")
    if n_cenas is not None and len(falas) != n_cenas:
        erros.append(f"{len(falas)} falas em inglês para {n_cenas} cenas")
    palavras = len(dados["narracao"].split())
    if not 80 <= palavras <= 170:
        erros.append(f"narração com {palavras} palavras")
    texto = (dados["titulo"] + " " + dados["narracao"]).lower()
    for padrao in PROIBIDOS[idioma]:
        if re.search(padrao, texto):
            erros.append(f"termo proibido: {padrao}")
    if idioma == "pt":
        for termo in dados["busca_imagens"] + [dados["tema_imagem"]]:
            if not termo or IMAGEM_PROIBIDA.search(termo) or ANIMAIS.search(termo):
                erros.append(f"imagem proibida ou vazia: '{termo}'")
    return erros


def gerar_roteiro(tema, categoria, indice):
    """Roteiro em português, em cenas (é a base: as imagens e a versão em inglês saem dele)."""
    formato = FORMATOS[indice % len(FORMATOS)]
    prompt = PROMPT.format(tema=tema, categoria=categoria, formato=formato)
    for tentativa in range(1, 4):
        dados = _chamar_gemini(prompt)
        cenas = [c for c in (dados.get("cenas") or []) if isinstance(c, dict) and str(c.get("fala", "")).strip()]
        dados["falas"] = _limpar_falas(c["fala"] for c in cenas)
        dados["busca_imagens"] = [" ".join(str(c.get("imagem", "")).split()) for c in cenas]
        dados["narracao"] = " ".join(dados["falas"])
        dados["tema_imagem"] = " ".join(str(dados.get("tema_imagem", "")).split())
        erros = problemas(dados, "pt")
        if not erros:
            dados["titulo"] = dados["titulo"].strip()[:90]
            dados["formato"] = formato.split(":")[0]
            return dados
        print(f"⚠️ Roteiro PT reprovado (tentativa {tentativa}): {erros}")
    return None  # não passou nas regras: o tema será pulado


def traduzir_roteiro(roteiro_pt):
    """Versão em inglês com as mesmas cenas, fala por fala (as imagens continuam batendo com o que é dito)."""
    n = len(roteiro_pt["falas"])
    prompt = PROMPT_EN.format(
        n=n,
        titulo=roteiro_pt["titulo"],
        falas="\n".join(f"{i + 1}. {f}" for i, f in enumerate(roteiro_pt["falas"])),
        descricao=roteiro_pt["descricao"],
        fonte=roteiro_pt["fonte"],
    )
    for tentativa in range(1, 4):
        dados = _chamar_gemini(prompt)
        dados["falas"] = _limpar_falas(dados.get("falas") or [])
        dados["narracao"] = " ".join(dados["falas"])
        erros = problemas(dados, "en", n_cenas=n)
        if not erros:
            dados["titulo"] = dados["titulo"].strip()[:90]
            dados["formato"] = roteiro_pt["formato"]
            return dados
        print(f"⚠️ Roteiro EN reprovado (tentativa {tentativa}): {erros}")
    return None  # versão em inglês pulada neste vídeo
