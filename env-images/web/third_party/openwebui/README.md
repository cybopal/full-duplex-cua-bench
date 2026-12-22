# Open WebUI 0.12.4 and its bundled model files

| | |
| --- | --- |
| Distributed as | `DUPLEXCUA_IMAGE_OPENWEBUI` in `ENV_PACKAGE.json` |
| Upstream | `openwebui/open-webui:0.12.4`, `sha256:a5b9e403d19154796850679c8c5d1295301cee954be8b84ddd62af92426558f7` |
| License | [Open WebUI License](LICENSE), which has a branding condition and is not an OSI license; [LICENSE_HISTORY](LICENSE_HISTORY) for earlier material |
| Source | [Upstream release v0.12.4](https://github.com/open-webui/open-webui/tree/v0.12.4). The same source is in `browser-sources.tar` as `applications/openwebui.tgz`. Compiled Python packages: `bundled/`, see below. System packages: [SOURCES.md](../SOURCES.md) |
| Changes | Added: Python environment service, start script, configuration, synthetic data. Removed: three Xet download logs in the model cache. The model files and the Open WebUI name, logo and interface branding are unchanged |

The license prohibits altering, removing or replacing the "Open WebUI" branding, with the exceptions it names. The mock
model server that runs beside it (`DUPLEXCUA_IMAGE_OPENWEBUI_MOCK`) is project code on a Python base image.

[assets.json](assets.json) gives the SHA-256 and source of eleven files: three cached model weights, seven ONNX files
and the cl100k_base encoding. Other package data and dependencies in the image are not listed there.

## Cached models

- [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41)
  provides embeddings for knowledge files. The model card lists Apache-2.0. The
  [RapidOCR license file](RapidOCR-Apache-2.0.txt) contains the full Apache License 2.0 text; the RapidOCR copyright in
  it applies to RapidOCR only.
- [bge-micro-v2](https://huggingface.co/TaylorAI/bge-micro-v2/tree/3edf6d7de0faa426b09780416fe61009f26ae589)
  includes an [MIT license](BGE-MIT.txt). The model card says it was distilled from
  BAAI/bge-small-en-v1.5 in two steps, with bge-micro as the first. It does not name the training data.
- [faster-whisper-base](https://huggingface.co/Systran/faster-whisper-base/tree/ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66)
  is Systran's CTranslate2 conversion of openai/whisper-base. The model card lists MIT. See the
  [Whisper license](Whisper-MIT.txt).

## Python package data

- RapidOCR 3.10.0 includes three OCR models. Its [license](RapidOCR-Apache-2.0.txt) and the
  [model attribution, conversion details and conditions](RapidOCR-MODEL_LICENSES.md) belong together.
- faster-whisper 1.2.1 ships a 16 kHz Silero VAD export. See the
  [conversion discussion](https://github.com/SYSTRAN/faster-whisper/pull/1373),
  [Silero license](Silero-MIT.txt) and [faster-whisper license](faster-whisper-MIT.txt). The parameter data match both
  v6.0 and v6.1 after accounting for the LSTM gate order and packed biases. The exported graph differs from the
  upstream dual-rate graph.
- ONNX Runtime 1.26.0 includes three example graphs. See its [license](ONNXRuntime-MIT.txt) and the separate
  third-party notices inside the package in the image.
- tiktoken 0.13.0 specifies the download URL and hash of cl100k_base. A
  [tiktoken collaborator](https://github.com/openai/tiktoken/issues/92#issuecomment-1497875652) confirmed that the
  repository license also applies to the encoding files. See the [MIT license](tiktoken-MIT.txt).

## Compiled libraries under GPL, LGPL or MPL

These Python packages contain compiled files. Their source is in `browser-sources.tar`, in `bundled/openwebui/` and
`bundled/gcc/`; `index/bundled.csv` there gives the upstream address and digest of each file. The packages are in
`/usr/local/lib/python3.12/site-packages/`.

| Package | Compiled part and license | Source in `bundled/` |
| --- | --- | --- |
| psycopg-binary 3.3.4 | the package, LGPL-3.0 | `openwebui/psycopg-3.3.4.tar.gz` |
| psycopg2-binary 2.9.12 | the package, LGPL with exceptions | `openwebui/psycopg2_binary-2.9.12.tar.gz` |
| both | `libkeyutils` 1.5.8, LGPL (package license: GPLv2+ and LGPLv2+) | `openwebui/keyutils-1.5.8-3.el7.src.rpm` |
| both | `libcrypt` from libxcrypt 4.5.2, LGPL-2.1-or-later. The version is that of the build image `quay.io/pypa/manylinux2014_x86_64:2026.03.20-1`: the SHA-256 of its `libcrypt.so.1` begins with `13f4f5d0`, the digest in the file name in both packages | `openwebui/libxcrypt-4.5.2.tar.xz` |
| orjson 3.11.9 | the package, MPL-2.0 and (Apache-2.0 or MIT) | `openwebui/orjson-3.11.9.tar.gz` |
| shapely 2.2.0 | GEOS 3.14.1, LGPL-2.1 | `openwebui/geos-3.14.1.tar.gz` |
| soundfile 0.13.1 | libsndfile 1.2.2, LGPL-2.1-or-later, with mpg123 1.32.3 and LAME 3.100 (LGPL) built in | `openwebui/soundfile/`: build script `libsndfile-binaries-a3e6f9769d0c.tar.gz` and one archive for each library |
| opencv-python-headless 4.13.0.92 | FFmpeg 8.0.1, LGPL-2.1-or-later | `openwebui/ffmpeg-8.0.1.tar.gz`; build files `openwebui/opencv-python-4ddfc013fd1f.tar.gz` |
| av 14.0.1 | FFmpeg 7.1 and its libraries, GPL-3.0-or-later as built; next table | `openwebui/av/`: build script and patches `pyav-ffmpeg-7.1-1.tar.gz` and one archive for each library |
| numpy, scipy, opencv, scikit-learn, ctranslate2, torch | GCC runtime libraries: libgfortran and libgomp, GPL-3.0-or-later with the GCC Runtime Library Exception; libquadmath, LGPL-2.1-or-later | GCC 8.5.0: `gcc/gcc-8.5.0-28.el8_10.alma.1.src.rpm`. Second copies in scipy: `gcc/gcc-libraries-8.3.1-2.1.1.el7.src.rpm` (libgfortran) and `gcc/gcc-4.8.5-44.el7.src.rpm` (libquadmath) |

The FFmpeg libraries in `av.libs/` are built with `--enable-gpl --enable-version3`. Parts under GPL or LGPL:

| Part | License | Source in `bundled/openwebui/av/` |
| --- | --- | --- |
| FFmpeg 7.1 | GPL-3.0-or-later as built | `ffmpeg-7.1.tar.xz` |
| x264, API version 164 | GPL-2.0-or-later | `x264-c24e06c2e184.tar.bz2`. **The commit is inferred**, see [SOURCES.md](../SOURCES.md#compiled-by-the-upstream-projects-source-in-bundled) |
| x265 3.5 | GPL-2.0-or-later | `x265_3.5.tar.gz` |
| GnuTLS 3.8.1, Nettle 3.9.1, GMP 6.3.0, libunistring 1.2, LAME 3.100, TwoLAME 0.4.0 | LGPL, some also GPL | `gnutls-3.8.1.tar.xz`, `nettle-3.9.1.tar.gz`, `gmp-6.3.0.tar.xz`, `libunistring-1.2.tar.gz`, `lame_3.100.orig.tar.gz`, `twolame_0.4.0.orig.tar.gz` |

License texts: [GPL-2.0](../mail/common-licenses/GPL-2.txt), [GPL-3.0](../mail/common-licenses/GPL-3.txt),
[LGPL-2.1](../mail/common-licenses/LGPL-2.1.txt), [LGPL-3.0](../mail/common-licenses/LGPL-3.txt),
[MPL-2.0](../mail/common-licenses/MPL-2.0.txt).

## Contact

Questions about licenses, notices or source: [lab@cybopal.com](mailto:lab@cybopal.com).
