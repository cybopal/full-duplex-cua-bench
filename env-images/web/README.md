# Web environment images

Source of what the benchmark adds to the application images of the Web suite, and the tool that builds the
environment package. How to use the package: [`docs/environments/web.md`](../../docs/environments/web.md).

| path | content |
|---|---|
| `ENV_API.md` | the interface between the images and `duplexcua` |
| `service/` | the environment service: `service.py` and one hook per image that needs its own steps |
| `browser/serve.py` | entrypoint of the browser image: Chromium and the browser-tool server |
| `compose/<app>/docker-compose.yml` | the containers of each application |
| `images.json` | which hook and settings each image gets |
| `provision/travel/` | recipe that installs QloApps on the user's host |
| `THIRD_PARTY_NOTICES.md`, `third_party/` | license notices of the software in the images; the build copies them into the package |
| `build.py` | builds the package |

## Build

```bash
python3 env-images/web/build.py --from OLD_BUNDLE --out PACKAGE
python3 env-images/web/build.py --digest      # content hash of service/ and browser/
```

`OLD_BUNDLE` is a directory with the seeded application images' lock file (`BROWSER_IMAGES.json`); the images
must be loaded in the local Docker daemon. Every new image is derived from the image pinned there by digest. The
build adds the service, its settings and labels, and never touches the application or its data. Needs Docker with
BuildKit and Python 3.10+.

The service digest goes into every image, the lock file and every trial's `meta.json`. Any change below
`service/` or `browser/` changes it, and `duplexcua` refuses images whose digest is not the one in the package's
lock file: build the whole package again.

The recipes for the seeded application images themselves are not part of this directory.
