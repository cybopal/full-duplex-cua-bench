# Source locations of copyleft software, and licence information inside the images

| | |
| --- | --- |
| Covers | All images in `ENV_PACKAGE.json`. `BUILD.json` names the image each one is derived from; the archive's `index/BROWSER_IMAGES.json` lists the same 34 base images |
| Source archive | `browser-sources.tar`, published next to `images.tar`; 5,170 files, SHA-256 `ebec48267a733e9336517ae80f937d5ee38d20b985818905c9a4d15be7762b24` |
| Paths | Archive paths are relative to its top directory `browser-sources/`. Image paths start with `/` |

## Find the source of an operating system package

Every package installed by `apt` or `apk` has its source in the archive, whatever its license. The installed package
lists of the images and `index/coverage.csv` name the same packages and versions.

1. Look up image, package and version in `index/coverage.csv`. An image variable reads `FDCUA_<name>_IMAGE` there
   instead of `DUPLEXCUA_IMAGE_<name>`; the browser image is `FDCUA_IMAGE`.
2. Debian and Ubuntu: the row gives the source package, its version and a directory. The `.dsc` file there lists the
   other files of the source package.
3. Alpine: the row gives the build recipe in `alpine-build/`. `index/inputs.json` lists the source files the recipe
   uses, with their checksums. `catalog.json` maps a checksum to the file in `alpine-input/`.
4. `catalog.json` gives the SHA-256 and the upstream address of every file.

| Archive directory | Content |
| --- | --- |
| `debian/`, `debian-archive/` | Debian source packages |
| `jammy/`, `jammy-archive/` | Ubuntu 22.04 source packages (database images on MariaDB) |
| `focal/`, `focal-snapshot/`, `focal-archive/` | Ubuntu 20.04 source packages (Travel runtime) |
| `alpine-build/`, `alpine-input/` | Alpine build recipes at the commit of the installed package, and their source files |
| `vendor/` | Source of packages that come from the project, not from the distribution |
| `applications/`, `runtime/`, `npm/`, `go-modules/` | Applications, language runtimes and Python packages, the browser tools, Go modules |
| `bundled/` | Libraries and apps that the upstream images include as compiled files, by image, with build scripts and patches; list in `index/bundled.csv` |
| `recipes/`, `index/` | Build recipes of the base images; package lists |

## Images

"Packages" is the number of installed operating system packages. "License information" is where the image itself holds
it for these packages. The snapshot is the date of the Debian package archive that the image names in `/etc/apt`.

| Image | System | Packages | License information |
| --- | --- | --- | --- |
| `BROWSER` | Debian 13.8, snapshot 2026-11-23 | 270 | A |
| `DINING` | Debian 12.15, snapshot 2026-11-04 | 208 | A |
| `DINING_GEOCODER` | Debian 13.7, snapshot 2026-10-05 | 87 | A |
| `FINANCE_WEB` | Debian 13.6, snapshot 2026-08-24 | 232 | A |
| `MAIL_MAILSERVER` | Debian 12.11, snapshot 2025-08-11 | 395 | C |
| `MAIL_ROUNDCUBE` | Debian 13.2, snapshot 2025-12-08 | 280 | A |
| `MASTODON` | Debian 13.7, snapshot 2026-08-24 | 184 | A |
| `MASTODON_STREAMING` | Debian 13.7, snapshot 2026-10-20 | 118 | A |
| `MATTERMOST` | Debian 13.8, snapshot 2026-12-18 | 87 | A |
| `NEWS_WEB` | Debian 13.7, snapshot 2026-10-27 | 263 | A |
| `NEXTCLOUD` | Debian 13.7, snapshot 2026-11-04 | 283 | A |
| `OPENWEBUI` | Debian 13.7, snapshot 2026-10-20 | 373 | A |
| `OPENWEBUI_MOCK` | Debian 13.8, snapshot 2026-11-23 | 87 | A |
| `PEERTUBE` | Debian 13.8, snapshot 2026-11-23 | 388 | A |
| `SHOP_WEB` | Debian 12.12, snapshot 2025-12-29 | 232 | A |
| `DINING_DB`, `FINANCE_DB`, `NEWS_DB`, `SHOP_DB`, `TRAVEL_DB` | Ubuntu 22.04 | 161 each | A |
| `TRAVEL` | Files of 381 Ubuntu 20.04 packages (`index/travel.csv`), without a package database | 381 | A |
| `ANSWER`, `MASTODON_PROXY` | Alpine 3.24 | 86, 83 | B |
| `MOODLE` | Alpine 3.24 | 125 | B |
| `NAVIDROME` | Alpine 3.22 | 203 | B |
| `MASTODON_DB`, `MATTERMOST_DB`, `MOODLE_DB`, `NEXTCLOUD_DB` | Alpine 3.22 | 54 each | B |
| `PEERTUBE_DB` | Alpine 3.22 | 55 | B |
| `MASTODON_REDIS`, `NEXTCLOUD_REDIS`, `PEERTUBE_REDIS` | Alpine 3.22 | 37 each | B |
| `GITEA` | Alpine 3.20 | 91 | B |

