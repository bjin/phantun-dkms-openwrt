# AGENTS.md

Design and details are in `DEVELOPMENT.md`; `README.md` is for router users only.

## Invariants (change only with the maintainer's approval)

- `matrix.json` on `master` is the only source of truth for CI. Versions change through the `bump`
  job; targets change through pull requests. One `targets` list serves every distribution.
- One build = one official SDK tarball (distribution × version × target/subtarget) = one APK. No
  SDK containers, no `scripts/feeds`, no `NO_DEPS=1`.
- Trust chain: vendored upstream key → signature on `sha256sums` → SDK sha256 pinned in
  `matrix.json`. OpenWrt: GPG key, `gpgv` on `sha256sums.asc`. ImmortalWrt: one usign key per
  release series (`keys/immortalwrt-<series>-<keyid>.pub`), Ed25519 check of `sha256sums.sig` with
  `openssl`; a series without a vendored key is skipped with a notice. Release pins are immutable;
  an upstream re-spin is an error, not a re-pin.
- Scope: OpenWrt and ImmortalWrt stable releases ≥ 25.12 (apk) only; no SNAPSHOT builds.
- A feed directory `kmods/<kernel-id>/` only ever holds a package built for that kernel id: the
  APK's `kernel=` dependency is the only ABI guard. Each distribution has its own feed tree
  (OpenWrt at the Pages root, ImmortalWrt under `immortalwrt/`).
- Never rebuild an already published (distribution, version, target, kernel, phantun version,
  pkg_release). Any change to package content must change `phantun.version` or `pkg_release`.
- Every published APK and every `packages.adb` is signed with our key from secret
  `APK_SIGNING_KEY`, only in the `publish` job. Never publish anything from the SDK's `bin/` other
  than the `kmod-phantun` APK.
- `gh-pages` is a single orphan commit, force-pushed. Deployment is a separate idempotent job that
  compares the live `pages-state.json` with `gh-pages`.
- Generated feed files are deterministic; an APK is signed once when it is added, indexes are
  re-signed only in directories whose APK set changed, and everything is re-signed only when the
  key changes.

## Conventions

- Python 3 standard library only (shared code in `scripts/common.py`); bash for `build-one.sh`;
  GitHub Actions pinned by commit SHA; branches `master` and `gh-pages` only.
- Write `matrix.json` through `matrix.py` (canonical order via `common.dump_matrix`).
- Download hosts used by CI (`DISTROS` in `common.py`, mirrored in `build-one.sh`): the official
  host, then mirrors with a global CDN or in the US. OpenWrt SDKs and images come from the mirrors
  first (the official origin is bandwidth-capped); pins and metadata always from the official host
  first. Nearby mirrors for local builds go into `--cache` by hand, never into the scripts.
- The recipe is rendered with `sed`; never pass `PKG_*` variables on the make command line.
- Load the module with `insmod`; OpenWrt's `modprobe` does not pass parameters.
- Scratch files go in `work/` (git-ignored).
- Before pushing: `actionlint .github/workflows/ci.yml`, `shellcheck scripts/build-one.sh`,
  `python3 -m py_compile scripts/*.py`.
- After recipe or build-script changes, rebuild a published item locally and compare the APK
  sha256 with the manifest's `unsigned_sha256`; builds are reproducible.
