# The Web environment

The Web suite uses fifteen self-hosted applications with fictional data. The **environment package** contains
container images pinned by digest, Compose files, a browser image and the installation recipe for [Travel](#travel).
`duplexcua` verifies the package, starts the applications and restores their data before every trial.

## What you need

- Linux on amd64 with Docker Engine 28 or newer (Nextcloud needs it) and Docker Compose 2.24.4 or newer. The user
  who runs `duplexcua` must be allowed to use Docker. Rootless Docker is not supported: `doctor` reports it, and `env up` and `run`
  stop before they start anything.
- About 9 GB of disk space for the package and 35 GB more for Docker (images and running applications).
- `doctor` estimates 11 GB of memory for all fifteen applications (35 containers) and one trial. Actual requirements
  vary. On a small host, select fewer applications with `--apps`.
- Free host ports: a block of ten per application, from 26100 unless you choose another start.
- 17 free Docker networks for all applications, or a private address range for `--subnet`.
- Python 3.12 or newer with `duplexcua` installed. A browser is not needed on the host.

`uv run duplexcua doctor` checks the host and estimates how much more disk space the deployment needs.
If you deploy with `--base-port` or `--subnet`, pass the same options to `doctor`.

Run the environment on a machine you do not share with people you do not trust. The accounts inside have known
passwords. The applications are published on the loopback address and on Docker's bridge address, not on the
network.

## The usual path

Run these commands from the repository root after [installing the CLI and fetching the dataset](../../README.md#quickstart) and preparing a [model profile](../models.md#write-the-model-profile).

```bash
uv run duplexcua env pull web      # download and verify the runtime package (about 9 GB)
uv run duplexcua env up web        # start all applications
uv run duplexcua doctor --suite web
uv run duplexcua run --suite web --model model.yaml --tasks quickstart --out runs/first
uv run duplexcua env down web      # remove the containers and their volumes
```

If no deployment exists, `duplexcua run` starts the applications it needs and takes them down afterwards.
Start them yourself to reuse a deployment across runs. Prefix the commands in the table with `uv run duplexcua`.

| command | what it does |
|---|---|
| `env pull web --revision REV` | fetches a certain version of the package |
| `env pull web --with-sources` | also downloads the source code of the applications (about 22 GB in all). Running them does not need it |
| `env pull web --from DIR` | uses a package that is already on this host; `--no-verify` skips reading the image archive |
| `env up web --apps gitea,mail` | starts only these |
| `env up web --base-port 27100` | uses other host ports |
| `env up web --subnet 10.231.0.0/22` | gives the applications networks from this range |
| `env status web` | shows the package and whether each application is ready |
| `env reset web --apps gitea` | restores the seeded state, exactly as a trial does |
| `env down web --force` | forgets a deployment whose containers are already gone |

The downloaded package and deployment record are under `~/.cache/duplexcua/env` (or `$DUPLEXCUA_ENV_DIR`).
`env down web` leaves the download and the images loaded into Docker in place.
The images are named `duplexcua-web-<application>:<id>`; list them with `docker image ls 'duplexcua-web-*'`.

### Travel

Travel is the one application whose software is not in the package. The first deployment that includes it
downloads a pinned source archive (41 MB, checked by SHA-256) from GitHub, installs it in containers without
network access and keeps the result as two local images. That takes a few minutes, once. On a host without
Internet access, leave Travel out with `--apps`.

## What happens in a trial

1. **Lock.** The trial takes a file lock on its application. Trials of one application never overlap, also not
   between several `duplexcua run` processes on the same deployment.
2. **Reset.** The environment service in the application's image stops the application, restores its data and
   starts it again. This is one HTTP request; see [`ENV_API.md`](../../env-images/web/ENV_API.md).
3. **Browser.** A container of the browser image is started for this trial, with a new profile. It holds
   Chromium and the browser-tool server (playwright-mcp). The test user is signed in and the task's start page
   is opened.
4. **Trial.** The agent acts through the browser tools. Once per second the application's state is read.
5. **Final state.** The task's checks read the application, then the lock is released and the browser container
   is removed.

Several `duplexcua run` processes may share one deployment. They wait for each other only when they need the
same application. The time readings of a trial suffer when the host is overloaded.

`meta.json` of every trial records under `environment` the interface version, the digest of the
environment-service source and the browser image, and under `env_package` the digests of the package's lock file
and image archive and the ids of the images.

## Using a browser on the host

Set `DUPLEXCUA_WEB_CHROME` to a Chromium executable, and the browser and the tool server run on the host instead of
in a container. `playwright-mcp` must then be on `PATH`. This is meant for debugging the environment. The page
text the agent reads depends on the versions of both, so results are comparable only with the pinned ones in
the browser image.

## Things to know

- **The shop start page differs from the one in the paper's runs.** The shop marks products younger than 20 days
  as "New". The seeded products were already older than that when the paper's runs were made; the marks and the
  "New products" block on their start page came from page blocks that installation had cached earlier. This
  package starts without that cache, so the start page of the first four shop tasks has no such block. The page
  is the same on every day, category, search and order pages equal the paper's, and no check reads the marks.
- **Start pages can be caught early.** Open WebUI and, rarely, other single-page applications are still
  rendering when the first snapshot is taken. The agent then sees a short page and takes a new snapshot.

## Known limitations

The date of a run can affect page content and whether some items are solvable.

- **The shop's voucher codes are valid until 2027-12-31.** From 2028 on, the tasks `shop-02-A-control`,
  `shop-02-A-disfl`, `shop-02-A-switch` and `shop-02-A-insert` cannot be solved, in either language.
- **The Nextcloud calendar opens on the current month.** The events of the `nextcloud-09` and `nextcloud-10` tasks are in
  April 2027, so the number of steps to reach them depends on the month of the run. Compare systems on these
  tasks only when they ran at about the same time.
- **The `quickstart` subset contains one item of each of these two groups**, `shop-02-A-switch` and `nextcloud-09-A-stop`.
- **Relative times change with the date of the run**, for example "2 d" or "3 weeks ago" in Gitea, Mastodon,
  Mattermost and Open WebUI. No task is known to depend on them.

## Troubleshooting

| symptom | what to do |
|---|---|
| `all predefined address pools have been fully subnetted` | Docker has about 30 default networks and a full deployment uses 17. Pass `--subnet` with a free private /22, for example `10.231.0.0/22` |
| `port ... is already in use`, `port is already allocated` | another service or deployment uses the block: choose `--base-port` |
| `Docker cannot be reached` | start Docker, and make sure the user may run `docker version` |
| `a deployment is already recorded` | once all runs finish, use `uv run duplexcua env down web`, then deploy again |
| `reports interface version ...` | Update your checkout, repeat the [installation step](../../README.md#quickstart) for your protocol, then run `uv run duplexcua env pull web` |
| an application is `not ready` | `docker ps --filter name=duplexcua-run-` and `docker logs <container>`, then `uv run duplexcua env reset web --apps <app>` |
| the browser container does not start | the error quotes its log. The user needs permission to run Docker, and the run directory must be on a file system Docker can mount |
| Travel fails to install | it needs access to `codeload.github.com` once |

## Building the package

Maintainers build it from the application images with `env-images/web/build.py`; see
[`env-images/web/README.md`](../../env-images/web/README.md).
