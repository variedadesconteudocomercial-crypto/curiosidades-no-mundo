# video.py — monta o Short vertical 1080x1920: várias imagens com zoom lento, legenda grande,
# aviso fixo no topo e música de fundo opcional
import subprocess

FPS = 30
FONTE = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
ESTILO_LEGENDA = (
    "FontName=DejaVu Sans,FontSize=12,Bold=1,PrimaryColour=&H00FFFFFF,"
    "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,Alignment=2,MarginV=70"
)


def duracao(arquivo):
    saida = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", arquivo],
        capture_output=True, text=True, check=True,
    )
    return float(saida.stdout.strip())


def _duracoes(inicios, n, total):
    """Quanto tempo cada imagem fica na tela: do começo da sua fala até o começo da próxima."""
    if not inicios or len(inicios) != n:
        return [total / n] * n  # sem marcações: divide igual (comportamento antigo)
    marcas = [0.0] + [min(max(t, 0.0), total) for t in inicios[1:]] + [total]
    duracoes = [max(marcas[i + 1] - marcas[i], 0.0) for i in range(n)]
    # nenhuma imagem com menos de 0,8 s: o tempo que falta sai da imagem mais longa
    for i in range(n):
        if duracoes[i] < 0.8:
            maior = max(range(n), key=lambda k: duracoes[k])
            falta = 0.8 - duracoes[i]
            duracoes[maior] -= falta
            duracoes[i] = 0.8
    return duracoes


def montar_video(imagens, audio, legenda, aviso_txt, saida, musica=None, inicios=None, marca=None):
    """`inicios`: segundo em que cada fala começa; cada imagem entra junto com a sua fala.
    `marca`: logo do canal (PNG/WebP com transparência), fixa no canto superior direito."""
    total = duracao(audio) + 0.6
    duracoes = _duracoes(inicios, len(imagens), total)

    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for img in imagens:
        cmd += ["-i", img]
    i_audio = len(imagens)
    cmd += ["-i", audio]
    proxima = i_audio + 1
    if musica:
        cmd += ["-stream_loop", "-1", "-i", musica]
        i_musica = proxima
        proxima += 1
    if marca:
        cmd += ["-loop", "1", "-i", marca]
        i_marca = proxima

    filtros = []
    for i in range(len(imagens)):
        por_imagem = duracoes[i]
        quadros = int(por_imagem * FPS) + 1
        filtros.append(
            f"[{i}:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,"
            f"zoompan=z='min(zoom+0.0006,1.10)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d={quadros}:s=1080x1920:fps={FPS},trim=duration={por_imagem:.3f},setpts=PTS-STARTPTS[v{i}]"
        )
    juntar = "".join(f"[v{i}]" for i in range(len(imagens)))
    filtros.append(f"{juntar}concat=n={len(imagens)}:v=1:a=0,format=yuv420p[base]")
    filtros.append(f"[base]subtitles=filename='{legenda}':force_style='{ESTILO_LEGENDA}'[leg]")
    filtros.append(
        f"[leg]drawtext=fontfile={FONTE}:textfile='{aviso_txt}':fontsize=30:fontcolor=white@0.9:"
        f"box=1:boxcolor=black@0.45:boxborderw=14:x=(w-text_w)/2:y=120" + ("[av]" if marca else "[v]")
    )
    if marca:
        # marca d'água: 220 px de largura, 85% opaca, logo abaixo do aviso, no canto direito
        filtros.append(f"[{i_marca}:v]format=rgba,scale=220:-1,colorchannelmixer=aa=0.85[mk]")
        filtros.append("[av][mk]overlay=x=W-w-40:y=215:shortest=1[v]")
    if musica:
        filtros.append(f"[{i_musica}:a]volume=0.07[m]")
        filtros.append(f"[{i_audio}:a][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]")
        mapa_audio = "[a]"
    else:
        mapa_audio = f"{i_audio}:a"

    cmd += [
        "-filter_complex", ";".join(filtros),
        "-map", "[v]", "-map", mapa_audio,
        "-t", f"{total:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
        saida,
    ]
    subprocess.run(cmd, check=True)
    print(f"✅ Vídeo pronto: {saida} ({total:.1f}s)")
