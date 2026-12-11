# Simplified Compose examples

Short `compose.yml` files for the usual set-ups. Each one stands alone: save it as `compose.yml` in an empty folder, run
`docker compose up -d`, then `docker compose logs drollery` for your one-time setup code, and open <http://localhost:8080>.

These are trimmed down on purpose. The project's own [`docker-compose.yml`](../docker-compose.yml) is the complete version.
See [What the simple versions leave out](#what-the-simple-versions-leave-out) before using one on a server that other people
can reach.

- [1. Drollery only](#1-drollery-only)
- [2. Drollery with Ollama for tagging](#2-drollery-with-ollama-for-tagging-4-cores-4-gb)
- [3. Drollery with Whisper for transcription](#3-drollery-with-whisper-for-transcription)
- [4. Everything together](#4-everything-together)

To stay on one release, keep the version number in the image name. To follow the newest version, use `:latest`.

## 1. Drollery only

```yaml
services:
  drollery:
    image: ghcr.io/scriptknight-de/drollery:0.28.1
    restart: unless-stopped
    ports:
      - "8080:8080"
    volumes:
      - drollery-data:/data

volumes:
  drollery-data:
```

## 2. Drollery with Ollama for tagging (4 cores, 4 GB)

Ollama runs the AI model that names and tags your items. It is capped at 4 CPU cores and 4 GB of memory, handles one request
at a time, and unloads the model right after each request, so it takes no memory while nothing is being tagged.

```yaml
services:
  drollery:
    image: ghcr.io/scriptknight-de/drollery:0.28.1
    restart: unless-stopped
    ports:
      - "8080:8080"
    volumes:
      - drollery-data:/data

  ollama:
    image: ollama/ollama:latest
    restart: unless-stopped
    cpus: "4"
    mem_limit: 4g
    environment:
      OLLAMA_KEEP_ALIVE: "0"            # unload the model right after each request
      OLLAMA_MAX_LOADED_MODELS: "1"
      OLLAMA_NUM_PARALLEL: "1"
    volumes:
      - ollama-models:/root/.ollama     # downloaded models survive rebuilds

volumes:
  drollery-data:
  ollama-models:
```

After the first start, download a small picture model once:

```bash
docker compose exec ollama ollama pull moondream
```

Then open Settings > AI models, add a model with the preset "Ollama (local vision)", change its address to
`http://ollama:11434/v1`, and assign it to "Naming and tagging". Keep "Jobs at the same time" at 1.

## 3. Drollery with Whisper for transcription

Whisper turns speech in sounds and clips into searchable text. It runs on the CPU, is capped at 4 cores and 3 GB, and
unloads its model after 10 idle minutes.

```yaml
services:
  drollery:
    image: ghcr.io/scriptknight-de/drollery:0.28.1
    restart: unless-stopped
    ports:
      - "8080:8080"
    volumes:
      - drollery-data:/data

  whisper:
    image: ghcr.io/speaches-ai/speaches:0.8.3-cpu
    restart: unless-stopped
    cpus: "4"
    mem_limit: 3g
    environment:
      ENABLE_UI: "false"                # the API is all Drollery needs
      WHISPER__COMPUTE_TYPE: int8       # lighter and faster than float32 on a CPU
      WHISPER__TTL: "600"               # unload the model after 10 idle minutes
    volumes:
      - whisper-models:/home/ubuntu/.cache/huggingface/hub

volumes:
  drollery-data:
  whisper-models:
```

Then open Settings > AI models, add a model with the preset "Whisper server" (address `http://whisper:8000/v1`), and assign
it to "Transcription".

## 4. Everything together

```yaml
services:
  drollery:
    image: ghcr.io/scriptknight-de/drollery:0.28.1
    restart: unless-stopped
    ports:
      - "8080:8080"
    volumes:
      - drollery-data:/data

  ollama:
    image: ollama/ollama:latest
    restart: unless-stopped
    cpus: "4"
    mem_limit: 4g
    environment:
      OLLAMA_KEEP_ALIVE: "0"
      OLLAMA_MAX_LOADED_MODELS: "1"
      OLLAMA_NUM_PARALLEL: "1"
    volumes:
      - ollama-models:/root/.ollama

  whisper:
    image: ghcr.io/speaches-ai/speaches:0.8.3-cpu
    restart: unless-stopped
    cpus: "4"
    mem_limit: 3g
    environment:
      ENABLE_UI: "false"
      WHISPER__COMPUTE_TYPE: int8
      WHISPER__TTL: "600"
    volumes:
      - whisper-models:/home/ubuntu/.cache/huggingface/hub

volumes:
  drollery-data:
  ollama-models:
  whisper-models:
```

Both AI services are capped separately. Running both at full load needs about 7 GB of memory, so on a small machine let
only one of them work at a time, or lower the limits.

## What the simple versions leave out

- **Whisper helpers.** The project's file runs two one-shot containers: `whisper-permissions` fixes the ownership of the model
  volume, and `whisper-model` downloads the model on the first start and waits until the server is healthy. Without them, a
  model volume that already holds root-owned files can make downloads fail with "Permission denied", the model is not
  downloaded in advance, and Whisper may not be ready the moment Drollery starts.
- **Hardening of Drollery.** The project's file runs Drollery with a read-only filesystem, no Linux capabilities,
  `no-new-privileges`, a small memory disk for `/tmp`, and `TMPDIR` pointing into the data volume. The simple versions do
  none of this.
- **`.env` settings and profiles.** The project's file reads `.env` (port, bind address, image, CPU and memory limits) and
  turns Whisper and Ollama on with `COMPOSE_PROFILES`. Here every value is written into the file and every service always
  starts.
- **The Docker host.** The project's file maps `host.docker.internal`, so Drollery can reach an Ollama or Whisper server that
  runs directly on the host. To get that, add this to the `drollery` service:

  ```yaml
      extra_hosts:
        - "host.docker.internal:host-gateway"
  ```
