# Configuration

Most things are set in the web interface (**Settings**). Two files cover the rest: `.env` next to `docker-compose.yml`
(for Docker) and `config.toml` inside the data volume (for Drollery itself).

## `.env` (Docker)

Copy `.env.example` to `.env` and fill in what you use. Every line is optional.

| Variable | What it does |
|---|---|
| `DROLLERY_PORT` | the port the web interface is published on (default `8080`) |
| `DROLLERY_BIND` | the host address the port is published on (default `0.0.0.0`, all interfaces; use `127.0.0.1` when a reverse proxy on the same machine is the only way in) |
| `DROLLERY_IMAGE` | the image `docker compose up -d` pulls (default `ghcr.io/scriptknight-de/drollery:latest`); pin a release such as `ghcr.io/scriptknight-de/drollery:0.34.1`. `docker compose up -d --build` builds from the folder instead |
| `DROLLERY_SETUP_CODE` | choose your own first-run setup code instead of the generated one (in `.env`, or directly in the compose file) |
| `DROLLERY_COOKIE_SECURE` | set to `1` when the site is served over HTTPS, so cookies are marked Secure. Not needed when a trusted proxy says so, or when you browse the https address set as public address |
| `FORWARDED_ALLOW_IPS` | behind a reverse proxy: the address or network the proxy connects from, see [Behind a reverse proxy](#behind-a-reverse-proxy) |
| `DROLLERY_PUBLIC_URL` | the address used in share links when you share beyond your home network, e.g. `https://memes.example.org` (can also be set under **Settings > Shares**) |
| `COMPOSE_PROFILES` | set to `whisper` to start the optional speech-to-text container |
| `WHISPER_MODEL`, `WHISPER_CPUS`, `WHISPER_MEM_LIMIT` | which Whisper model to use and how much of the machine it may take |

## Behind a reverse proxy

Drollery limits wrong sign-ins and unknown share links per visitor address, and marks its cookies Secure when the visit
came over https. A proxy hides both unless Drollery trusts what it says (`X-Forwarded-For` and `X-Forwarded-Proto`, which
the proxy has to send, together with the original `Host`):

```bash
FORWARDED_ALLOW_IPS=172.16.0.0/12   # a proxy on the same machine or in a Docker network
DROLLERY_BIND=127.0.0.1             # only for a proxy on the same machine: nobody else can reach the port
```

For a proxy on another machine, put that machine's address. Name only the proxy: whoever is trusted here can claim to be
any visitor, so never use `*` while the port is open to the network.

## Content and configuration apart

By default one Docker volume holds everything. `docker-compose.content.yml` puts your files (`library/`, with their
`metadata.json`) in a folder on the machine, and leaves `config.toml`, the database, thumbnails and browser-friendly copies
of videos in the volume. New items are first stored in the volume and then moved, so keep room there for your largest file.
Restoring a backup unpacks all of it in the volume before the files move, so a restore needs room there for the whole
backup.

This needs Drollery 0.32.0 or newer: run `docker compose pull` first if you have an older image.

On a fresh install:

```bash
mkdir -p content && sudo chown 1000:1000 content          # Drollery runs as user 1000
echo "COMPOSE_FILE=docker-compose.yml:docker-compose.content.yml" >> .env
docker compose up -d
```

On an install that already holds files, copy them out **before** the new folder is mounted, which would otherwise hide
them (make a backup first):

```bash
docker compose stop drollery
mkdir -p content
docker compose cp -a drollery:/data/library/. ./content/
sudo chown -R 1000:1000 content
echo "COMPOSE_FILE=docker-compose.yml:docker-compose.content.yml" >> .env
docker compose up -d
```

Check that your items open. The old copy stays in the volume, hidden behind the folder, until you delete it.
`DROLLERY_CONTENT_DIR` in `.env` names another folder, for example on a second disk. **Settings > Backup** covers both
places; a copy of the volume alone does not include your files any more.

`DROLLERY_DATA_DIR` in `.env` replaces the volume itself with a folder (also owned by user 1000). Setting it on an existing
install starts with an empty library unless you copy the volume's contents into it first.

## Time zone

Times are shown in the server's time, which in a container is UTC. An admin chooses another zone under **Settings >
Profile**; it applies to everyone, and to the hour of the automatic backup. `TZ` in `.env` changes the server's own clock
instead, and with it the dates in `metadata.json` and the year folders.

## `config.toml`

On the first start Drollery copies its defaults to `config.toml` in the data volume. Edit that copy and restart:

```bash
docker compose exec drollery vi /data/config.toml      # or copy it out with docker cp, edit, copy back
docker compose restart drollery
```

| Setting | Default | Meaning |
|---|---|---|
| `allow_command_models` | `false` | may a model added under Settings > AI models be a **Local command**, a program Drollery runs? Commands written in `config.toml` itself always run |
| `max_upload_mb` | 10240 | largest single file you can upload (pictures, clips, sounds), and the largest file a link download may fetch. A video from a link that is bigger than this is not saved: the job fails and says so |
| `max_movie_mb` | 16384 | largest single movie file |
| `max_album_mb` | 2048 | all tracks of one album together, and the unpacked size of a ZIP |
| `max_album_tracks` | 500 | most tracks in one album |
| `metadata_lookup` | `true` | offer the online lookups (MusicBrainz, IMDb); nothing is sent unless you press the button |
| `metadata_user_agent` | empty | sent to the lookup services; empty means just `Drollery/<version>`. MusicBrainz likes a contact URL here if you query a lot |
| `worker_concurrency` | 1 | background jobs at once (1 to 8); keep it at 1 on a Raspberry Pi. Settings > AI models > Background jobs overrides it |
| `job_max_attempts` | 3 | retries before a job is marked failed |
| `fetch_timeout` | 900 | seconds allowed for one link download |
| `fetch_max_files` | 4 | files kept from one page or gallery link |
| `allow_private_fetch` | `false` | see below |
| `backup_dir` | empty | where the automatic backups (Settings > Backup) are written; empty means the `backups` folder in the data volume. Use a folder on another disk or a mounted share to be safe from losing the volume |
| `fetch_allow_hosts` | `[]` | see below |

### Fetching links

When you add a link, the **server** downloads it. So that nobody can use that to reach things only the server can reach,
links that point to **private or local addresses** (`localhost`, `192.168.x.x`, `10.x.x.x`, `172.16-31.x.x`, link-local
addresses such as the cloud metadata address `169.254.169.254`, and their IPv6 equivalents) are refused by default. The
check runs when the link is added, again when the download runs, and on every redirect of a direct download.

To fetch from your own network on purpose:

```toml
allow_private_fetch = true                          # switch the check off, or
fetch_allow_hosts = ["nas.lan", "10.0.0.0/24"]      # allow just these hosts, addresses or networks
```

It is a strong defence against the usual attacks, not a sandbox: a hostile DNS server or a redirect that `yt-dlp` or
`gallery-dl` follow by themselves can still get around it. For strong isolation run the container on a network that
cannot reach your internal services.

## Optional AI (speech-to-text, naming, tagging)

Nothing is required and nothing is bundled. In the web interface, **Settings > AI models** is where you define a model,
give it a job and test the connection. Two jobs exist:

| Job | What it does | What it receives |
|---|---|---|
| Transcription | writes down what is said in clips, sounds and album tracks, so it becomes searchable | an extracted mono 16 kHz MP3 |
| Naming and tagging | suggests a title, a description and tags | a 640 px preview picture and/or the transcript |

**Adding a provider.** On the *Add a model* page, pick a preset or **Custom provider** (an empty form for any
OpenAI-compatible service, such as Google Gemini at `https://generativelanguage.googleapis.com/v1beta/openai/`). Once a
base URL is entered, Drollery asks the server for its model list by itself (and again when you change the address or
key) and you **choose the model from that list**, so a misspelled name cannot happen. Pick *Other...* to type a name the
server does not list. Names that come with a `models/` prefix (Gemini does that) are shown without it, which is what
chat calls expect.

A model can be:

| Type | Use it for |
|---|---|
| OpenAI-compatible API | Ollama (`http://host.docker.internal:11434/v1`), llama.cpp server, LocalAI, faster-whisper-server, OpenAI, OpenRouter... on this machine, on another one in your network, or in the cloud |
| Command | a local program that prints the result, e.g. `whisper-cli -m /models/ggml-tiny.bin -f {input} -nt` (`{input}` is replaced by the file) |

API keys you enter there are stored in the database inside the data volume and never shown again. Movies are never
transcribed or named automatically (they run for hours); nothing runs on a file unless a model is assigned.

`config.toml` also accepts `[transcribe]` and `[describe]` sections as a fallback for anything you leave on "From
config.toml"; see the comments in the file.

### Whisper, as a second container

The compose file includes an optional speech-to-text server ([Speaches](https://github.com/speaches-ai/speaches),
faster-whisper, int8 on CPU) with the **small** model. It is not published to the host; Drollery reaches it inside the
Docker network.

```bash
echo 'COMPOSE_PROFILES=whisper' >> .env     # opt in
docker compose up -d                        # starts it and downloads the model (about 460 MB) once
```

Then add a model under **Settings > AI models** with the **Whisper server** preset and assign it to **Transcription**.
The model name must match `WHISPER_MODEL` (default `Systran/faster-whisper-small`; `-tiny`, `-base`, `-medium` and
`-large-v3` also work).

### If the model does not download

The helper container `whisper-model` asks the Whisper server to download the model once and then exits. When that fails
it prints the HTTP code, the server's answer and the usual cause (`docker compose logs whisper-model`), and retries a
few times if the problem might pass. What the codes mean:

| Code | Meaning | What to do |
|---|---|---|
| `404` | the model name does not exist | fix `WHISPER_MODEL` in `.env` (for example `Systran/faster-whisper-small`) |
| `500` | the Whisper server could not fetch or store the model: it cannot reach `huggingface.co`, or it cannot write to the model volume (`Permission denied` in the server log; the `whisper-permissions` step of the compose file fixes that on every start) | read the reason in `docker compose logs whisper`; check the machine's DNS, firewall or proxy, or whether Hugging Face is up; test with `docker compose exec whisper curl -sI https://huggingface.co` |
| `000` | the helper cannot reach the Whisper server at all | `docker compose ps`: is the `whisper` container running and healthy? |

**A machine without internet:** copy the downloaded model from a machine where it worked (the volume is called
`<folder>_whisper-models`, see `docker volume ls`):

```bash
# on the machine that has the model
docker run --rm -v drollery_whisper-models:/m -v "$PWD":/b alpine tar czf /b/whisper-models.tgz -C /m .
# on the offline machine, after copying the file over
docker run --rm -v drollery_whisper-models:/m -v "$PWD":/b alpine sh -c "cd /m && tar xzf /b/whisper-models.tgz"
docker compose up -d
```

**Speed depends on your processor.** Whisper's fast int8 code needs a CPU feature called AVX2. On a virtual machine whose
CPU type hides it (for example a generic "QEMU Virtual CPU"), transcription of the small model runs about as fast as real
time. Setting the virtual CPU type to `host` in your hypervisor fixes that.
