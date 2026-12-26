# Local HTTP API

Start [Matchering Web](README.md#run-locally) with uvx or Docker. The WebAssembly edition runs entirely in the tab and has no HTTP API.

## Master one mix

Run these commands in the same Bash session with curl and Python 3. Use a fresh directory containing `mix.wav` and `reference.wav`. Keep the session cookie private. Use the cookie returned by the server. Its name includes the port unless you use the default port (8360). Stop if a command fails.

```sh
api=http://127.0.0.1:8360/api/v1
marker="X-Matchering: 1"
curl -fsS -X POST -H "$marker" -c cookies.txt -o /dev/null "$api/session"

upload() {
  curl -fsS -b cookies.txt -H "$marker" -F "file=@$1" "$api/files" |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["file_id"])'
}

mix=$(upload mix.wav)
ref=$(upload reference.wav)
curl -fsS -b cookies.txt -H "$marker" -H "Idempotency-Key: take-1" \
  -H "Content-Type: application/json" \
  -d "{\"target_ids\":[\"$mix\"],\"reference_ids\":[\"$ref\"]}" "$api/jobs"
```

Copy the returned `job_id` into the next command. Check the job about once a second.

```sh
curl -fsS -b cookies.txt "$api/jobs/JOB_ID"
```

When a mix is ready, its entry in `items` has `wav16` and `wav24` paths. Append the path to the server address, keeping the cookie. For example, replace the path below with the value of `wav24`.

```sh
curl -fsS -b cookies.txt "http://127.0.0.1:8360/api/v1/jobs/JOB_ID/files/FILE_ID" -o master.wav
```

Use a new `Idempotency-Key` for each job. To retry a lost response, send the same request with the same key. Delete `cookies.txt` when you're done.

## Albums and profiles

Upload one file per request. Put the mix IDs in `target_ids`, in order, and all reference IDs in `reference_ids`. Alternatively, upload a `.mgprofile` and send its ID as `profile_id` instead of `reference_ids`. A saved profile keeps its original weights.

A single mix can fail while others finish. Check each item's `state` and download completed mixes as they become available. For multiple mixes, look for `zip` when the job ends. The individual WAVs remain available if the archive fails.

Import [the running server's OpenAPI schema](http://127.0.0.1:8360/openapi.json) into Postman for all operations, settings, responses and examples.

## Limits and temporary files

Set these environment variables before starting Local. Size settings ending in `_MB` use MiB.

| Variable | Default | Applies to |
|---|---:|---|
| `MGW_MAX_UPLOAD_MB` | 256 | Each file |
| `MGW_MAX_LENGTH_SEC` | 900 | Each track, up to 15 minutes |
| `MGW_MAX_FILES` | 40 | Mixes and references together, or mixes and one profile. Minimum 2 |
| `MGW_MAX_TOTAL_MB` | 8192 | Uploads in a job |
| `MGW_MAX_DECODED_MB` | 2048 | Decoded audio per track |
| `MGW_MAX_DECODED_TOTAL_MB` | 16384 | Decoded audio in a job |
| `MGW_DISK_RESERVE_MB` | 64 | Disk space to leave free |
| `MGW_TTL_MIN` | 60 | Upload reuse and result downloads |

With uvx, each run creates a `matchering-web-*` folder in your system's temporary directory. Set `MGW_DATA_DIR` to choose another location, for example a drive with more free space. Ctrl+C removes the run folder. A crash or forced shutdown can leave audio files there.

By default a profile can hold up to 39 references and occupy up to 5 MiB. Starting a job renews its uploads for another hour. An active job keeps its inputs even if the reuse period ends. The download period starts when the job finishes. Check `expires_at` (UTC) and save your results before stopping the server.

## Errors

- **400**. Check the host and multipart form.
- **403**. Check the session cookie, origin and `X-Matchering: 1` header on POST requests.
- **404**. The file or job is unknown, expired or belongs to another session.
- **409**. Check for a reused job key with different inputs or settings.
- **413**. The upload is too large. The response can be plain text.
- **422**. Check the file, request fields and limits. Look for `code` and `message` or a validation `detail`.
- **507**. Free disk space on the server and try again.
