# Environment service interface, version 1 (env-api v1)

Every application of the Web environment package has a small service inside its image. The benchmark uses it to
put the application back into its seeded state before a trial and to read state that only the container can
reach. The trial process never runs a command inside a container.

The service belongs to the image. Its source is `env-images/web/service/`; `duplexcua` contains only a client
(`duplexcua/envs/web/provider.py`). The two agree on the interface version below, and a client refuses an image
with a version it does not know.

## Transport

HTTP on port 8877 inside the container. The compose files publish it on the loopback address, two above the
application's port. Request and response bodies are JSON unless a route says otherwise.

- **Version.** Every JSON answer carries `"env_api": "1"`.
- **Authentication.** With `DUPLEXCUA_SERVICE_TOKEN` set in the container, every request must carry the same
  value in the header `X-FDCUA-Token`. Otherwise the answer is `403 {"error": "bad token"}`. `duplexcua env up`
  makes a new token for every deployment.
- **Errors.** `400` bad request body, `403` bad token, `404` unknown path, `500` the operation failed. The body
  is `{"error": "<text>", "env_api": "1"}`. After a `500` from `/reset` the state is undefined: reset again.
- **Concurrency.** The operations below run one at a time inside the service. Who may reset when is the
  client's business: `duplexcua` holds one file lock per application from before the reset until the final state
  of the trial was read.

## Routes

### `GET /status`

```json
{"env_api": "1", "service_digest": "<64 hex>", "ready": true, "running": true,
 "seed": "<text or null>", "hook": "<name or null>", "routes": ["/webui-db"]}
```

| field | meaning |
|---|---|
| `service_digest` | content hash of the service source the image was built from (`build.py --digest`); also the image label `org.duplexcua.service-digest` and `service_sha256` in the package's lock file |
| `ready` | the application's process is alive, its port listens, its ready command exits with status 0 and the hook's own condition holds |
| `running` | the application's process is alive |
| `seed` | identifier of the seed inside the image |
| `hook` | the module with the image's own steps, if it has one |
| `routes` | further `GET` routes of this image |

### `POST /reset`

Body (optional): `{"params": {"<name>": "<text>", ...}}`. Answer: `{"reset_s": 3.2, "outputs": {"<name>": "<text>"}}`.

Stops the application, resets the services of its other containers and waits for them, replaces the data
directories by the seed, starts the application, waits until it is ready, and runs the image's hook. When the
answer arrives the seeded state is in place; the application may still be warming up, so a client polls
`/status` and then the application itself.

Parameters. A service ignores the ones it does not use.

| name | used by | meaning |
|---|---|---|
| `public_url` | all; needed by dining, shop, travel | origin the browser reaches the application at |
| `token_user` | finance | sign-in address of the account an API token is issued for |
| `user_password` | nextcloud | login password of the seeded accounts |

Outputs. They are secrets of the deployment: the client stores them readable by the owner only and logs nothing.

| name | from | meaning |
|---|---|---|
| `api_token` | finance | personal access token of `token_user` |
| `app_passwords` | nextcloud | JSON object, account -> app password |

### `POST /stop`, `POST /restore`, `POST /start`

The steps of a reset one by one, for maintenance. `/restore` is refused (500) while the application runs.

### Database copies

| route | application | content |
|---|---|---|
| `GET /roundcube-db` | mail | the webmail's SQLite database |
| `GET /webui-db` | openwebui | the application's SQLite database |

`application/vnd.sqlite3`: a transactionally consistent copy in rollback-journal mode.

## The browser image

The browser image has no HTTP service. `docker run` takes `--output-dir DIR [-- playwright-mcp arguments]`
(`env-images/web/browser/serve.py`). Once Chromium's DevTools endpoint and the browser-tool server listen on
the loopback address, it prints one line and keeps running until it is stopped:

```json
{"env_api": "1", "cdp_port": 41233, "mcp_port": 37015}
```

The tool server speaks the Model Context Protocol over streamable HTTP at `http://localhost:<mcp_port>/mcp`.

## What needs a new version

A new optional parameter, output, route or status field keeps version 1. Removing or renaming one, a new
parameter a reset cannot do without, or a change of what `ready` or `/reset` promise needs a new version: raise
`ENV_API` in `service/service.py`, `service/hooks/firefly_web.php`, `browser/serve.py` and `build.py`, and
`SUPPORTED_ENV_API` in the client.

Settings of the service (`DUPLEXCUA_SERVICE_*`) are not part of the interface: `service/service.py` documents
them, `images.json` sets them per image.
