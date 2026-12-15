"""Speech-to-text for every track of an album, so that what is said in a track can be searched."""
import json
import sqlite3

import pytest

from drollery import accounts, albums, db, pipeline, providers
from test_accounts import MODEL
from test_album import album_id, make_audio, make_mp3, mp3s, upload  # noqa: F401  (mp3s is a fixture)
from test_share import anon_client  # noqa: F401


def enable_transcription(client):
    client.post("/settings/ai/models", data={**MODEL, "name": "Whisper test", "model": "whisper-1"})
    from drollery import accounts
    mid = str(next(m["id"] for m in accounts.list_models() if m["name"] == "Whisper test"))
    client.post("/settings/ai/assign", data={"transcribe": mid, "describe": "default"})


def run_all_jobs():
    ran = 0
    while (job := db.claim_job()):
        pipeline.run_job(job)
        ran += 1
    return ran


def say(monkeypatch, words: dict | None = None):
    """A fake speech-to-text: the answer depends on which track the audio comes from (looked up by call order)."""
    calls = []
    script = iter(words or [])
    monkeypatch.setattr(providers, "transcribe", lambda cfg, audio: calls.append(audio.name) or next(script, f"words {len(calls)}"))
    return calls


@pytest.fixture()
def album(client, mp3s):
    upload(client, [mp3s["one"], mp3s["two"], mp3s["three"]], title="Talk Show")
    aid = album_id(client)
    with db.tx() as c:
        return aid, albums.tracks_of(c, aid)


def jobs(aid=None):
    with db.tx() as c:
        return [dict(r) for r in c.execute("SELECT * FROM jobs WHERE type='transcribe_track' ORDER BY id")]


def test_nothing_is_queued_without_a_transcription_model(client, mp3s):
    upload(client, [mp3s["one"], mp3s["two"]])
    assert jobs() == []


def test_a_new_album_queues_one_job_per_track(client, mp3s):
    enable_transcription(client)
    upload(client, [mp3s["one"], mp3s["two"], mp3s["three"]], title="Talk Show")
    aid = album_id(client)
    with db.tx() as c:
        tracks = albums.tracks_of(c, aid)
    queued = jobs()
    assert [json.loads(j["payload"])["track_id"] for j in queued] == [t["id"] for t in tracks] and {j["item_id"] for j in queued} == {aid}
    assert all(j["status"] == "queued" for j in queued)


def test_every_track_gets_its_own_transcript(client, album, monkeypatch):
    aid, tracks = album
    enable_transcription(client)
    client.post(f"/albums/{aid}/transcribe")
    say(monkeypatch, ["the first speech about dragons", "second track mentions the treasurer", "and a third about cheese"])
    assert run_all_jobs() == 3
    with db.tx() as c:
        rows = albums.tracks_of(c, aid)
    assert [r["transcript"] for r in rows] == ["the first speech about dragons", "second track mentions the treasurer", "and a third about cheese"]
    assert all(r["transcribed_at"] for r in rows)
    with db.tx() as c:
        assert albums.transcription_state(c, aid) == {"total": 3, "done": 3, "waiting": 0, "failed": 0}


def test_a_long_track_is_cut_into_pieces_and_put_back_together(client, tmp_path, monkeypatch):
    long_track = make_audio(tmp_path / "long.mp3", "libmp3lame", seconds=25)
    upload(client, [long_track], title="Long")
    aid = album_id(client)
    enable_transcription(client)
    client.post(f"/albums/{aid}/transcribe")
    monkeypatch.setattr(pipeline, "_chunk_seconds", lambda cfg: 10)
    calls = say(monkeypatch)
    run_all_jobs()
    assert len(calls) == 3                                                  # 25 s in pieces of 10 s
    with db.tx() as c:
        assert albums.tracks_of(c, aid)[0]["transcript"] == "words 1 words 2 words 3"
    assert pipeline._chunk_seconds.__name__ == "<lambda>"
    monkeypatch.undo()
    class Cfg: timeout = 300                                                # the real rule: well inside the model's timeout
    assert pipeline._chunk_seconds(Cfg) == 150
    Cfg.timeout = 20
    assert pipeline._chunk_seconds(Cfg) == 60
    Cfg.timeout = 9999
    assert pipeline._chunk_seconds(Cfg) == 300


