#!/bin/sh
set -e

echo "Starting Ollama server in background..."
ollama serve &
OLLAMA_PID=$!

echo "Waiting for Ollama API to become ready..."
until curl -sf http://localhost:11434 > /dev/null 2>&1; do
  sleep 2
done
echo "Ollama is ready."

# Pull each model only if it is not already present in the volume cache.
pull_if_missing() {
  MODEL="$1"
  if ollama list | grep -q "^${MODEL}"; then
    echo "Model ${MODEL} already present — skipping pull."
  else
    echo "Pulling ${MODEL} (this may take several minutes on first run)..."
    ollama pull "${MODEL}"
    echo "Model ${MODEL} ready."
  fi
}

pull_if_missing "llama3.2"
pull_if_missing "nomic-embed-text"

echo "All models ready. Keeping container alive..."
wait "$OLLAMA_PID"
