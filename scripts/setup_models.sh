#!/usr/bin/env bash
# Prepare the local LLMs used by IncidentLens AI under the names the code expects.
#
#   scripts/setup_models.sh            # pull from the Ollama registry (normal internet access)
#   scripts/setup_models.sh --gguf DIR # import GGUF files already downloaded into DIR (offline / registry blocked)
#
# Works with a native `ollama` binary or the `incidentlens-ollama` container (docker compose --profile ollama up -d).
# Model weights are stored by Ollama outside this repository and must never be committed.
set -euo pipefail

if command -v ollama >/dev/null 2>&1; then OLLAMA=(ollama)
elif docker ps --format '{{.Names}}' | grep -qx incidentlens-ollama; then OLLAMA=(docker exec incidentlens-ollama ollama)
elif docker ps --format '{{.Names}}' | grep -qx ollama; then OLLAMA=(docker exec ollama ollama)
else echo "Ollama not found: install it (https://ollama.com) or run: docker compose --profile ollama up -d ollama" >&2; exit 1
fi

# name expected by IncidentLens  ->  Ollama registry tag  ->  GGUF file (Hugging Face: Qwen/Qwen2.5-*-Instruct-GGUF)
MODELS=(
  "qwen2.5-3b-instruct|qwen2.5:3b-instruct-q4_K_M|qwen2.5-3b-instruct-q4_k_m.gguf"
  "qwen2.5-1.5b-instruct|qwen2.5:1.5b-instruct-q4_K_M|qwen2.5-1.5b-instruct-q4_k_m.gguf"
)

if [[ "${1:-}" == "--gguf" ]]; then
  DIR="${2:?usage: --gguf DIR}"
  for m in "${MODELS[@]}"; do
    IFS='|' read -r name tag file <<<"$m"
    [[ -f "$DIR/$file" ]] || { echo "skip $name: $DIR/$file not found"; continue; }
    # inside the container the directory must be mounted (see docs/setup.md); natively the host path is used
    src="$DIR/$file"; [[ "${OLLAMA[0]}" == docker ]] && src="/models/$file"
    printf 'FROM %s\nPARAMETER temperature 0.1\n' "$src" > /tmp/Modelfile.$name
    if [[ "${OLLAMA[0]}" == docker ]]; then
      docker cp /tmp/Modelfile.$name "${OLLAMA[2]}:/tmp/Modelfile.$name"
    fi
    "${OLLAMA[@]}" create "$name" -f /tmp/Modelfile.$name
  done
else
  for m in "${MODELS[@]}"; do
    IFS='|' read -r name tag file <<<"$m"
    "${OLLAMA[@]}" pull "$tag"
    "${OLLAMA[@]}" cp "$tag" "$name"
  done
fi
"${OLLAMA[@]}" list