def test_what_is_said_makes_the_album_searchable_and_shows_where(client, album, monkeypatch):
    aid, tracks = album
    enable_transcription(client)
    client.post(f"/albums/{aid}/transcribe")
    say(monkeypatch, ["welcome everybody", "then the treasurer <script>alert(1)</script> explains the Bermuda-Dreieck problem", "goodbye"])
    run_all_jobs()
    home = client.get("/", params={"q": "treasurer"}).text
    assert f'href="/items/{aid}?q=treasurer"' in home                                    # the album is found by words nobody typed anywhere
    assert f"<b>{tracks[1]['title'].replace(chr(39), '&#39;')}</b>" in home and "<mark>treasurer</mark>" in home               # with the track and the words around it
    assert "<script>alert(1)</script>" not in home and "&lt;script&gt;" in home and "\x02" not in home and "\x03" not in home
    assert f'href="/items/{aid}' in client.get("/", params={"q": "welcom"}).text                                       # prefix search works inside transcripts
    assert 'class="hit"' not in client.get("/", params={"q": "talk show"}).text                                         # a title match needs no snippet of speech
    page = client.get(f"/items/{aid}", params={"q": "treasurer"}).text
    assert page.count('<li id="t') == 3 and page.count('class="match"') == 1 and f'id="t{tracks[1]["id"]}" data-track class="match"' in page          # the matching track is marked
    assert f'class="play share hit" data-transcript="{tracks[1]["id"]}"' in page and 'data-q="treasurer"' in page                                   # its transcript button too
    assert page.count("data-transcript=") == 3 and "<details" not in page.split('id="tracklist"')[1].split("</ol>")[0]


def test_the_transcript_button_opens_a_popup_with_the_text(client, album, monkeypatch):
    aid, tracks = album
    enable_transcription(client)
    client.post(f"/albums/{aid}/transcribe")
    say(monkeypatch, ["Das erste Wort", "so the Treasurer said <b>hello</b> & left", ""])
    run_all_jobs()
    page = client.get(f"/items/{aid}").text
    assert 'id="transcript-dialog"' in page and "/static/transcript.js" in page and 'data-error="Could not load the transcript"' in page
    assert all(f'data-transcript="{t["id"]}"' in page for t in tracks)                         # every transcribed track has the button, even an empty one
    assert "Das erste Wort" not in page                                                         # the text is fetched when asked for, not carried by the page
    r = client.get(f"/albums/{aid}/track/{tracks[1]['id']}/transcript", params={"q": "treasurer hel"})
    d = r.json()
    assert r.status_code == 200 and d["title"] == tracks[1]["title"] and d["text"] == "so the Treasurer said <b>hello</b> & left" and d["done"] is True
    assert d["html"] == "so the <mark>Treasurer</mark> said &lt;b&gt;<mark>hello</mark>&lt;/b&gt; &amp; left"            # escaped, with the searched words marked
    plain = client.get(f"/albums/{aid}/track/{tracks[0]['id']}/transcript").json()
    assert plain["html"] == "Das erste Wort" and "<mark>" not in plain["html"]
    assert client.get(f"/albums/{aid}/track/{tracks[2]['id']}/transcript").json() == {"title": tracks[2]["title"], "text": "", "html": "", "done": True}
    assert client.get(f"/albums/{aid}/track/999999/transcript").status_code == 404 and client.get("/albums/99999/track/1/transcript").status_code == 404
    assert anon_client().get(f"/albums/{aid}/track/{tracks[0]['id']}/transcript").status_code in (303, 401)           # transcripts are not public
    weird = client.get(f"/albums/{aid}/track/{tracks[0]['id']}/transcript", params={"q": "(((  \\ [a-  *"})
    assert weird.status_code == 200                                                              # odd search text cannot break the highlighting


def test_a_track_not_transcribed_yet_has_no_button(client, album):
    aid, _ = album
    page = client.get(f"/items/{aid}").text
    assert "data-transcript=" not in page.split('id="tracklist"')[1].split("</ol>")[0]


