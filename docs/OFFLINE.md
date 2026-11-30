# Offline operation and local brains

JARVIS is local-first: with no internet it still listens, thinks, speaks, runs
Windows skills and remembers everything. This page explains how offline mode
works and which open-weight models fit which hardware.

## How offline mode works

`OFFLINE_MODE` in `.env` has three values:

| Value | Behaviour |
| --- | --- |
| `auto` (default) | A cached TCP probe decides; when the network is down every cloud call is skipped |
| `on` | Offline is forced even with a working connection (air-gapped testing) |
| `off` | Cloud providers are always allowed |

While offline:

- Cloud brains (Kimi, Gemini, OpenAI, Claude) are removed from routing; only
  local providers (Ollama, `LOCAL_LLM_BASE_URL`) are attempted.
- Edge-TTS and ElevenLabs synthesis are skipped; already-cached Edge clips
  still play, otherwise the local SAPI voice (`pyttsx3`) speaks.
- Weather, news, web search, Wikipedia and deep research answer immediately
  with an "I am offline" message instead of waiting for timeouts.
- `GET /api/diagnostics` shows `offline_now` and the configured local model.

Everything that does not need the internet keeps working: wake word and
faster-whisper transcription (after the model's first download), memory and
knowledge search, tasks, calendar, budget, hardware telemetry, screenshots,
OCR, QR/barcodes, file and window control, workflows and the PWA shell.
Home Assistant is on your LAN, so it also works without internet.

## Choosing a local brain

| Your machine | Model tier | Examples |
| --- | --- | --- |
| 8 GB RAM, CPU only | 0.5B–2B | `qwen3:0.6b`, `llama3.2:1b` — fast routing, short replies |
| 16 GB RAM, CPU/iGPU | 3B–8B | `qwen3:4b`, `qwen3:8b`, `phi-4-mini` — good general assistant |
| 12–24 GB VRAM | 14B–32B (4-bit) | `qwen3:14b`, 30B-class AWQ/GGUF — strong reasoning, slower |
| 48–80 GB VRAM or unified memory | 70B-class or 100B+ MoE quantized | `llama3.3:70b`, DeepSeek/Qwen MoE GGUF |
| Server / multi-GPU (hundreds of GB) | 600B–2.8T MoE | DeepSeek 671B, Qwen 235B, **Kimi K3 (2.8T)** |

Kimi K3 is the 2.8-trillion-parameter open-weight MoE (16 of 896 experts active,
1M-token context). Its MXFP4 weights are on the order of a terabyte, so it
does not fit a laptop. Two ways to use it:

1. **Self-hosted (offline-capable):** run the weights with vLLM/SGLang on a
   machine with enough memory, then point JARVIS at it — traffic stays on your
   network, no internet required:

   ```ini
   LOCAL_LLM_BASE_URL=http://192.168.1.50:8000/v1
   LOCAL_LLM_MODEL=<served-model-name>
   ```

2. **Hosted open-weights API (online):** set `KIMI_API_KEY` from
   <https://platform.kimi.ai>. Base URL defaults to `https://api.moonshot.ai/v1`,
   model `kimi-k3`. `KIMI_REASONING_EFFORT` (`low`/`high`/`max`) trades latency
   for depth; K3 always thinks, so `low` is the responsive default.

## Serving a local model

**Ollama** (simplest):

```powershell
ollama pull qwen3:4b
# OLLAMA_MODEL=qwen3:4b is already the default
```

**llama.cpp** (GGUF files, CPU or partial GPU offload):

```powershell
llama-server -m .\models\model.gguf -c 32768 --port 8080
```

**LM Studio**: enable the local server (port 1234), then:

```ini
LOCAL_LLM_BASE_URL=http://127.0.0.1:1234/v1
LOCAL_LLM_MODEL=your-loaded-model
```

**vLLM / SGLang** (GPU servers, MoE weights): start the server with your
card vendor's instructions, then set `LOCAL_LLM_BASE_URL` to its `/v1` endpoint.
`LOCAL_LLM_API_KEY` is optional and only needed when the server requires one.

JARVIS probes `GET {LOCAL_LLM_BASE_URL}/models` before using the server, so an
empty value simply means "not configured".

## First-run internet needs

Some assets download once and then work forever offline:

- faster-whisper speech model (`STT_MODEL`, cached under `%LOCALAPPDATA%\JARVIS`)
- openWakeWord ONNX files (cached by the voice engine)
- the bundled PWA/frontend build (already shipped in the repo)

Download them once while online, then set `OFFLINE_MODE=on` if you want to
prove the machine never calls out.

## Verifying offline operation

```powershell
# Force offline and start without a microphone
$env:OFFLINE_MODE="on"
python start.py --no-voice

# Ask the API who is thinking
curl http://127.0.0.1:8000/api/status
```

`/api/status` reports `brain.provider` (e.g. `ollama` or `local`) and
`brain.offline: true`. `python tools/diagnose.py` bundles the same view.
