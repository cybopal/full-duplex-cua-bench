# Nextcloud Server 34.0.5 with Calendar, Deck and Tasks

| | |
| --- | --- |
| Distributed as | `DUPLEXCUA_IMAGE_NEXTCLOUD` in `ENV_PACKAGE.json` |
| Upstream | `nextcloud:34.0.5-apache`, `sha256:d8ad0b77c863611b9fab6e72a82a5d35fbcb218b660f9f20fec9941a50806281` |
| License | Server: [GNU Affero General Public License v3](COPYING) or later. The apps and bundled libraries keep the notices in their own directories in the image |
| Source | Upstream archives with SHA-256 digest and size in [sources.json](sources.json). The five source archives are in `browser-sources.tar` as `applications/server.tgz`, `3rdparty.tgz`, `app-calendar.tgz`, `app-deck.tgz` and `app-tasks.tgz`. Bundled apps: `bundled/nextcloud/`, see below. System packages: [SOURCES.md](../SOURCES.md) |
| Changes | Listed below |

| Component | Source archives in `sources.json` | Release archive in `sources.json` |
| --- | --- | --- |
| [Nextcloud Server](https://github.com/nextcloud/server/tree/v34.0.5) 34.0.5 | server, 3rdparty | nextcloud.tar.bz2 |
| [Calendar](https://apps.nextcloud.com/apps/calendar) 6.6.4 | app-calendar | calendar.tar.gz |
| [Deck](https://apps.nextcloud.com/apps/deck) 1.18.6 | app-deck | deck.tar.gz |
| [Tasks](https://apps.nextcloud.com/apps/tasks) 0.18.1 | app-tasks | tasks.tar.gz |

## Apps bundled with the server

The server release contains 25 more apps under AGPL-3.0-or-later that have repositories of their own. The image holds
their PHP files as written; much of their JavaScript is compiled. Their source, tag `v34.0.5` of these repositories, is
in `browser-sources.tar` as `bundled/nextcloud/<app>-34.0.5.tar.gz`. `appinfo/info.xml` of each app in the image is
identical to the file at that tag.

| App | Commit of tag v34.0.5 |
| --- | --- |
| [activity](https://github.com/nextcloud/activity/tree/v34.0.5) | `9fe57a49b60d55f6c7eebb3069a5e531e1e22553` |
| [app_api](https://github.com/nextcloud/app_api/tree/v34.0.5) | `e10ef941fb857e9e935c33686a95a646b21b6f61` |
| [bruteforcesettings](https://github.com/nextcloud/bruteforcesettings/tree/v34.0.5) | `5b47c27ce4fdb4503dd6988572f9bda197512f56` |
| [circles](https://github.com/nextcloud/circles/tree/v34.0.5) | `4c61493efd014781c122f1c3fb88ce9669640151` |
| [files_downloadlimit](https://github.com/nextcloud/files_downloadlimit/tree/v34.0.5) | `ebd49fa44b9455a45a413e3f47f6a7c8735429ab` |
| [files_lock](https://github.com/nextcloud/files_lock/tree/v34.0.5) | `cdfd8607df2987f330ee95aa152a688be98443ce` |
| [files_pdfviewer](https://github.com/nextcloud/files_pdfviewer/tree/v34.0.5) | `06acb264a885c3fabaaf6f7bd10933d3a2cdbf41` |
| [firstrunwizard](https://github.com/nextcloud/firstrunwizard/tree/v34.0.5) | `6ab89c19c01edae52e49fc656fab95997e4aa464` |
| [logreader](https://github.com/nextcloud/logreader/tree/v34.0.5) | `d8c51f7a6c4bc416c6b178e918a01af51df36e92` |
| [nextcloud_announcements](https://github.com/nextcloud/nextcloud_announcements/tree/v34.0.5) | `e0060f7d8fc3cd951a6d2a01e86eece03b8c90aa` |
| [notifications](https://github.com/nextcloud/notifications/tree/v34.0.5) | `4ad7881fa676b827fe8a11fa631753aab882160e` |
| [office](https://github.com/nextcloud/office/tree/v34.0.5) | `909be3607cd317b469c32dc1d61860b61851cc48` |
| [password_policy](https://github.com/nextcloud/password_policy/tree/v34.0.5) | `e6a2c79ae6932cf11dad1d209615823fac37ad9f` |
| [photos](https://github.com/nextcloud/photos/tree/v34.0.5) | `f312b1649f8757349e7a5048a5f3724457b8ef80` |
| [privacy](https://github.com/nextcloud/privacy/tree/v34.0.5) | `82a4f8282d4f156ced39c125b22852d99298f587` |
| [recommendations](https://github.com/nextcloud/recommendations/tree/v34.0.5) | `142590e932935428212f88d7d125155ef495065d` |
| [related_resources](https://github.com/nextcloud/related_resources/tree/v34.0.5) | `7d03d2e17c14c73b946eeeb2225de9a9746ed7fe` |
| [serverinfo](https://github.com/nextcloud/serverinfo/tree/v34.0.5) | `c1cc7ef24ef0b892c1b559387bbfed36d4710476` |
| [survey_client](https://github.com/nextcloud/survey_client/tree/v34.0.5) | `ce4c5bc6d81c28a8491d3b81bd32c7a123adaf2f` |
| [suspicious_login](https://github.com/nextcloud/suspicious_login/tree/v34.0.5) | `ca3844e62de9b7e9a95eb0630d668655fcbfc1df` |
| [text](https://github.com/nextcloud/text/tree/v34.0.5) | `9fc37a22ba9e3171ab5c3da80c09885070cc65de` |
| [twofactor_nextcloud_notification](https://github.com/nextcloud/twofactor_nextcloud_notification/tree/v34.0.5) | `5edab92b52c33ad0826bff80589fe3e2196a172f` |
| [twofactor_totp](https://github.com/nextcloud/twofactor_totp/tree/v34.0.5) | `6e2789f112d3aef174a6a971c677a2d93fa4f44e` |
| [viewer](https://github.com/nextcloud/viewer/tree/v34.0.5) | `09f8b9ff256c874c69e1d180d9a50d70bee04df8` |

The 25th app, `support` 6.0.0, has no public repository. Its files in the image, including `js/admin.js`, are not
compiled.

## Changes

Differences from the [upstream Docker image](https://github.com/nextcloud/docker/blob/master/34/apache/Dockerfile):

- The three apps are added.
- The two web updater files that the upstream image omits are restored from the server release.
- The [setting that disables web upgrades](https://github.com/nextcloud/docker/blob/master/.config/upgrade-disable-web.config.php)
  is removed.
- An environment service, a start script, configuration, and synthetic data and accounts are added.

The administrator's example files, a default contact and a sample image are upstream files, not benchmark content.

## Marks

Nextcloud and the Nextcloud logo are trademarks of Nextcloud GmbH; see the
[trademark rules](https://nextcloud.com/trademarks/). The benchmark is independent of Nextcloud GmbH.

## Contact

Questions about licenses, notices or source: [lab@cybopal.com](mailto:lab@cybopal.com).
