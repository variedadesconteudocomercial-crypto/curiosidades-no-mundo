# main.py — pega o próximo tema, gera o vídeo em PT e EN e publica cada um no seu canal
# (roda sozinho no GitHub Actions)
import csv
import glob
import json
import os
import random
import sys
from datetime import datetime, timezone

from roteiro import gerar_roteiro, traduzir_roteiro
from narracao import gerar_narracao
from imagens import baixar_imagens
from video import montar_video
from youtube import publicar, credenciais_ok

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(RAIZ)

SAIDA = "saida"
IDIOMAS = [i.strip().lower() for i in (os.getenv("IDIOMAS") or "pt,en").split(",") if i.strip()]

AVISO = {
    "pt": "Conteúdo informativo. Não substitui orientação médica.",
    "en": "Informational content. Not a substitute for medical advice.",
}
RODAPE = {
    "pt": (
        "⚠️ Conteúdo informativo e educativo. Não substitui consulta, diagnóstico ou tratamento "
        "com médico, nutricionista, psicólogo ou outro profissional de saúde."
    ),
    "en": (
        "⚠️ Informational and educational content. Not a substitute for consultation, diagnosis or "
        "treatment by a doctor, dietitian, psychologist or other health professional."
    ),
}
FONTE = {"pt": "Fonte de referência", "en": "Reference source"}
HASHTAGS = {"pt": "#saude #bemestar #shorts", "en": "#health #wellness #shorts"}


def ler_temas():
    temas = []
    with open("temas.txt", encoding="utf-8") as f:
        for linha in f:
            linha = linha.strip()
            if linha and not linha.startswith("#") and "|" in linha:
                categoria, tema = [p.strip() for p in linha.split("|", 1)]
                temas.append((categoria, tema))
    return temas


def ler_estado():
    if os.path.exists("estado.json"):
        with open("estado.json", encoding="utf-8") as f:
            return json.load(f)
    return {"proximo": 0}


def salvar_progresso(estado, indice, tema, status, ids=None):
    ids = ids or {}
    estado["proximo"] = indice + 1
    with open("estado.json", "w", encoding="utf-8") as f:
        json.dump(estado, f, ensure_ascii=False, indent=2)
    novo = not os.path.exists("historico.csv")
    with open("historico.csv", "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if novo:
            w.writerow(["data_utc", "indice", "tema", "status", "video_id_pt", "video_id_en"])
        w.writerow([datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), indice, tema, status,
                    ids.get("pt", ""), ids.get("en", "")])


def main():
    publicar_agora = (os.getenv("PUBLICAR") or "false").strip().lower() == "true"
    temas = ler_temas()
    estado = ler_estado()
    indice = estado["proximo"]
    tema_manual = (os.getenv("TEMA_MANUAL") or "").strip()
    if tema_manual:
        # Tema digitado no "Run workflow": não mexe na fila da lista
        categoria, tema = "Saúde e bem-estar", tema_manual
    else:
        categoria, tema = temas[indice % len(temas)]
    print(f"🩺 Tema: {tema} ({categoria}) | idiomas={IDIOMAS} | manual={bool(tema_manual)} | publicar={publicar_agora}")

    os.makedirs(SAIDA, exist_ok=True)

    # 1) Roteiro em português (base de tudo)
    roteiro_pt = gerar_roteiro(tema, categoria, indice)
    if roteiro_pt is None:
        print("⏭️ Tema pulado: o roteiro não passou nas regras de segurança 3 vezes.")
        if publicar_agora and not tema_manual:
            salvar_progresso(estado, indice, tema, "pulado")
        return
    roteiros = {"pt": roteiro_pt}
    print(f"📜 [pt] {roteiro_pt['titulo']} [{roteiro_pt['formato']}]")
    print(f"🔎 Imagens: tema '{roteiro_pt['tema_imagem']}' | {roteiro_pt['busca_imagens']}")

    # 2) Versão em inglês (mesmas ideias, na mesma ordem)
    if "en" in IDIOMAS:
        roteiro_en = traduzir_roteiro(roteiro_pt)
        if roteiro_en:
            roteiros["en"] = roteiro_en
            print(f"📜 [en] {roteiro_en['titulo']}")
        else:
            print("⏭️ [en] Versão em inglês pulada: não passou nas regras de segurança.")

    # 3) Imagens: baixadas uma vez e usadas nos dois vídeos
    imagens = baixar_imagens(roteiro_pt["busca_imagens"], f"{SAIDA}/imagens", roteiro_pt["tema_imagem"])
    musicas = glob.glob("assets/musica/*.mp3")
    musica = random.choice(musicas) if musicas else None

    # 4) Um vídeo por idioma, cada um na sua pasta (saida/pt, saida/en)
    videos = {}
    for idioma in IDIOMAS:
        if idioma not in roteiros:
            continue
        rot = roteiros[idioma]
        pasta = f"{SAIDA}/{idioma}"
        os.makedirs(pasta, exist_ok=True)
        with open(f"{pasta}/roteiro.json", "w", encoding="utf-8") as f:
            json.dump(rot, f, ensure_ascii=False, indent=2)
        inicios = gerar_narracao(rot["narracao"], f"{pasta}/audio.mp3", f"{pasta}/legenda.srt", idioma,
                                 falas=rot["falas"])
        for n, (t, fala) in enumerate(zip(inicios, rot["falas"])):
            print(f"   🎬 [{idioma}] cena {n + 1} em {t:5.1f}s: {fala[:60]}")
        with open(f"{pasta}/aviso.txt", "w", encoding="utf-8") as f:
            f.write(AVISO[idioma])
        videos[idioma] = f"{pasta}/video.mp4"
        marca = next((m for m in glob.glob(f"assets/marca/{idioma}.*")), None)  # logo do canal, se existir
        montar_video(imagens, f"{pasta}/audio.mp3", f"{pasta}/legenda.srt", f"{pasta}/aviso.txt",
                     videos[idioma], musica, inicios=inicios, marca=marca)

    if not publicar_agora:
        print("🧪 Modo teste: vídeos gerados, mas não publicados. Baixe em Actions > Artifacts.")
        return

    # 5) Publica cada vídeo no seu canal
    ids, falhas = {}, []
    for idioma, video in videos.items():
        if not credenciais_ok(idioma):
            print(f"⏭️ [{idioma}] Sem credenciais do YouTube para este canal: vídeo gerado, mas não publicado.")
            continue
        rot = roteiros[idioma]
        descricao = (
            f"{rot['descricao']}\n\n"
            f"{FONTE[idioma]}: {rot['fonte']}\n\n"
            f"{RODAPE[idioma]}\n\n{HASHTAGS[idioma]}"
        )
        try:
            ids[idioma] = publicar(video, f"{rot['titulo']} #shorts", descricao, rot["tags"], idioma)
        except Exception as e:
            print(f"❌ [{idioma}] {e}")
            falhas.append(idioma)

    if not ids:
        raise RuntimeError("Nenhum vídeo foi publicado (veja os erros acima)")

    status = "publicado" + (f" (falhou: {', '.join(falhas)})" if falhas else "")
    if tema_manual:
        salvar_progresso(estado, indice - 1, tema, status + " (manual)", ids)  # fila continua igual
    else:
        salvar_progresso(estado, indice, tema, status, ids)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"❌ Erro: {e}")
        sys.exit(1)
