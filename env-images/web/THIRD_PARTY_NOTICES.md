# Third-party notices of the Web environment package

This package contains container images of open-source applications, their supporting services and a browser. Each
component keeps its own license. This file names the components, their licenses, where the texts and sources are, and
what the project changed. Paths are relative to the package directory.

`ENV_PACKAGE.json` pins every image by digest under the variable named below (prefix `DUPLEXCUA_IMAGE_`).
`BUILD.json` names, for each image, the seeded application image it is derived from. Each of those is in turn built on
the upstream image or release listed under [Source](#source). Apart from the changes listed below, the software in the
images is distributed as the upstream image provides it.

[SOURCES.md](third_party/SOURCES.md) gives, for every image, the operating system release, the place of the license
information inside the image, and the source location of the software under copyleft licenses.

## Application images

| Image | Software and version | License | License text and notices |
| --- | --- | --- | --- |
| `MAIL_MAILSERVER` | docker-mailserver 15.1.0 | MIT for the project; 395 Debian packages under their own licenses | [mail](third_party/mail/README.md) |
| `MAIL_ROUNDCUBE` | Roundcube Webmail 1.6.11 | GPL-3.0-or-later | [GPL-3.0](third_party/mail/common-licenses/GPL-3.txt) |
| `GITEA` | Gitea 1.22.6 | MIT | [go](third_party/go/README.md) |
| `NEXTCLOUD` | Nextcloud 34.0.5 with Calendar 6.6.4, Deck 1.18.6 and Tasks 0.18.1 | AGPL-3.0-or-later for the server | [nextcloud](third_party/nextcloud/README.md) |
| `SHOP_WEB` | PrestaShop 8.2.8 | OSL-3.0 (core), AFL-3.0 (modules and classic theme) | [OSL-3.0 and AFL-3.0](third_party/licenses/PrestaShop-OSL-3.0-AFL-3.0.txt) |
| `MATTERMOST` | Mattermost Team Edition 10.11.25, compiled | Mattermost MIT Compiled License | [go](third_party/go/README.md) |
| `MOODLE` | Moodle LMS 5.2.4, packaged by erseco/alpine-moodle | GPL-3.0-or-later; packaging MIT | [GPL-3.0](third_party/mail/common-licenses/GPL-3.txt), [MIT](third_party/licenses/alpine-moodle-MIT.txt) |
| `PEERTUBE` | PeerTube 8.3.2 | AGPL-3.0 | [AGPL-3.0](third_party/nextcloud/COPYING) |
| `OPENWEBUI` | Open WebUI 0.12.4 and model files | Open WebUI License (not an OSI license) | [openwebui](third_party/openwebui/README.md) |
| `ANSWER` | Apache Answer 2.0.3 | Apache-2.0 | [go](third_party/go/README.md) |
| `MASTODON`, `MASTODON_STREAMING` | Mastodon 4.7.3 | AGPL-3.0 | [AGPL-3.0](third_party/nextcloud/COPYING) |
| `NAVIDROME` | Navidrome 0.64.2 | GPL-3.0 | [go](third_party/go/README.md) |
| `NEWS_WEB` | WordPress 7.1.3 with the plugins Favorites 2.3.8 and Zeno Report Comments 2.3.2 | GPL-2.0-or-later | [GPL-2.0](third_party/mail/common-licenses/GPL-2.txt) |
| `DINING` | TastyIgniter 4.4.5; Font Awesome Free 6.5.1 | MIT; icons CC BY 4.0, fonts OFL-1.1, CSS MIT | [TastyIgniter](third_party/licenses/TastyIgniter-MIT.txt); [Font Awesome](third_party/licenses/FontAwesome-LICENSE.txt), [CC BY 4.0](third_party/licenses/CC-BY-4.0.txt) |
| `FINANCE_WEB` | Firefly III 6.7.8 | AGPL-3.0-or-later | [AGPL-3.0](third_party/nextcloud/COPYING) |
| `TRAVEL` | PHP 7.4 and Apache from Ubuntu 20.04, libfaketime 0.9.7 (GPL-2.0). No application | their own licenses | [GPL-2.0](third_party/mail/common-licenses/GPL-2.txt), [PHP](third_party/licenses/PHP-LICENSE.txt); others inside the image |

Supporting services:

| Image | Software | License |
| --- | --- | --- |
| `MASTODON_DB`, `MATTERMOST_DB`, `MOODLE_DB`, `NEXTCLOUD_DB`, `PEERTUBE_DB` | PostgreSQL 16.10 | [PostgreSQL License](third_party/licenses/PostgreSQL-COPYRIGHT.txt) |
| `DINING_DB`, `FINANCE_DB`, `NEWS_DB`, `SHOP_DB`, `TRAVEL_DB` | MariaDB 10.11.19 | [GPL-2.0](third_party/mail/common-licenses/GPL-2.txt) |
| `MASTODON_REDIS`, `NEXTCLOUD_REDIS`, `PEERTUBE_REDIS` | Redis 7.2.17 | [BSD-3-Clause](third_party/redis-7.2.17-COPYING.txt) |
| `MASTODON_PROXY` (also used by Nextcloud) | nginx 1.31.8 | [BSD-2-Clause](third_party/licenses/nginx-LICENSE.txt) |
| `DINING_GEOCODER`, `OPENWEBUI_MOCK` | project scripts (Apache-2.0) on Python 3.12 | [PSF-2.0](third_party/licenses/Python-LICENSE.txt) for Python |

The images also contain the Alpine, Debian or Ubuntu packages, [PHP](third_party/licenses/PHP-LICENSE.txt), Node.js, Ruby
and other libraries of their upstream images, each under its own license. This package indexes such notices for the
mail server, the Go modules and the browser image. For the other images the information is inside the image, at the
places listed in [SOURCES.md](third_party/SOURCES.md#images): Debian- and Ubuntu-based images have a copyright file for
every package; Alpine-based images only record the name of each package's license, and the texts are in the source files.

`NAVIDROME`, `MASTODON`, `PEERTUBE` and `OPENWEBUI` contain FFmpeg, built under GPL-2.0-or-later or GPL-3.0-or-later.

## Travel

**QloApps** 1.6.1, the software of the Travel application, is not in the package. The first deployment that includes
Travel downloads revision `950b37ed1c044f2252149aa09ca7f9adeb97991e` from the
[project's repository](https://github.com/Qloapps/QloApps/tree/950b37ed1c044f2252149aa09ca7f9adeb97991e), checks its
SHA-256 (`provision/travel/recipe.json`) and installs it on your host. Its core and modules have their own terms. The
license files of 21 of its modules restrict copying and redistribution, so read them before you pass on the resulting
images or their data.

## Browser image

| Software in `BROWSER` | License |
| --- | --- |
| Debian Chromium 156.0.8078.149-1~deb13u1 and other Debian packages | [index of the package notices](third_party/evaluator/README.md) |
| @playwright/mcp 0.0.82, Playwright for Python 1.55.0 | Apache-2.0 |
| Node.js 22.23.2 and 22.18.0 | MIT and bundled component notices |
| Silero VAD 6.2.3, ONNX Runtime 1.32.0 (not used by the browser) | MIT and bundled component notices |
| FlatBuffers 25.12.19, protobuf 6.33.5 | Apache-2.0, BSD-3-Clause |

## Changes made by the project

Every application gets configuration for an isolated host and synthetic data and accounts. Most images also get Python
and the environment service under `/opt/duplexcua/`. Further differences from the upstream releases:

| Software | Difference |
| --- | --- |
| Apache Answer, Gitea, Navidrome | None; the executables match the upstream images |
| Mattermost | Other base image; prepackaged plugins left out; the executable matches the upstream image |
| Moodle | Original v5.2.4 core files restored where the upstream packaging had added SQLite support |
| Nextcloud | Three apps added, web updater restored, web upgrade restriction removed; see its notice |
| docker-mailserver | Test certificate and key removed, layers merged |
| Roundcube | Settings files only |
| WordPress | Two plugins added, as published on wordpress.org |
| TastyIgniter | Installed from the release archive on a PHP image. A child theme holds edited copies of six views of the MIT-licensed orange theme; Font Awesome is served locally; a PHP file loaded before each request sets the date |
| Firefly III | A PHP file loaded before each request sets the date; a start script creates new keys. The application code is not changed |
| PrestaShop | The files of an installed store replace the original directory; store parameters and keys are created at start. Apart from pictures and generated files, 16 mail templates of two modules differ from the release image. Some upstream test material is left out |
| Mastodon, PeerTube | Some upstream test material is left out |
| Open WebUI | Three download logs removed from the model cache; name, logo and interface branding unchanged |

The project's own additions are licensed under Apache-2.0. Their source, with the build tool, is in
[`env-images/web/`](https://github.com/cybopal/full-duplex-cua-bench/tree/main/env-images/web) of the code repository.

## Source

`browser-sources.tar` is published next to `images.tar`. It contains the source of

- the applications under AGPL, GPL and OSL named above, at the versions in the images,
- every Alpine, Debian and Ubuntu package installed in the images,
- MariaDB, Redis, PostgreSQL, nginx, PHP, Python, Node.js and Ruby,
- the Go modules of the four Go applications,
- the copyleft libraries and apps that the upstream images include as compiled files: FFmpeg and libvips in `MASTODON`,
  the apps bundled with Nextcloud Server, and compiled Node.js and Python packages in `PEERTUBE` and `OPENWEBUI`,

together with the build recipes and package lists. [SOURCES.md](third_party/SOURCES.md) gives the archive path of each.

Keep the source archive, the license texts and these notices with every copy you pass on.

The upstream releases and images, as pinned in the build recipes:

| Software | Upstream release |
| --- | --- |
| Roundcube | `roundcube/roundcubemail:1.6.11-apache@sha256:7191357d2ee2b50e4068571f683a85fec86f5b2f27b764e5850c5799f0ad89df` |
| PrestaShop | `prestashop/prestashop:8.2.8-8.1-apache@sha256:9d179854aa20573de44c03f22a0dad580d898e9b86e1dd5f05ac2eae2c6bb66b` |
| Moodle | `erseco/alpine-moodle:v5.2.4@sha256:442c9661c5cdb882e16a1f2ae85ff316280a7779d18530b93f3e2e4b3e7cd8d5`; [source v5.2.4](https://codeload.github.com/moodle/moodle/tar.gz/v5.2.4), SHA-256 `53b65628c5122f31d967c44b8c250bb0475598b81aa99766fe8dc4bb55762b39` |
| PeerTube | `chocobozzz/peertube:v8.3.2-trixie@sha256:2844c7f04aca674c64096af9f3a154b64ad5b3f24f4c14f76fb6256f37f5f8d2` |
| Mastodon | `tootsuite/mastodon:v4.7.3@sha256:7d82164ff7304362787dd2c301b4e18a5f3a3ed7bf30e421b2693e57c3ccebb9`, `tootsuite/mastodon-streaming:v4.7.3@sha256:770f2e1f734fd0ed69628292638211f909eb87769f73db026c36f484ad3c6bd6` |
| WordPress | `wordpress:7.1.3-php8.3-apache@sha256:8901759bfbb7ebc567dbc44a244c0d96d720d0a67c17bc4f42ec355ddba2e863` |
| TastyIgniter | [release 4.4.5](https://github.com/tastyigniter/TastyIgniter/releases/download/v4.4.5/tastyigniter-4.4.5.zip), SHA-256 `ec3345090c486c25293ee1ea832c378f203964ac30e2f2b19b270d2ce806cd98`, on `php:8.3.36-apache-bookworm` (digest not recorded) |
| Firefly III | `fireflyiii/core@sha256:db249101cac3047b5973946284ad594c698945b8253f0581c5edaccf6b7903d5` |
| PostgreSQL | `postgres:16.10-alpine@sha256:029660641a0cfc575b14f336ba448fb8a75fd595d42e1fa316b9fb4378742297` |
| MariaDB | `mariadb:10.11.19@sha256:e5fe75b2b9de0eb9f6f9a4d9c97272fb3a7480e389ccd487a786bab2a12cc0d7` |
| Redis | `redis:7.2.17-alpine@sha256:2f66de68111e64c3927859f158f8e666066dae2b97d9f82770a6f37a5aa1c335` |
| nginx | `nginx:1.31.8-alpine@sha256:fed7e14be83cbd2661a75cdc5b872d936cf155d46c327084d30b8df19ae88d72` |
| Python | `python:3.12-slim`: `@sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1` (`DINING_GEOCODER`), `@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` (`OPENWEBUI_MOCK`), `@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd` (base of `MATTERMOST`) |
| Travel runtime | runtime files of `webkul/qloapps_docker:1.6.1@sha256:0bcdcb593794bbad5bd94304ef9665598b61b8bb2b9f817718ff73af0935ade8`, without QloApps |

For the other components, see their notices in `third_party/`.

## Seeded content

The synthetic benchmark content in the applications (messages, documents, orders, media and similar) is covered by the
CyboPal Benchmark Evaluation License, the license of the
[dataset](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench): evaluation only, no training, no
redistribution. That license covers the project's content only. The applications, and the demo content that comes with
them, such as PrestaShop's product pictures and Nextcloud's example files, stay under their own licenses.

## Marks

Names, logos and marks belong to their owners and identify the software used in this independent benchmark. No
affiliation or endorsement is implied. Nextcloud is a trademark of Nextcloud GmbH, Mattermost of Mattermost, Inc.,
Apache and Apache Answer of the Apache Software Foundation, and Moodle of Moodle Pty Ltd or its related affiliates.
Guidelines: [Nextcloud](https://nextcloud.com/trademarks/),
[Mattermost](https://mattermost.com/trademark-standards-of-use/),
[Moodle](https://moodle.com/wp-content/uploads/2024/01/Moodle-Trademark-Guidelines-2023.pdf#page=5),
[WordPress](https://wordpressfoundation.org/trademark-policy/), [Mastodon](https://joinmastodon.org/trademark),
[Apache](https://www.apache.org/foundation/marks/faq/).

## Contact

Questions about licenses, notices or source: [lab@cybopal.com](mailto:lab@cybopal.com).