def test_the_public_page_never_shows_transcripts(client, album, monkeypatch):
    aid, tracks = album
    enable_transcription(client)
    client.post(f"/albums/{aid}/transcribe")
    say(monkeypatch, ["private words", "more private words", "and more"])
    run_all_jobs()
    client.post(f"/items/{aid}/shares", data={"preset": "never", "next": f"/items/{aid}"})
    with db.tx() as c:
        token = c.execute("SELECT token FROM shares").fetchone()[0]
    page = anon_client().get(f"/s/{token}")
    assert page.status_code == 200 and "private words" not in page.text and "data-transcript" not in page.text and "transcript" not in page.text.lower().replace("transcribe", "")
    assert anon_client().get(f"/s/{token}/track/{tracks[0]['id']}/transcript").status_code == 404


def test_the_status_and_the_buttons_on_the_album_page(client, album, monkeypatch):
    aid, tracks = album
    from conftest import pause_workers
    pause_workers(monkeypatch)                                                              # the app's own workers must not take the queued tracks under the test
    assert "transcribed" not in client.get(f"/items/{aid}").text                            # nothing is set up: no noise
    enable_transcription(client)
    page = client.get(f"/items/{aid}").text
    assert "0 of 3 tracks transcribed" in page and "Transcribe tracks" in page and "Transcribe all again" not in page
    r = client.post(f"/albums/{aid}/transcribe")
    assert "Transcription queued for 3 tracks" in r.text and "3 waiting" in r.text
    assert "Nothing to transcribe" in client.post(f"/albums/{aid}/transcribe").text          # already waiting: no duplicates
    assert len(jobs()) == 3
    say(monkeypatch)
    job = db.claim_job()
    pipeline.run_job(job)                                                                     # one track done
    page = client.get(f"/items/{aid}").text
    assert "1 of 3 tracks transcribed" in page and "2 waiting" in page and "Transcribe all again" in page
    run_all_jobs()
    page = client.get(f"/items/{aid}").text
    assert "3 of 3 tracks transcribed" in page and "Transcribe tracks" not in page and "waiting" not in page
    assert "Nothing to transcribe" in client.post(f"/albums/{aid}/transcribe").text          # everything is done
    again = client.post(f"/albums/{aid}/transcribe", data={"redo": "1"})
    assert "Transcription queued for 3 tracks" in again.text and len([j for j in jobs() if j["status"] == "queued"]) == 3
    one = client.get(f"/items/{aid}").text
    assert "3 of 3 tracks transcribed" in one                                                 # the old transcripts stay until the new ones replace them


def test_transcribing_needs_a_model_an_album_and_a_login(client, anon, album):
    aid, _ = album
    r = client.post(f"/albums/{aid}/transcribe")
    assert "No transcription model is set up" in r.text and jobs() == []
    enable_transcription(client)
    from test_share import make_item
    assert client.post(f"/albums/{make_item(client)}/transcribe").status_code == 404 and client.post("/albums/99999/transcribe").status_code == 404
    assert anon.post(f"/albums/{aid}/transcribe").status_code in (303, 401)


def test_the_bulk_button_in_settings_includes_album_tracks(client, album):
    aid, _ = album
    enable_transcription(client)
    r = client.post("/settings/ai/reprocess")
    assert "Queued AI processing for 1 item" in r.text and len(jobs()) == 3
    assert "Nothing to queue" in client.post("/settings/ai/reprocess").text


def test_the_jobs_page_names_the_track(client, album):
    aid, tracks = album
    enable_transcription(client)
    client.post(f"/albums/{aid}/transcribe")
    page = client.get("/jobs").text
    assert "Talk Show · " + tracks[0]["title"].replace("'", "&#39;") in page and "transcribe_track" not in page


def test_renaming_a_track_updates_the_track_search(client, album):
    aid, tracks = album
    client.post(f"/albums/{aid}/tracks", data={f"title_{tracks[0]['id']}": "Unmistakable Zeppelin"})
    home = client.get("/", params={"q": "zeppelin"}).text
    assert 'class="hit"' in home and "<mark>Zeppelin</mark>" in home


def test_deleting_the_album_removes_its_transcripts_and_jobs(client, album, monkeypatch):
    aid, _ = album
    enable_transcription(client)
    client.post(f"/albums/{aid}/transcribe")
    say(monkeypatch)
    pipeline.run_job(db.claim_job())
    client.post(f"/items/{aid}/delete")
    with db.tx() as c:
        assert c.execute("SELECT COUNT(*) FROM tracks_fts").fetchone()[0] == 0 and c.execute("SELECT COUNT(*) FROM jobs WHERE type='transcribe_track'").fetchone()[0] == 0
    assert 'class="hit"' not in client.get("/", params={"q": "words"}).text


