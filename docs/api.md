# HTTP API

Drollery has a small JSON API for tools such as a browser extension or a phone app. Everything the web interface does
can be done in the browser; the API is only for programs.

## Keys

Create a key per device under **Settings > API keys** (a key is shown once and stored only as a hash). Send it with every
request:

```
Authorization: Bearer <your key>
```

`GET /api/v1/me` checks a key and returns the user name and the server version. Revoke a key in the same place the moment
you no longer use it.

## Item kinds

Every item has a `kind`: `image`, `gif`, `video` (shown as "Clip"), `audio` (shown as "Sound"), `album` (music album or
audiobook) or `movie`.

## Endpoints

| Method | Path | What it does |
|---|---|---|
| `GET` | `/api/v1/me` | check a key |
| `GET` | `/api/v1/items?q=&kind=&tag=&tag_source=&limit=&offset=` | search / list. Items carry `tags` (yours) and `ai_tags`; `tag_source` is `user` or `ai` |
| `GET` | `/api/v1/items/{id}` | one item, with the `people` on it (each with `picture_url`) |
| `POST` | `/api/v1/items` | upload one file (`multipart`, field `file`); `title`, `description`, `tags` and `people` (ids, comma separated) may come with it and are used when the file is new; answers `{"id","created"}`, plus `"described": true` when such fields came with it |
| `POST` | `/api/v1/albums` | create an album (`multipart`: `files` = audio files and/or ZIPs, optional `cover`, `title`, `artist`, `subtype` = `album`\|`audiobook`, `description`, `tags`, `people`; the answer has `"described": true` when `people` came with a new album) |
| `GET` | `/api/v1/albums/{id}/tracks` | the tracks of an album or audiobook in playing order: `{"artist", "subtype", "tracks": [{"id","position","title","duration","mime","size","url"}]}` |
| `POST` | `/api/v1/ingest` | `{"url": "https://..."}` queues a download; optionally with `title`, `description`, `tags` and `people` (ids), which are applied to the item that arrives (an item that was already in the library keeps its title and description and gains the tags and people). Links to private or local addresses are refused with `422` (see [configuration](configuration.md#fetching-links)) |
| `PATCH` | `/api/v1/items/{id}` | `{"title","description","tags","people"}`; `people` is a list of person ids and sets exactly those people (ids that do not exist are ignored); a field you leave out is not changed |
| `GET` | `/api/v1/tags?q=&limit=` | tags to offer while typing: those containing `q`, or your most used ones without `q`. Each is `{"tag","n"}` with the number of items. At most 50 |
| `GET` | `/api/v1/people?q=&limit=` | people whose alias or real name contains `q`, or the ones on the most items without `q`: `{"id","name","first_name","surname","picture_url"}`. At most 50 |
| `DELETE` | `/api/v1/items/{id}` | delete an item |
| `GET` `POST` | `/api/v1/items/{id}/shares` | list / create share links (each with `track_title` for a track share, `status`, `expires_at`, `views`). Body: `{"expires_in": seconds or null, "label": "", "track_id": album track or omit for the whole album}` |
| `DELETE` | `/api/v1/shares/{id}` | remove a share link |
| `GET` `POST` | `/api/v1/boards` | list the soundboards (`{"boards":[{"id","name","sounds":count}]}`) / create one with `{"name"}` |
| `GET` | `/api/v1/boards/{id}` | one soundboard with its sounds (as items) in their order |
| `PATCH` | `/api/v1/boards/{id}` | `{"name"}` renames; `{"sounds":[item ids]}` says exactly which sounds are on it, in order; add `"expected":[item ids]` (what you changed it from) and it answers 409 instead when the board holds something else by now |
| `DELETE` | `/api/v1/boards/{id}` | delete a soundboard (the sounds stay) |
| `POST` | `/api/v1/items/bulk` | one action for up to 500 items: `{"ids":[..],"action":"tag_add"\|"tag_remove"\|"person_add"\|"person_remove"\|"ai"\|"delete","tags":[..],"people":[person ids],"step":"transcribe"\|"describe"}`; answers `{"done","gone","undo"}` |
| `POST` | `/api/v1/undo/{undo}` | bring back what a bulk delete removed (for one minute) |
| `POST` | `/api/v1/people` | create a person: `{"name","first_name","surname","birthday":"YYYY-MM-DD","gender":"female"\|"male"\|"nonbinary"\|"other","link","picture_url"}` (one of the names is needed; `picture_url` is fetched by the server) |
| `POST` | `/api/v1/people/{id}/picture` | set a person's picture from an uploaded image (multipart field `file`) |
| `GET` `PATCH` | `/api/v1/people/{id}` | read a person with all fields / change any of `name`, `first_name`, `surname`, `birthday`, `gender`, `link` (fields left out stay), `picture_url` (fetched) and `remove_picture: true` |
| `POST` | `/api/v1/movies` | add one video file as a movie: multipart `file`, `title`, `original_title`, `subtype` (`movie`, `parody`, `synchro`), `description`, `tags`, `people`; answers `{"id","created"}`, plus `"described": true` when `people` came with a new movie |
| `GET` `PUT` `DELETE` | `/api/v1/items/{id}/card` | the card image: `GET` says where it comes from (`t`, `x`, `y`, `s` as fractions, `custom`, `duration`); `PUT {"t","x","y","s"}` cuts the square; `DELETE` goes back to automatic |
| `GET` | `/api/v1/items/{id}/frame?t=` | the still the square is cut from: a picture as it is, a video's frame at `t` seconds, an album's cover |
| `POST` | `/api/v1/items/{id}/card/picture` | use an uploaded picture (multipart `file`) as the card image, or as an album's cover |
| `POST` | `/api/v1/items/{id}/trim` | cut a clip or sound down to the part between `start` and `end` (seconds): `{"start","end","replace":false}`; the cut is made in the background (`{"job_id"}`) as a new item that keeps the title plus "(cut)", the description, tags and people; with `replace` the original is deleted when the cut is done and its soundboard entries move to the cut |
| `POST` | `/api/v1/items/{id}/process` | start the AI steps by hand: `{"step":"transcribe"}`, `{"step":"describe"}` (tags and description) or `{}`; answers `{"queued":[..],"busy"}` |
| `GET` `POST` | `/api/v1/items/{id}/lookup` | albums and movies: `GET ?q=` lists matching releases or titles (`ref`, `title`, `by`, `year`, `note`); `POST {"ref","take":[..]}` takes over what is listed (title, details, cover, artist, tracks for albums; title, plot, details, poster for movies) |
| `GET` | `/api/v1/jobs` | the state of the background queue, newest first (`?limit=`, 200 at most). Each job has a `label` (the link or the item's title) and `cancellable`; `can_edit` says whether this key may act on jobs |
| `POST` | `/api/v1/jobs/{id}/retry` | run one failed job again (`409` if it isn't failed). A cancelled job counts as failed |
| `POST` | `/api/v1/jobs/{id}/cancel` | stop a queued job, or a running download, conversion or cut (`409` otherwise) |
| `DELETE` | `/api/v1/jobs/{id}` | remove one failed job from the list (`409` if it isn't failed) |
| `POST` | `/api/v1/jobs/retry-failed`, `/api/v1/jobs/delete-failed` | the same for every failed job; answers `{"retried":n}` or `{"deleted":n}` |
| `GET` | `/media/{id}`, `/thumb/{id}` | the file and its thumbnail. An album has `url: null`; use `/albums/{id}/track/{track}`, `/albums/{id}/cover` and `/albums/{id}/download` |

Titles, tags and descriptions are your own text and are returned exactly as stored; error messages and the API itself
always answer in English.

There is no generated API documentation page: it is switched off so that a stranger who can reach the port cannot read
a list of every endpoint.
