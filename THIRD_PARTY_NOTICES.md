# Third-party notices

This file covers the **code repository**. The Web applications and the browser are not here. They are in the environment package, which carries its own [`THIRD_PARTY_NOTICES.md`](env-images/web/THIRD_PARTY_NOTICES.md) and the license texts in [`third_party/`](env-images/web/third_party).

## Software that is installed, not included

The [installation steps](docs/quickstart.md#2-install) use uv to install dependencies from their own sources. This repository contains no copy of them.

| Package | Used for | License |
| --- | --- | --- |
| aiohttp | connections to models and speech servers | Apache-2.0 and MIT |
| NumPy | audio processing | BSD-3-Clause, with parts under other permissive licenses |
| huggingface_hub | downloads | Apache-2.0 |
| PyYAML | reading profiles | MIT |
| Playwright for Python | control of the browser | Apache-2.0 |
| Model Context Protocol Python SDK | client of the browser tools | MIT |
| ONNX Runtime (extra `cascade`) | running the speech detector | MIT |
| Silero VAD (extra `cascade`) | speech detection | MIT |
| pytest (extra `test`) | tests | MIT |

Their own dependencies have further licenses.

## Applications the code works with

`env-images/web/` holds Compose files, an environment service and a build tool. They are project code under Apache-2.0. They start, reset and read these applications but contain none of them:

Roundcube and docker-mailserver, Gitea, Nextcloud, PrestaShop, Mattermost Team Edition, Moodle, PeerTube, Open WebUI, Apache Answer, Mastodon, Navidrome, WordPress, TastyIgniter, Firefly III, and supporting databases, caches and web servers. Versions, licenses, sources, changes and trademark notes are in the notices of the environment package.

**QloApps**, the Travel application, is in neither place; the package has only empty runtimes for it. The first deployment that includes it downloads a pinned source archive from the project's GitHub repository to your host. It is then installed there under its own terms, which you should read before you pass on the resulting images.

## Figure

`docs/overview.svg` and `docs/overview.pdf` are Figure 1 of the paper. The figure shows interfaces of applications named above. It is not covered by Apache-2.0.

## Marks

All product names and marks belong to their owners. DuplexCUA-Bench is an independent benchmark. No affiliation or endorsement is implied.

Questions about licenses, notices or source: [lab@cybopal.com](mailto:lab@cybopal.com).