- **A**: `/usr/share/doc/<package>/copyright` for every package, and the common license texts in
  `/usr/share/common-licenses/`. In `TRAVEL`, the directory of 24 packages is a
  link to that of another package.
- **B**: Alpine does not install license texts with its packages. The installed package database
  (`/lib/apk/db/installed` or `/usr/lib/apk/db/installed`) records the license of every package in its `L:` line and the
  recipe commit in its `c:` line. The texts are in the source files in `alpine-input/`. `MASTODON_PROXY` also has
  `/usr/share/licenses/nginx*/COPYRIGHT`.
- **C**: the upstream image removes `/usr/share/doc`. The texts are in [mail](mail/README.md).

License files of the dependencies that the applications bundle are inside the images at these places. They have not been
collected in this directory or checked one by one.

| Image | Place |
| --- | --- |
| `DINING` | `/usr/src/tastyigniter/vendor/`, licenses per package in `vendor/composer/installed.json` |
| `FINANCE_WEB` | `/var/www/html/vendor/`, the same |
| `MAIL_ROUNDCUBE` | `/usr/src/roundcubemail/vendor/`, the same |
| `SHOP_WEB` | `/var/www/html/LICENSES`, `/var/www/html/docs/licenses/`, `/var/www/html/vendor/` |
| `MOODLE` | `/var/www/html/COPYING.txt`, license files next to each library below `/var/www/html/public/` and `/var/www/html/vendor/`; `/opt/moosh/` |
| `NEXTCLOUD` | `/usr/src/nextcloud/LICENSES/`, `/usr/src/nextcloud/3rdparty/`, `LICENSES/` of each app |
| `NEWS_WEB` | `/usr/src/wordpress/license.txt`, `/usr/src/wordpress/wp-includes/` |
| `MASTODON` | `/usr/local/bundle/gems/`, license names in `/usr/local/bundle/specifications/*.gemspec` |
| `MASTODON_STREAMING` | `/opt/mastodon/node_modules/`, license names in each `package.json` |
| `PEERTUBE` | `/app/node_modules/.pnpm/`, the same |
| `OPENWEBUI` | `/usr/local/lib/python3.12/site-packages/*.dist-info/`; 12 of 316 distributions have no license file there |
| `MATTERMOST` | `/mattermost/NOTICE.txt`, `/mattermost/client/*.LICENSE.txt` |
| `BROWSER` | [evaluator](evaluator/README.md) |
| `ANSWER`, `GITEA`, `MATTERMOST`, `NAVIDROME` | Go modules: [go](go/README.md) |

## Copyleft software outside the operating system packages

### Source in the archive

