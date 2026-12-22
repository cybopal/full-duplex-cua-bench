# Mail server: docker-mailserver 15.1.0 and its Debian packages

| | |
| --- | --- |
| Distributed as | `DUPLEXCUA_IMAGE_MAIL_MAILSERVER` in `ENV_PACKAGE.json`. Roundcube is a separate image |
| Upstream | `mailserver/docker-mailserver:15.1.0`; digests under Provenance |
| License | [MIT](docker-mailserver-MIT.txt) for the project's own code; one notice per Debian package in [packages.csv](packages.csv) |
| Source | Debian source package names and versions in `packages.csv`. Their files are in `browser-sources.tar`; [SOURCES.md](../SOURCES.md) shows how to find them. docker-mailserver itself: `vendor/docker-mailserver.tgz` |
| Changes | Added: environment service, start script, configuration, synthetic mail and accounts. Removed: the upstream test certificate and key. The layers are merged into one |

Look up a binary package in [packages.csv](packages.csv). The notice column points to the original bytes under
`copyright/`. Identical texts share a file. Some files use older character encodings. The `common-licenses` directory
contains 14 license texts from the same Debian base. Unversioned GPL, LGPL and GFDL references resolve to GPL-3, LGPL-3
and GFDL-1.3 respectively.

## Provenance

- The pinned mailserver/docker-mailserver:15.1.0 index digest is
  `sha256:af51b15dd3fc72153c0e90eb7692bb5e3a463212d87959a80fa7aa89b617d44a`.
  Its Linux amd64 manifest is
  `sha256:c341669e6cbb012c34e8c4a86af27d6415bed485e0a2b66fb18c9ed60a4c4302`.
  The [build recipe](https://github.com/docker-mailserver/docker-mailserver/blob/060bf9a47443382fb7e37f30d6ab9709b4b8aeab/Dockerfile)
  removes documentation late in the build. The layer column gives the
  zero-based position before removal. The doc column resolves directory links.
- The package names, versions and SHA-256 of the installed dpkg
  md5sums files were compared with this image's package records. All 395 records match
  the upstream layers. 381 packages list their own copyright file and 14
  refer to another package's documentation. The 280 distinct texts include
  both Redis packages at 5:7.0.15-1~deb12u5. The SHA-256 column covers the
  byte contents of each notice.
- The [FTS build script](https://github.com/docker-mailserver/docker-mailserver/blob/060bf9a47443382fb7e37f30d6ab9709b4b8aeab/target/scripts/build/compile.sh)
  generates package metadata with dh_make. The [generated template](copyright/dovecot-fts-xapian-1.9.txt)
  contains placeholders and an LGPL-2.0+ label. The upstream
  [COPYING](fts-xapian-COPYING.txt) from [FTS Xapian 1.9](https://github.com/grosjo/fts-xapian/releases/tag/1.9)
  is included. The source identifies Joan Moreau and includes LGPL 2.1.
  The debug package links to the plugin's documentation.
- The [Rspamd package notice](copyright/rspamd.txt) matches
  [the versioned Debian copyright file](https://github.com/rspamd/rspamd/blob/6dbfca2fa06e1856a57fce7a6c90d5e0d0406b6a/debian/copyright).
  It lists additional components beyond the [project license](rspamd-LICENSE.md).

The upstream build removes `/usr/share/doc` from the image, so the texts here are the only copies in this package.

## Programs installed outside dpkg

| Program | License | Source |
| --- | --- | --- |
| `/usr/local/bin/swaks` 20240103.0 | GPL-2.0-or-later ([text](common-licenses/GPL-2.txt)) | The file is the Perl source; [tag](https://github.com/jetmore/swaks/tree/v20240103.0) |
| `/usr/local/bin/jaq` 2.1.0 | [MIT](../licenses/jaq-MIT.txt) | [tag](https://github.com/01mf02/jaq/tree/v2.1.0) |
| `/usr/local/bin/step` 0.28.2 | Apache-2.0 ([text](common-licenses/Apache-2.0.txt)) | [tag](https://github.com/smallstep/cli/tree/v0.28.2) |

## ClamAV signature data

`/var/lib/clamav/` holds the virus signature databases that docker-mailserver copied from the official ClamAV image.

| File | Version | Built | Content |
| --- | --- | --- | --- |
| `main.cvd` | 62 | 2021-09-16 | signature lists in text form |
| `daily.cvd` | 27728 | 2025-08-10 | signature lists in text form |
| `bytecode.cvd` | 336 | 2025-03-24 | 88 bytecode signatures, each with its source text embedded (`clambc --printsrc`) |

Each file is a signed archive that contains its own license file, `COPYING`, with the text of the GNU General Public
License version 2 ([text](common-licenses/GPL-2.txt)). The files are unchanged.

## Contact

Questions about licenses, notices or source: [lab@cybopal.com](mailto:lab@cybopal.com).
