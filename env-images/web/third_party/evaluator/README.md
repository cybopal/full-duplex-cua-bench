# Browser image: Chromium, Playwright MCP and their packages

| | |
| --- | --- |
| Distributed as | `DUPLEXCUA_IMAGE_BROWSER` in `ENV_PACKAGE.json` |
| Upstream | `python:3.12-slim`, `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`, with Debian Chromium 156.0.8078.149-1~deb13u1, Node.js 22.23.2 and @playwright/mcp 0.0.82 |
| License | One per package: [notices.csv](notices.csv) gives the path of every indexed notice inside the image |
| Source | Debian source package names and versions in `notices.csv`. In `browser-sources.tar`: Debian packages, Chromium included, in `debian/`; CPython, Node.js and the Python packages in `runtime/`; the Playwright packages in `npm/` and `runtime/playwright-*.tgz`. [SOURCES.md](../SOURCES.md) shows how to find a package |
| Changes | Packages are installed as published; npm and Corepack are left out. Added: the project's browser entrypoint |

[notices.csv](notices.csv) lists 270 installed Debian packages, 60 Python distributions, the Silero VAD ONNX asset,
three JavaScript packages, CPython and Node.js. Each row gives the resolved path inside the image and the SHA-256 of
that notice. Some packages share documentation.

The image runs playwright-mcp with Node.js 22.23.2. Playwright for Python also ships its own driver and Node.js 22.18.0
in its Python package; those license files are indexed under the Python distribution. Both Playwright distributions
have a `ThirdPartyNotices.txt`.

The index uses installed package metadata and notice filenames, and covers the final filesystem of the image. It does
not itemize libraries, codecs and fonts bundled inside a package. NumPy bundles two GCC runtime libraries under
GPL-3.0-or-later with the GCC Runtime Library Exception and LGPL-2.1-or-later; their source is listed in
[SOURCES.md](../SOURCES.md#compiled-by-the-upstream-projects-source-in-bundled).

## Verify the index

From this directory in the [source repository](https://github.com/cybopal/full-duplex-cua-bench), set IMAGE to the local
image listed under DUPLEXCUA_IMAGE_BROWSER in `ENV_PACKAGE.json`:

```bash
set -e
out=$(mktemp -d)
docker run --rm -i --pull=never --network=none --read-only --cap-drop=ALL \
  --security-opt=no-new-privileges --user="$(id -u):$(id -g)" \
  --entrypoint python "$IMAGE" -IB - < index.py > "$out/notices.csv"
cmp notices.csv "$out/notices.csv"
```

## Contact

Questions about licenses, notices or source: [lab@cybopal.com](mailto:lab@cybopal.com).