| Software | Image | License | Archive path |
| --- | --- | --- | --- |
| Roundcube 1.6.11 | `MAIL_ROUNDCUBE` | GPL-3.0-or-later | `vendor/roundcubemail-1.6.11-complete.tar.gz` |
| Nextcloud Server 34.0.5 and its bundled PHP libraries | `NEXTCLOUD` | AGPL-3.0-or-later | `applications/server.tgz`, `applications/3rdparty.tgz` |
| Calendar 6.6.4, Deck 1.18.6, Tasks 0.18.1 | `NEXTCLOUD` | AGPL | `applications/app-calendar.tgz`, `app-deck.tgz`, `app-tasks.tgz` |
| PrestaShop 8.2.8 | `SHOP_WEB` | OSL-3.0, modules AFL-3.0 | `applications/prestashop.tgz`; modules and libraries are in the image as source files |
| Moodle 5.2.4 | `MOODLE` | GPL-3.0-or-later | `applications/moodle.tgz`, packaging `applications/moodle-docker.tgz` |
| GNU envsubst (gettext 1.0) | `MOODLE` | GPL-3.0-or-later | `alpine-build/gettext-a0b12dbf67fb047e79a1b76c6dfe6f2904d0d391.tar.gz`, `alpine-input/fa657faf5685dae7_gettext-1.0.tar.xz` |
| PeerTube 8.3.2 | `PEERTUBE` | AGPL-3.0 | `applications/peertube.tgz` |
| Mastodon 4.7.3 | `MASTODON`, `MASTODON_STREAMING` | AGPL-3.0 | `applications/mastodon.tgz` |
| Navidrome 0.64.2 | `NAVIDROME` | GPL-3.0 | `applications/navidrome.tgz` |
| go-taglib with TagLib | `NAVIDROME` | LGPL-2.1; TagLib also MPL-1.1 | see [go](go/README.md#navidrome-taglib-and-ffmpeg) |
| Go modules under MPL-2.0 (13) and all others | `ANSWER`, `GITEA`, `MATTERMOST`, `NAVIDROME` | [index](go/dependencies.csv) | `go-modules/` (539 files, one per module version) |
| Mattermost 10.11.25, source terms | `MATTERMOST` | the binary is under the MIT Compiled License | `applications/mattermost.tgz` |
| WordPress 7.1.3 | `NEWS_WEB` | GPL-2.0-or-later | `applications/news.tar.gz` |
| Firefly III 6.7.8 | `FINANCE_WEB` | AGPL-3.0-or-later | `applications/firefly.tgz` |
| MariaDB 10.11.19, Galera 26.4.27 | the five `*_DB` images on MariaDB | GPL-2.0 | `vendor/mariadb_10.11.19+maria~ubu2204.*`, `vendor/galera-4-26.4.27.tgz` |
| Dovecot FTS Xapian 1.9, Fail2Ban 1.1.0 | `MAIL_MAILSERVER` | LGPL-2.1, GPL-2.0-or-later | `vendor/fts.tgz`, `vendor/fail2ban.tgz` |
| libfaketime 0.9.7 | `TRAVEL` | GPL-2.0 | `focal/faketime_0.9.7*` |
| certifi 2026.7.22, tqdm 4.70.1 | `BROWSER` | MPL-2.0; tqdm also MIT | `runtime/certifi-2026.7.22.tar.gz`, `runtime/tqdm-4.70.1.tar.gz` |

Permissively licensed parts whose source is there as well: TastyIgniter, Open WebUI, Gitea, Apache Answer, docker-mailserver, Rspamd,
Redis, PostgreSQL, nginx with its modules, PHP, Python, Node.js, Ruby and the Playwright packages.

### In the image as source files

These programs are scripts or packages in an interpreted language. The image holds the files their authors write.

| Software | Image and path | License |
| --- | --- | --- |
| moosh 1.51, taken by the upstream image from the `master` branch of [tmuras/moosh](https://github.com/tmuras/moosh) | `MOODLE`: `/opt/moosh/` | GPL-3.0-or-later |
| swaks 20240103.0 ([tag](https://github.com/jetmore/swaks/tree/v20240103.0)) | `MAIL_MAILSERVER`: `/usr/local/bin/swaks` | GPL-2.0-or-later |
| ClamAV signature data | `MAIL_MAILSERVER`: `/var/lib/clamav/` | GPL-2.0, see [mail](mail/README.md#clamav-signature-data) |
| Zeno Report Comments [2.3.2](https://downloads.wordpress.org/plugin/zeno-report-comments.2.3.2.zip) | `NEWS_WEB`: `wp-content/plugins/` | GPL-2.0-or-later |
| Nextcloud Support app 6.0.0. Its repository is not public; the app has no compiled files | `NEXTCLOUD`: `/usr/src/nextcloud/apps/support/` | AGPL-3.0-or-later |
| PHP libraries under GPL, LGPL, OSL or EPL (for example Smarty, TCPDF, HTML Purifier, PHPMailer) | `DINING`, `MAIL_ROUNDCUBE`, `MOODLE`, `NEXTCLOUD`, `SHOP_WEB`: `vendor/` directories above | per package in `installed.json` |
| Sidekiq 8.1.6 (LGPL-3.0), llhttp-ffi 0.5.1 (MPL-2.0) | `MASTODON`: `/usr/local/bundle/gems/` | as named |
| ldap3 2.9.1, pyxlsb 1.0.10, autocommand 2.2.2, psycopg 3.3.4 (LGPL-3.0); bidict 0.24.1, certifi 2026.10.23, pathspec 1.1.1, tqdm 4.70.1 (MPL-2.0) | `OPENWEBUI`: `site-packages/` | as named |

### Compiled by the upstream projects, source in `bundled/`

The upstream images contain these as compiled files. Versions were read from the files in the images. Archive paths are
relative to `bundled/`. `index/bundled.csv` in the archive gives, for each of the files there, the upstream address, the
commit or tag, the SHA-256, what it was compared with, and the retrieval date (2026-12-22).

| Software | Image and path | License | Archive path in `bundled/` |
| --- | --- | --- | --- |
| FFmpeg 9.0.2, built with `--enable-gpl --enable-version3` | `MASTODON`: `/usr/local/bin/ffmpeg`, `/usr/local/lib/libav*`, `libsw*` | GPL-3.0-or-later | `mastodon/ffmpeg-9.0.2.tar.gz`; build options in the `Dockerfile` in `applications/mastodon.tgz` |
| libvips 8.18.5 | `MASTODON`: `/usr/local/lib/libvips*` | LGPL-2.1-or-later | `mastodon/vips-8.18.5.tar.xz`; the same `Dockerfile` |
| Favorites 2.3.8: the image has its PHP files as written and its scripts and styles as compiled | `NEWS_WEB`: `wp-content/plugins/favorites/` | GPL-2.0-or-later | `news/favorites-2.3.8-source.tar.gz` (`assets/js/src*`, `assets/scss`); release `news/favorites.2.3.8.zip` |
| 24 apps bundled with Nextcloud Server | `NEXTCLOUD`: `/usr/src/nextcloud/apps/` | AGPL-3.0-or-later | `nextcloud/<app>-34.0.5.tar.gz`, list in [nextcloud](nextcloud/README.md#apps-bundled-with-the-server) |
| sharp-libvips 1.3.4: libvips 8.18.7 with GLib, Pango, librsvg, libheif, libexif and others | `PEERTUBE`: `@img/sharp-libvips-linux-x64`, `-linuxmusl-x64` | LGPL-3.0-or-later as a whole; table in the package's `README.md` | `peertube/libvips/`: build scripts `sharp-libvips-1.3.4.tar.gz`, one source archive for each library in the package's `versions.json`, `patches/`, and `crates/` with the MPL-2.0 Rust crates of librsvg |
| sharp-wasm32 0.35.5, with libvips 8.18.7 | `PEERTUBE`: `@img/sharp-wasm32` | Apache-2.0, LGPL-3.0-or-later, MIT | `peertube/libvips/`: `sharp-0.35.5.tar.gz`, build scripts `wasm-vips-dca919091788.tar.gz`, the same libraries, `patches/wasm-*` |
| node-datachannel 0.32.3 with libdatachannel 0.24.2 | `PEERTUBE`: `node-datachannel` | MPL-2.0 | `peertube/node-datachannel-0.32.3.tar.gz`, `peertube/libdatachannel-0.24.2.tar.gz`, its submodules in `peertube/libdatachannel-deps/` |
| ua-parser-js 2.0.10 | `PEERTUBE`: `ua-parser-js` | AGPL-3.0-or-later | `peertube/ua-parser-js-2.0.10.tar.gz` |
| got-ssrf 3.0.0 | `PEERTUBE`: `got-ssrf` | LGPL-3.0 | `peertube/got-ssrf-3.0.0.tar.gz` |
| Compiled parts of 7 Python packages | `OPENWEBUI` | GPL, LGPL, MPL | `openwebui/`, list in [openwebui](openwebui/README.md#compiled-libraries-under-gpl-lgpl-or-mpl) |
| Pyodide 314.0.3 | `OPENWEBUI`: `/app/build/pyodide/` | MPL-2.0 | `openwebui/pyodide-314.0.3.tar.gz`, its submodule `openwebui/pyodide-build-03e7e6340d5b.tar.gz` |
| GCC runtime libraries 8.5.0 (libgfortran, libquadmath) in NumPy | `BROWSER`, `OPENWEBUI`: `site-packages/numpy.libs/` | GPL-3.0-or-later with the GCC Runtime Library Exception; libquadmath LGPL-2.1-or-later | `gcc/gcc-8.5.0-28.el8_10.alma.1.src.rpm` |

Two facts about how these libraries were built are not stated in the binaries and were established or inferred otherwise:

- **x264 in PyAV: the commit is inferred.** The library states version 164 and the years 2003-2024, not its commit. The
  build script takes the current `master`. `c24e06c2` of 2024-09-17 was the head of `master` when the library was built,
  on 2024-10-02; the next commit is of 2024-10-07.
- **sharp-libvips takes the current state of wasm-vips.** `dca91909` was its head when sharp-libvips 1.3.4 was published,
  and its library versions are those in the `versions.json` of sharp-wasm32.

The patches named `wasm-glib`, `wasm-vips`, `wasm-emscripten` and `libultrahdr-pull-383` come from addresses whose
content can change; the archive has their state on the retrieval date.

Permissively licensed dependencies that these projects fetch during their own build, such as npm packages and Rust
crates, are not in the archive.

## License texts in this directory

| File | Used for | Taken from |
| --- | --- | --- |
| [PrestaShop-OSL-3.0-AFL-3.0.txt](licenses/PrestaShop-OSL-3.0-AFL-3.0.txt) | PrestaShop | `/var/www/html/docs/licenses/LICENSE.txt` in `SHOP_WEB`, identical to `applications/prestashop.tgz` |
| [TastyIgniter-MIT.txt](licenses/TastyIgniter-MIT.txt) | TastyIgniter | `/usr/src/tastyigniter/LICENSE.md` in `DINING` |
| [FontAwesome-LICENSE.txt](licenses/FontAwesome-LICENSE.txt), [CC-BY-4.0.txt](licenses/CC-BY-4.0.txt) | Font Awesome Free 6.5.1: fonts OFL-1.1 (text included), code MIT (text included), icons CC BY 4.0 | [tag 6.5.1](https://github.com/FortAwesome/Font-Awesome/blob/6.5.1/LICENSE.txt); `/usr/src/nextcloud/LICENSES/CC-BY-4.0.txt` in `NEXTCLOUD` |
| [alpine-moodle-MIT.txt](licenses/alpine-moodle-MIT.txt) | Packaging of the Moodle image | `applications/moodle-docker.tgz` |
| [PostgreSQL-COPYRIGHT.txt](licenses/PostgreSQL-COPYRIGHT.txt) | PostgreSQL 16.10 | `runtime/postgresql-16.10.tar.bz2` |
| [nginx-LICENSE.txt](licenses/nginx-LICENSE.txt) | nginx 1.31.8 | `vendor/nginx-1.31.8.tar.gz` |
| [PHP-LICENSE.txt](licenses/PHP-LICENSE.txt) | PHP | `runtime/php-8.3.36.tar.xz` |
| [Python-LICENSE.txt](licenses/Python-LICENSE.txt) | Python 3.12 | `runtime/Python-3.12.16.tar.xz` |
| [jaq-MIT.txt](licenses/jaq-MIT.txt) | jaq 2.1.0 in the mail server | [tag v2.1.0](https://github.com/01mf02/jaq/blob/v2.1.0/LICENSE-MIT) |
| [redis-7.2.17-COPYING.txt](redis-7.2.17-COPYING.txt) | Redis 7.2.17 | Redis source release |
| [common-licenses/](mail/common-licenses) | GPL, LGPL, MPL, GFDL, Apache-2.0, CC0-1.0 and others | Debian base of the mail server |
| [nextcloud/COPYING](nextcloud/COPYING) | AGPL-3.0 | Nextcloud Server |

## Contact

Questions about licenses, notices or source: [lab@cybopal.com](mailto:lab@cybopal.com).