def test_a_track_that_vanished_is_not_an_error(client, album, monkeypatch):
    aid, tracks = album
    enable_transcription(client)
    client.post(f"/albums/{aid}/transcribe")
    calls = say(monkeypatch)
    with db.tx() as c:
        c.execute("DELETE FROM tracks WHERE id=?", (tracks[0]["id"],))
    run_all_jobs()
    assert len(calls) == 2
    with db.tx() as c:
        assert c.execute("SELECT COUNT(*) FROM jobs WHERE status='failed'").fetchone()[0] == 0


def test_a_failing_model_fails_the_job_and_retry_works(client, album, monkeypatch):
    aid, _ = album
    enable_transcription(client)
    client.post(f"/albums/{aid}/transcribe")
    monkeypatch.setattr(providers, "transcribe", lambda cfg, audio: (_ for _ in ()).throw(providers.ProviderError("server on fire")))
    job = db.claim_job()
    pipeline.run_job(job)
    with db.tx() as c:
        row = c.execute("SELECT status, error FROM jobs WHERE id=?", (job["id"],)).fetchone()
    assert row["status"] == "queued" and "server on fire" in row["error"]                  # it will be tried again by itself
    with db.tx() as c:
        assert albums.transcription_state(c, aid)["done"] == 0


def test_an_empty_answer_still_counts_as_done(client, tmp_path, monkeypatch):
    upload(client, [make_audio(tmp_path / "jingle.mp3", "libmp3lame", seconds=2)], title="Instrumental")
    aid = album_id(client)
    enable_transcription(client)
    client.post(f"/albums/{aid}/transcribe")
    monkeypatch.setattr(providers, "transcribe", lambda cfg, audio: "")
    run_all_jobs()
    with db.tx() as c:
        assert albums.tracks_of(c, aid)[0]["transcribed_at"] and albums.transcription_state(c, aid)["done"] == 1
    assert "1 of 1 track transcribed" in client.get(f"/items/{aid}").text


# ---------------------------------------------------------------- songs, interludes

def test_a_line_written_again_and_again_is_kept_once():
    assert providers._unloop("Hello there. you know. you know. you know. you know. you know.") == "Hello there. you know."
    assert providers._unloop("no no no, it was 1000000 and I I said so so") == "no no no, it was 1000000 and I I said so so"


def test_a_piece_taken_for_the_wrong_language_is_done_again_in_that_of_the_recording(monkeypatch):
    def said(text, lang):
        s = providers.Said(text)
        s.language = lang
        return s

    seen = []

    def fake(cfg, audio):
        seen.append((audio, cfg.language))
        if audio == "intro" and not cfg.language:
            return said("xx", "ja")
        return said(f"{audio} in words that are long enough", "de")

    monkeypatch.setattr(providers, "transcribe", fake)
    cfg = providers.Provider(type="openai", model="m")
    out = providers.transcribe_parts(cfg, ["intro", "verse", "chorus"])
    assert out.startswith("intro in words") and seen[-1] == ("intro", "de") and len(seen) == 4
    seen.clear()
    monkeypatch.setattr(providers, "transcribe", lambda c, a: seen.append(a) or said(f"{a} a whole passage of its own", "fr" if a == "quote" else "de"))
    assert "quote a whole" in providers.transcribe_parts(cfg, ["quote", "verse", "chorus"]) and len(seen) == 3   # really another language
    monkeypatch.setattr(providers, "transcribe", fake)
    seen.clear()
    providers.transcribe_parts(cfg.model_copy(update={"language": "en"}), ["intro", "verse"])      # a chosen language is never overruled
    assert len(seen) == 2


def test_a_server_without_verbose_json_is_asked_for_plain_json(monkeypatch, tmp_path):
    asked = []

    class Answer:
        def __init__(self, code):
            self.status_code = code

        def json(self):
            return {"text": "plain words"}

    def post(url, **kw):
        asked.append(kw["data"]["response_format"])
        return Answer(400 if len(asked) == 1 else 200)

    monkeypatch.setattr(providers.httpx, "post", post)
    (tmp_path / "a.mp3").write_bytes(b"x")
    cfg = providers.Provider(type="openai", base_url="http://whisper/v1", model="m")
    assert providers.transcribe(cfg, tmp_path / "a.mp3") == "plain words" and asked == ["verbose_json", "json"]
