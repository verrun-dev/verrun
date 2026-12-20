# Local task models

Verrun can run roles against a local server with an OpenAI-compatible model catalog,
chat completions, function tools and structured JSON output. Use a server you control
that serves installed weights locally. Disable cloud fallback and forwarding in the
server before use. Verrun can check where it connects. It cannot verify what a
different process does with a prompt, source text or an inference request.

## Enable one role

Start the server separately. In this checkout's ignored `.verrun/verrun.local.toml`,
add the following sections, replacing both model IDs with an exact identifier from
the server's catalog. Edit an existing role section in place if one exists.

```toml
[providers.local]
endpoint = "http://127.0.0.1:11434/v1"
authentication = "local-loopback"
permissions = "read-only"
default_model = "coder:7b"

[roles.refiner]
provider = "local"
model = "coder:7b"
```

Remove any `effort` entry for that personal role. Run `verrun doctor --auth` to
check availability and `verrun models` to see each assignment. The local probe
uses `GET /v1/models` without inference. Other assigned providers retain their
usual sign-in, subscription checks and consent requirements.

## Choose local models for every role

With the provider configured above, run `verrun setup --provider local`. Review
the proposed role changes and the switch to independent sessions on one provider
before saving. This mode needs no cloud subscription. For cross-provider review,
keep writers and reviewers on distinct providers instead. Existing approvals may
need renewal after changing the pipeline's independence setting.

`verrun suggest` uses the refiner. Task roles use the same approval, call budget,
snapshot, review and verification rules as the official clients. Optional document
drafting during `init` still uses its separate subscription CLI selection.

## Connection and evidence limits

- Use HTTP with an explicit port on `127.0.0.1`, `[::1]` or `localhost`.
  Verrun connects to a numeric address, pins `localhost` to IPv4 loopback,
  ignores proxies, follows no redirects and sends no authentication headers.
  Shared settings cannot enable the endpoint. Verrun masks recognized credential
  patterns in prompts and tool results. Keep secrets outside the workspace.
- Each role invocation begins a new conversation and counts as one agent call.
  It may perform up to eight read-only tools and nine `POST /v1/chat/completions`
  requests under the same timeout. Request and tool counts are recorded in
  `result.json` under `usage`. Token totals require counts from every response.
- The tools list snapshot paths, read up to 64 KiB per file, and search for
  literal text. A listing or search inspects at most 2,048 files, a search at
  most 4 MiB. Reads are restricted to regular files. Absolute paths, traversal,
  symbolic and hard links, special files and writes are refused.
- Each HTTP request and reply is bounded to 2 MiB. A missing or different model,
  malformed reply or schema mismatch stops the stage. The engine then checks
  task binding, file scope and review evidence on any accepted answer.
