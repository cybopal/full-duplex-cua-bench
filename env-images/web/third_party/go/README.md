# Go applications: Apache Answer, Gitea, Mattermost, Navidrome

| | |
| --- | --- |
| Distributed as | `DUPLEXCUA_IMAGE_ANSWER`, `DUPLEXCUA_IMAGE_GITEA`, `DUPLEXCUA_IMAGE_MATTERMOST` and `DUPLEXCUA_IMAGE_NAVIDROME` in `ENV_PACKAGE.json` |
| Upstream | Image digests, executables, Go versions and source archives in [programs.json](programs.json) |
| License | Per program, below; Go modules in [dependencies.csv](dependencies.csv) and [NOTICES.txt](NOTICES.txt) |
| Source | Upstream source archives with commit and SHA-256 in `programs.json`. In `browser-sources.tar`: `applications/answer.tgz`, `gitea.tgz`, `mattermost.tgz`, `navidrome.tgz`, and one file per module version in `go-modules/` (539) |
| Changes | The executables are the upstream ones, byte for byte. Added: Python, environment service, configuration, synthetic data. Mattermost also has another base image and no prepackaged plugins |

| Program | License and notices | Comparison with the upstream image |
| --- | --- | --- |
| [Apache Answer](https://answer.apache.org/) 2.0.3 | Apache-2.0: [license](answer/LICENSE), [NOTICE](answer/NOTICE) | All 6 base layers match. The binary occurs in layer 3. |
| Gitea 1.22.6 | MIT: [license](gitea/LICENSE) | All 7 uncompressed base layer digests match. The binary occurs in layer 5. |
| Mattermost Team Edition 10.11.25 | [Mattermost MIT Compiled License](mattermost-MIT-COMPILED-LICENSE.md), and `/mattermost/NOTICE.txt` in the image | The binary and both notices match the upstream files. The runtime base is different and prepackaged plugins are omitted. |
| Navidrome 0.64.2 | GPL-3.0: [license](navidrome/LICENSE) | All 7 base layers match. The binary occurs in layer 5. |

The compiled license applies to the upstream Mattermost binary. The
[source terms](https://github.com/mattermost/mattermost/blob/v10.11.25/LICENSE.txt) apply to its source code.

The `modified` field in `programs.json` is Go's vcs.modified build flag, set by the upstream build. Three upstream
binaries have it. The [Answer build](https://github.com/apache/answer/blob/6744295fa888e0621fc9f9a8ace04f1a4daf8554/script/plugin_list)
selects four plugins at build time.

## Module notices

[dependencies.csv](dependencies.csv) lists 625 external module references
from the four Go binaries, covering 539 distinct module and version pairs.
It uses effective replacements. Two development entries come from the
application source trees themselves, Answer and Mattermost server/public.
The corresponding Go toolchain licenses are [Go 1.22.10](go1.22-LICENSE)
and [Go 1.25.14, 1.26.10 and 1.27.1](go1.25-1.27-LICENSE).

For each module the downloaded ZIP contents were checked using the Go h1
directory hash. The matched column records the evidence available.

- both means the binary and the source archive's Go checksums agree.
- source means the Answer binary lacks a checksum and the source has one.
- lookup means the hash matched the public sum.golang.org lookup over HTTPS.
  These eight Answer entries lack a separate checksum in the checked source
  and binary. No independent log signature verification was performed.

Find each space-separated notice ID in [NOTICES.txt](NOTICES.txt). Each ID is the SHA-256 of the UTF-8 text after the
path list and blank line, without the final newline. Repeated texts are grouped. Line endings, trailing whitespace and
encodings are normalized. The file collects root licenses, notices, patents and selected additional terms. It does not
cover nested dependencies, source headers, embedded web assets and native libraries.

- The dgoogauth README identifies the Apache License 2.0. See the [license text](answer/LICENSE) and the notice in the
  Mattermost image.
- The exp-html README identifies Go weekly.2012-03-27. Nine top-level Go files match that release. Its
  [license](https://github.com/golang/go/blob/3895b5051df256b442d0b0af50debfffd8d75164/LICENSE) is included. The five
  files in its atom subdirectory are identical to `src/pkg/exp/html/atom` at
  [Go commit 834edc42](https://github.com/golang/go/tree/834edc4257b45176d8bbacc4d612a43372f9556b/src/pkg/exp/html/atom)
  of 2012-06-15, under the same license.
- Parts of the software are based on the work of the FreeType Team. See the freetype module's license choices and texts
  in NOTICES.txt.

## Navidrome: TagLib and FFmpeg

**TagLib.** Navidrome reads tags through the module `github.com/deluan/go-taglib` at commit `d55e0c9353cb`. It is not
linked as a native library: the module contains TagLib compiled to WebAssembly (`taglib.wasm`, 533,131 bytes), and that
file is embedded unchanged in `/app/navidrome`, which runs it at run time.

| Part | License | Source in `browser-sources.tar` |
| --- | --- | --- |
| go-taglib: Go wrapper, C++ bridge, patch, build scripts, `taglib.wasm` | LGPL-2.1 ([NOTICES.txt](NOTICES.txt)) | `go-modules/github.com_deluan_go-taglib@v0.0.0-20260913142955-d55e0c9353cb.zip` |
| TagLib at `deadc2990767dfbda0701e0ab35fdeea653db08f` | [LGPL-2.1](../mail/common-licenses/LGPL-2.1.txt) or [MPL-1.1](../mail/common-licenses/MPL-1.1.txt) | `runtime/taglib.tgz` |
| utfcpp at `2d8e20b22dcb3e9b3c4f52103182ebda949c6089` | in the archive | `runtime/utfcpp.tgz` |
| Navidrome | GPL-3.0 | `applications/navidrome.tgz` |

To build with a changed TagLib: unpack the module; put the content of `taglib.tgz` in `taglib/` and of `utfcpp.tgz` in
`taglib/3rdparty/utfcpp/`; run `build/build-docker.sh`, which uses the module's `build/Dockerfile`, to make a new
`taglib.wasm`; then build Navidrome with a Go `replace` directive that points `github.com/deluan/go-taglib` to that
directory. The project has not tried this build.

**FFmpeg.** The upstream image has Alpine's FFmpeg 6.1.2 (package 6.1.2-r2) as separate programs and shared libraries,
`/usr/bin/ffmpeg`, `/usr/bin/ffprobe` and `/usr/lib/libav*`. Navidrome is linked only to the C library and starts
FFmpeg as a program. The package is built with `--enable-gpl --enable-version3`: GPL-3.0-or-later
([text](../mail/common-licenses/GPL-3.txt)).

| Part | Source in `browser-sources.tar` |
| --- | --- |
| FFmpeg 6.1.2 | `alpine-input/3a009184d971fc31_ffmpeg-6.1.2.tar.xz` |
| Build recipe and patches | `alpine-build/ffmpeg-19c99e366c9185609249108011f9f621c66f204e.tar.gz` |
| Libraries it uses, such as x264 and x265 | found as described in [SOURCES.md](../SOURCES.md) |

## Marks

Apache and Apache Answer are trademarks of the [Apache Software Foundation](https://www.apache.org/). Mattermost is a
trademark of Mattermost, Inc. The benchmark is independent of these projects.

## Contact

Questions about licenses, notices or source: [lab@cybopal.com](mailto:lab@cybopal.com).
