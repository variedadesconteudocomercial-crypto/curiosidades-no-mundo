name: render

# Disparado pelo n8n (workflow Media) via API:
# POST /repos/{dono}/{repo}/actions/workflows/render.yml/dispatches
# O video pronto vira um release com tag job-<job_id>; o n8n consulta essa tag.
on:
  workflow_dispatch:
    inputs:
      job_id:
        description: "Identificador unico do video"
        required: true
      payload:
        description: "JSON com audio_url, clipes e duracao"
        required: true

permissions:
  contents: write

concurrency:
  group: render
  cancel-in-progress: false

jobs:
  render:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    env:
      JOB_ID: ${{ inputs.job_id }}
      PAYLOAD: ${{ inputs.payload }}
      GH_TOKEN: ${{ github.token }}
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          cache: pip

      - name: Instalar ffmpeg e fonte
        run: |
          sudo apt-get update -qq
          sudo apt-get install -y -qq ffmpeg fonts-montserrat > /dev/null
          fc-list | grep -i montserrat | head -3 || echo "Montserrat nao encontrada, usando fonte padrao"

      - name: Instalar Whisper
        run: pip install -q -r requirements.txt

      - name: Cache do modelo Whisper
        uses: actions/cache@v4
        with:
          path: ~/.cache/huggingface
          key: whisper-small-v1

      - name: Limpar videos antigos (mais de 3 dias)
        continue-on-error: true
        run: |
          limite=$(date -u -d '3 days ago' +%Y-%m-%dT%H:%M:%SZ)
          gh release list --limit 200 --json tagName,createdAt \
            --jq ".[] | select(.tagName | startswith(\"job-\")) | select(.createdAt < \"$limite\") | .tagName" |
          while read -r tag; do gh release delete "$tag" --cleanup-tag -y; done

      - name: Renderizar
        run: python render.py 2>&1 | tee render.log

      - name: Publicar video
        run: |
          gh release create "job-$JOB_ID" out/video.mp4 \
            --title "Video $JOB_ID" \
            --notes "OK - run ${{ github.run_id }}"

      - name: Avisar erro
        if: failure()
        run: |
          gh release create "job-$JOB_ID" \
            --title "ERRO $JOB_ID" \
            --notes "ERRO - veja ${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}
          $(tail -n 12 render.log 2>/dev/null)" || true
