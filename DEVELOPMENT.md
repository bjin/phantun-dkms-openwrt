# Development

Design and operation of the `kmod-phantun` feed builder. User-facing documentation is in
`README.md`; agent working notes are in `AGENTS.md`.

## Repository layout

```
README.md, DEVELOPMENT.md, AGENTS.md
matrix.json                        desired build state; HEAD of master defines CI
keys/
  openwrt-8A8BC12F46B836C0F9CDB36F1D53D1877742E911.asc   OpenWrt build key (verifies sha256sums)
  immortalwrt-25.12-467a35c14d7fbc5c.pub                 ImmortalWrt 25.12 usign key (same)
  phantun-openwrt.pem              our apk public key
openwrt/phantun/Makefile.in        package recipe template (OpenWrt and ImmortalWrt)
scripts/
  common.py                        shared helpers (distributions, HTTP, signatures, upstream pins,
                                   retention, matrix I/O)
  matrix.py                        validate | fill | bump | plan
  build-one.sh                     build one item with the official SDK (CI and humans)
  smoke-x86.py                     QEMU install/load test for x86/64 items
  publish.py                       assemble the gh-pages tree
  webpage.py                       render the feed page index.html (also a local preview tool)
web/                               feed page sources: index.html template, style.css, script.js
.github/workflows/ci.yml           the only workflow
```

Branches: `master` (code + `matrix.json`) and `gh-pages` (the published feed, one orphan commit,
force-pushed). Python scripts use the standard library only; `ubuntu-24.04` runners ship 3.12.

## Distributions

Stable releases ≥ 25.12 of two distributions are built, for one shared `targets` list
(`DISTROS` in `common.py`; `build-one.sh` repeats the host lists):

| | OpenWrt | ImmortalWrt |
|---|---|---|
| key in `matrix.json`, manifest, plan items; file name prefix | `openwrt` | `immortalwrt` |
| feed tree on Pages | `releases/…` (root) | `immortalwrt/releases/…` |
| metadata hosts (in order) | `downloads.openwrt.org` (Fastly), `mirrors.cicku.me/openwrt` (Cloudflare), `openwrt.pixeldeck.net` (US), then `archive.openwrt.org` (old releases) | `downloads.immortalwrt.org` (Montréal), `immortalwrt.kyarucloud.moe` (Cloudflare) |
| SDK and image hosts (in order) | `mirrors.cicku.me/openwrt`, `openwrt.pixeldeck.net`, `downloads.openwrt.org`, then `archive.openwrt.org` | as above |
| `sha256sums` signature | `sha256sums.asc`, GPG, one key | `sha256sums.sig`, usign (Ed25519), one key per series |
| kernel `CONFIG_WERROR` | `y` | not set |

The mirrors have a global CDN or are in the US, close to the GitHub runners; China mirrors (USTC,
NJU, …) are fast from China but not used by CI. A local build can put a tarball fetched from any
mirror into `--cache`: it is verified against the pin either way.

OpenWrt's large files come from the mirrors first because the origin behind downloads.openwrt.org
is capped (200 Mbit/s for everyone) once OpenWrt exceeds its sponsored traffic, which happened in
January, November and December 2026; Fastly passes cache misses through, so SDK downloads then
crawl or stall for days. Pins and metadata are small and stay on the official host first, because
mirrors lag it.

SNAPSHOT builds are not made: SNAPSHOT kernels changed identity every few days per target, so
packages aged out within weeks. The first publish after the switch deletes the feed's SNAPSHOT
packages (manifest schema 2 → 3, `common.manifest_entries`).

## How OpenWrt and ImmortalWrt kmods work

Facts the design depends on (verified on OpenWrt 25.12.6 and ImmortalWrt 25.12.2; ImmortalWrt is
an OpenWrt fork with the same build system):

- **Every target/subtarget has its own kernel build**, identified as
  `<linux_version>-<linux_release>-<vermagic>`, e.g. `6.12.112-1-f0a7348f9cb959e1bf4d0447669b031e`
  (`profiles.json` → `linux_kernel.{version,release,vermagic}`; the same string names the official
  `kmods/<id>/` directory). `vermagic` is an MD5 over the kernel config's `=y`/`=m` lines (not the
  patches); no two subtargets share it, so a `.ko` is never reusable across subtargets.
- **Every kmod APK depends on the exact kernel package**,
  `kernel=6.12.112~f0a7348f9cb959e1bf4d0447669b031e-r1`. This is the only ABI guard: kernels have
  `CONFIG_MODULE_STRIPPED=y`, no `CONFIG_MODVERSIONS`, and the module-strip patch skips the
  vermagic check. A feed directory must therefore only ever contain packages built for that
  directory's kernel id. Directory names use `-`; the `~` form exists only in the dependency.
  The two distributions' kernel ids differ (ImmortalWrt's configs differ, at least in
  `CONFIG_WERROR`), but as the hash ignores patches each distribution has its own feed tree.
- **The SDK is sufficient**: prepared kernel tree, `Module.symvers`, cross toolchain, the kernel
  hash in `include/kernel.mk` (`LINUX_VERMAGIC:=$(if $(LINUX_VERMAGIC),$(LINUX_VERMAGIC),<hash>)`),
  and `package/kernel/linux`, so `+kmod-nf-conntrack` resolves without feeds.
- **phantun.ko's only kmod dependency is `kmod-nf-conntrack`** (`nf_conntrack`, `nf_defrag_ipv4`,
  `nf_defrag_ipv6` all ship in it); it is preinstalled on default images (firewall4).
- **OpenWrt kernels have `CONFIG_WERROR=y`**: every phantun-dkms `configure` probe must compile
  warning-free or it silently reports "no". ImmortalWrt kernels do not set it; for 0.6.0.1 the
  probes give the same `config.h` on both.
- **apk trust**: upstream signs only `packages.adb` (`apk mkndx --sign`); a package installed from
  a repository is trusted through the index, which records its identity (hash of the APK's ADB
  metadata block) and `file-size`. A standalone `apk add ./x.apk` needs a signature inside the
  APK (`apk adbsign`); it is a separate block, so signing keeps the identity but changes the file
  size. Keys are EC P-256 PEM in `/etc/apk/keys/`. Both use apk-tools 3.0.5 on 25.12.
- **Kernel identity**: a stable point release never changes; every point release has a new
  identity (a new linux version; `vermagic` may stay the same).
- **OpenWrt signatures**: `sha256sums.asc` is signed by subkey
  `92C561DE55AE6552F3C736B82B0151090606D1D9` of "OpenWrt Build System (Nitrokey3)", primary
  `8A8B C12F 46B8 36C0 F9CD B36F 1D53 D187 7742 E911`. The vendored copy comes from
  `https://raw.githubusercontent.com/openwrt/docker/main/keys/0x1D53D1877742E911.asc` (subkey expiry
  extended to 2033; openwrt.org's signatures page still shows 2025, ignore that).
- **ImmortalWrt signatures**: only `sha256sums.sig` (usign: an "untrusted comment" line, then
  base64 of `Ed` + 8-byte key id + 64-byte Ed25519 signature); there is no `.asc`. Each release
  series has its own key ("Public usign key for 25.12 release builds", id `467a35c14d7fbc5c`). The
  vendored copy is `usign/467a35c14d7fbc5c` of `github.com/immortalwrt/keyring` at commit
  `14e1f88b521f6466dfcc06b055646cfa25e8e02f`, the commit ImmortalWrt's own
  `package/system/openwrt-keyring` (branch `openwrt-25.12`) pins. `openssl pkeyutl -verify -rawin`
  checks it (the stdlib has no Ed25519).
- Both `sha256sums` list `profiles.json`, `version.buildinfo` and `kmods/<id>/packages.adb`, so
  these are verified through it.
- Old OpenWrt releases move from downloads.openwrt.org to archive.openwrt.org; downloads fall back
  there. ImmortalWrt keeps old releases on its download host.
- `<host>/releases/<ver>/.targets.json` lists the targets of a release, `<host>/.versions.json` the
  stable and oldstable versions (both distributions).

## `matrix.json`

```jsonc
{
  "schema": 2,
  "phantun": {
    "version": "0.6.0.1",          // phantun-dkms GitHub release tag without "v"; numeric dotted only
    "tarball_sha256": "…",         // sha256 of release asset phantun-dkms_<version>.tar.gz
    "pkg_release": 1,              // PKG_RELEASE (recipe revision)
    "hold": true                   // true: bump never changes "phantun"
  },
  "policy": {
    "hold_releases": true,         // true: bump never adds/removes point releases or series
                                   //       (fill still fills gaps)
    "build_point_releases": 1,     // build window: newest N point releases per series (1..5)
    "retain_point_releases": 5     // storage cap per series on Pages (build_point_releases..5)
  },
  "targets": ["mediatek/filogic"], // sorted, unique "target/subtarget", for every distribution
  "releases": {                    // distribution -> series -> point release -> target -> pin
    "openwrt": {                   // (null = absent upstream)
      "25.12": { "25.12.6": { "mediatek/filogic": {
        "sdk": "openwrt-sdk-25.12.6-mediatek-filogic_gcc-14.3.0_musl.Linux-x86_64.tar.zst",
        "sdk_sha256": "1c04ac47…", "kernel": "6.12.112-1-f0a7348f…", "arch": "aarch64_cortex-a53",
        "version_code": "r33311-981c978eff" } } }
    },
    "immortalwrt": {}
  }
}
```

Pins come from `profiles.json` and the signature-verified `sha256sums`. `matrix.py` writes the file
in a canonical order (2-space indent, distributions in `DISTROS` order, newest versions first);
hand edits should keep it.

### Invariants

`validate --structure` (offline; every committed or proposed file): known schema, exact key sets
for top level/`phantun`/`policy`/`releases` (one key per distribution), types and ranges above,
`targets` sorted/unique/valid, series `YY.MM` ≥ `25.12`, point releases `YY.MM.N` inside their
series, pins `null` or complete (`sdk` named `<distro>-sdk-…`, `kernel` matches
`^\d+\.\d+\.\d+-\d+-[0-9a-f]{32}$`). Missing pins, pins of unlisted targets and surplus point
releases are allowed here: they are what a human edit of `targets` or `policy` leaves behind.

`validate --complete` (structure plus): each series lists ≤ `build_point_releases` point releases;
every point release has a pin entry for every target and none for unlisted ones; every pin is
re-fetched and must equal upstream (a difference means an upstream re-spin and needs a human);
`len(targets) × point releases` ≤ 256 (GitHub matrix limit). `master` must pass it after every
`bump` job; a PR only after an in-memory `fill`.

### `pkg_release` rule

APK version = `<linux_version>.<phantun_version>-r<pkg_release>`, e.g. `6.12.112.0.6.0.1-r1`.
Any change to package content must change the version, otherwise routers keep the old file and
Pages would serve two different files under one name.

- `bump` resets `pkg_release` to 1 when `phantun.version` changes.
- A PR that changes `openwrt/phantun/Makefile.in` or `scripts/build-one.sh` must change
  `phantun.version` or `pkg_release`; PR CI enforces it unless the PR title contains
  `[no-rebuild]` (changes that keep the built APKs identical).

## `scripts/matrix.py`

Upstream fetch for one (distribution, version, target): bases
`<host>/releases/<ver>/targets/<t>/<s>/` for the distribution's hosts in order (see
"Distributions"). `profiles.json` 404 on every base → pin `null` (target absent). Otherwise
`sha256sums` and its signature are verified (OpenWrt: `gpgv` on `.asc` with the vendored key;
ImmortalWrt: `.sig` with `keys/immortalwrt-<series>-<keyid>.pub`, whose key id must match the
signature's), exactly one `<distro>-sdk-*.Linux-x86_64.tar.zst` line must exist, `profiles.json`
must match its `sha256sums` entry, `target`/`version_number` must match, and
`kmods/<kernel>/packages.adb` must be listed and reachable. The SDK tarball itself must also answer
a HEAD request: upstream uploads metadata and SDKs separately, and a pinned release whose SDK is
missing fails its build, which blocks the whole run's publish. Missing or disagreeing files on the
official host (upload in progress) are an error without trying mirrors, whose meaning each
subcommand decides (below); a signature failure or a missing key for a pinned series
(`BadSignature`) always fails the command. A `profiles.json` that does not match `sha256sums` has
its own rule, because upstream sometimes rewrites a release's `profiles.json` without re-signing
`sha256sums` (OpenWrt 25.12.6 `qualcommax/ipq50xx` on 2026-10-20: 5 of 14 profiles left, other
fields unchanged). The pin is then accepted only if its kernel is the single `kmods/<id>/` in
`sha256sums` and its `version_code` equals the signed `version.buildinfo`; `arch` stays unsigned
but `build-one.sh` fails unless the APK built by the verified SDK has that arch. A notice is
logged.

Subcommands:

- `validate --structure|--complete [--matrix F]`. `--complete` also re-fetches every non-null
  pin and fails if upstream differs (re-spin); `null` pins are left to `fill`/`bump`.
- `fill [--in-memory --out F]`: local policy (trim each series to the newest
  `build_point_releases`, drop pins of unlisted targets), then fetch missing pins, and re-check
  `null` pins (a target upstream uploads to a release after we pinned it gets pinned then; while
  its upload is incomplete it stays `null` with a notice). Never adds versions or series and never
  bumps phantun.
- `bump`: `fill`'s local policy, then
  1. phantun (unless `hold`): `GET /repos/bjin/phantun-dkms/releases/latest` (excludes drafts and
     pre-releases = "stable"), asset must be `phantun-dkms_<v>.tar.gz` with top-level `configure`
     and `Kbuild`. New version → set version, sha256, `pkg_release=1`. Same version but different
     sha256 → fail.
  2. releases (unless `hold_releases`), per distribution: tracked series = series ≥ 25.12 of its
     `.versions.json`'s `stable_version`/`oldstable_version`; a tracked series without a vendored
     key (ImmortalWrt: no `keys/immortalwrt-<series>-*.pub`) is skipped with a notice until one is
     added. Window = newest `build_point_releases` final versions (`YY.MM.N`, no `-rc`) per
     series. A new point release is added only when complete upstream: every target that has a
     non-null pin in the nearest listed point release of the same series must fetch a non-null
     pin; for a new series (no reference), every matrix target listed in the version's
     `.targets.json`. A target counts as complete only when its pin passes every check above, SDK
     included. Otherwise the series is left unchanged with a notice (upstream uploads targets over
     hours). Versions leaving the window and untracked series are dropped from the matrix (their
     packages stay until retention prunes them).
  3. missing pins are filled, `null` ones re-checked (as in `fill`).

  Prints one line per change (used as the commit message body).
- `plan --matrix F --manifest F [--pubkey PEM] [--index HTML] [--site-only] [--pr-base REF
  --pr-title T] [--github-output]`: build items as JSON (each carries its distribution, series,
  pin and phantun fields, an `id` such as `openwrt-25.12.6-mediatek-filogic` or
  `immortalwrt-25.12.2-x86-64`, and `smoke` for `x86/64`).
  - Non-PR: every non-null pin whose (distribution, version, target, kernel, phantun version,
    pkg_release) is not in the manifest. `publish` is true when there are items, the retention
    dry-run would prune something (or the manifest still lists SNAPSHOT packages), the manifest's
    `pubkey_sha256` is not the sha256 of `--pubkey` (default `keys/phantun-openwrt.pem`: key
    rotation, or a feed published before APKs were signed), or the published `--index` differs
    from what `webpage.py` renders from the manifest and the matrix's `targets` (page sources or
    targets changed).
  - `--site-only` (a push that only changed the feed page): no items, missing ones are left for
    the next full run; `publish` as above.
  - PR (`--pr-base`): targets added or with changed pins, or every target when the recipe or
    `build-one.sh` changed → the newest listed point release of every series of every
    distribution; otherwise nothing. Never publishes. Also enforces the `pkg_release` rule.
  - More than 256 items fails.

## Package recipe and `scripts/build-one.sh`

`openwrt/phantun/Makefile.in` is rendered with `sed` (`@PHANTUN_VERSION@`, `@PHANTUN_SHA256@`,
`@PKG_RELEASE@`) into `<sdk>/package/phantun/Makefile`. Never pass these as make variables: a
command-line `PKG_VERSION=` leaks into `package/kernel/linux` and changes `kmod-nf-conntrack`.
Recipe rules: `DEPENDS:=+kmod-nf-conntrack` (also feeds the SDK's dependency check), no
`AUTOLOAD`, no `KCONFIG`; `Build/Prepare` unpacks the tarball, which has no top-level directory;
`Build/Configure` runs the shipped `configure` with `ARCH`/`CROSS_COMPILE` exported so the probes
use the target toolchain.

`build-one.sh --item-json '<plan item>' --out DIR [--work DIR] [--cache DIR]` (or one flag per
field; see the script header). Steps:

1. Validate every input strictly; refuse root; work dir without whitespace.
2. Download the SDK from the distribution's hosts in order and verify the pinned sha256. A transfer
   that breaks, or stays below a speed floor for 30 s, is resumed from the next host; the floor
   starts at 1 MiB/s and drops fourfold per round over the hosts, to 1 KiB/s. A host that answers
   404 or completes a file with another sha256 is not asked again; no host left → failure.
   `--cache` keeps verified SDK/source tarballs between local runs.
3. Extract (`tar --zstd --strip-components=1`), delete the tarball.
4. Identity: `include/kernel.mk` fallback hash == pinned vermagic, single
   `build_dir/target-*/linux-*/linux-<v>` with `<v>` == pinned linux version.
5. Fetch and verify `phantun-dkms_<v>.tar.gz` into `sdk/dl/`, render the recipe.
6. Trim prompt-less kmod defaults from `Config-build.in`, write a minimal `.config`
   (`CONFIG_PACKAGE_kmod-phantun=m`, `CONFIG_ALL_KMODS` and `CONFIG_AUTOREMOVE` unset),
   `make defconfig`. No `scripts/feeds`, no `NO_DEPS=1`.
7. `make package/phantun/compile -j$(nproc) V=s` → `compile.log`.
8. Checks: exactly one `kmod-phantun-<apkver>.apk`; `apk adbdump` shows name, version, arch and
   depends exactly `kernel=<v>~<vermagic>-r<rel>` + `kmod-nf-conntrack`, and contains
   `lib/modules/<v>/phantun.ko`; `compile.log` has no `undefined!` and no `WARNING: modpost:`
   other than `missing MODULE_DESCRIPTION() in phantun.o` (expected on ≥ 6.18:
   `CONFIG_MODULE_STRIPPED` compiles the description away).
9. `--out`: the APK, `build.json` (item, APK sha256/size, packaged `phantun.ko` sha256, times,
   run URL), `config.h`, `config.log`; `compile.log.tail` on failure.

Exit status 0 on success, anything else is a failure. Never publish anything else from the SDK's
`bin/` (it repackages `kernel`/`kmod-nf-conntrack` and signs with a throwaway `private-key.pem`). A
build takes ~30 s after the SDK download.

Reference results (useful to detect pipeline drift): OpenWrt 25.12.6 `mediatek/filogic` with
phantun-dkms 0.6.0 → packaged `phantun.ko` sha256
`893bf0f13d2203c7f8f63b6d9725b61315be4abf38a14e800bd70c1b5576ec73`; with 0.6.0.1 → APK sha256
`053f72f23fa36ab6ce80b16c832416ffd53009652569c3faebf074ff62ec0993`, `phantun.ko`
`e172e0d41f8cf5befd7a397e4dd353ff72087cf9bfb01d9fcd217c39b200175f`. ImmortalWrt 25.12.2
`mediatek/filogic` with 0.6.0.1 → APK sha256
`f8343fb7fc54815d70aa5e1c7129b773c8edc68c11e465ab296e157ae4c70151`, `phantun.ko`
`128fc42e6fa69e61dec05b429a2160bae10948b384f7ef8463e0db3b64773e92`.

## `scripts/smoke-x86.py`

For `x86/64` items, after a successful build: downloads the distribution's stock
`<distro>-<ver>-x86-64-generic-ext4-combined.img.gz` (verified against the signature-verified
`sha256sums`), signs the APK and indexes it with a throwaway key using the SDK's
`staging_dir/host/bin/apk`, attaches `repo/` + key as a read-only tar disk, boots
`qemu-system-x86_64 [-enable-kvm -cpu host] -m 512 -smp 2 -nographic -no-reboot -nic none` and
drives the console with `pexpect` (prompt `root@[^:\r\n]*:[^#\r\n]*# `): `apk list -I kernel`
must equal the pin, then `apk add --no-network --repository …/packages.adb kmod-phantun`,
`insmod phantun managed_local_ports=51820` (not `modprobe`), `/proc/modules`, parameter readback,
`rmmod`, `apk del` + `apk add --no-network …/<apk>` (standalone, trusted by the APK's own
signature), and no `BUG|Oops|WARNING|Call Trace` in the dmesg lines since `insmod`. ~30 s with
KVM.

## Feed (`gh-pages`)

```
index.html, phantun-openwrt.pem, manifest.json, pages-state.json
releases/<ver>/targets/<t>/<s>/kmods/<kernel-id>/{packages.adb,kmod-phantun-<apkver>.apk}             OpenWrt
immortalwrt/releases/<ver>/targets/<t>/<s>/kmods/<kernel-id>/{packages.adb,kmod-phantun-<apkver>.apk} ImmortalWrt
```

The path suffix after the distribution prefix equals the router's own `distfeeds.list` kmods line
(official host or mirror), which is what the README's `sed` relies on; the README's `grep` on
`DISTRIB_ID='ImmortalWrt'` in `/etc/openwrt_release` picks the prefix (mirror host names do not
reliably name the distribution). Each kmods directory holds exactly one signed APK and its signed
index.

`manifest.json` (schema 3) = `{"schema", "pubkey_sha256" (sha256 of the PEM everything is signed
for), "entries"}` with one entry per APK: `distro`, `series`, `version`, `target`, `kernel`,
`arch`, `version_code`, `phantun_version`, `pkg_release`, `path`, `apk_sha256` and `apk_size`
(the published, signed file), `unsigned_sha256` (the reproducible build output; the published file
is that APK with a signature added and recompressed by our apk-tools, so its content without
signatures and compression is identical: `apk adbsign --allow-untrusted --reset-signatures
--compression none` on both), `built_at`, `run_url`. It is the record of what is built (`plan`
diffs against it) and, with the orphan `gh-pages`, the audit trail. Schema 2 (OpenWrt only) had
`channel` (`release`/`snapshot`) instead of `distro`; `common.manifest_entries` reads its release
entries as OpenWrt's and returns its SNAPSHOT entries for deletion.

`pages-state.json` = `{"content_sha256": sha256 over sorted "<path>\0<file sha256>\n" of every
other file}`: the deploy job's "is the live site current?" token.

### Feed page (`web/`, `scripts/webpage.py`)

`index.html` is one self-contained file: `webpage.py` fills the `@NAME@` placeholders of
`web/index.html` (a placeholder the renderer does not know, or one it fills that the template
lacks, is an error) and inlines `web/style.css` and `web/script.js` unminified. No external
resources: system fonts only (`system-ui`, `ui-monospace`), icons are inline SVG symbols. The
setup commands are literal in the template, HTML-escaped; only the key sha256 is filled in.

- Tables are generated from the manifest entries: one group per (distribution, point release),
  OpenWrt first, newest point release first. Above 1080 px they are tables; below, each row is a
  card.
- Targets section: one tile per entry of `matrix.json`'s `targets` (the only source; arch from the
  manifest, "no packages yet" without entries) and a link to open an issue for a missing one. The
  filter has two states: all targets selected (initial) or exactly one. Clicking a tile selects only
  it; clicking the selected tile or "Show all targets" selects all again. With one selected, only
  its table rows are shown, groups left empty are hidden, and the section says so when nothing
  is left. The state is not saved.
- Theme: light and dark palettes are CSS variables on `:root` and `:root[data-theme="dark"]`. The
  script runs in `<head>` and sets `data-theme` before the first paint: the choice saved in
  `localStorage["theme"]` by the top-right toggle, else the browser's `prefers-color-scheme`
  (followed live until the user picks). Without JavaScript the page is light and the toggle and
  copy button are hidden.
- Deterministic like every generated file. Preview locally:
  `curl -fsSo work/manifest.json https://bjin.github.io/phantun-dkms-openwrt/manifest.json &&
  python3 scripts/webpage.py --manifest work/manifest.json --out work/index.html` (PR CI renders
  the published manifest the same way; a schema-2 one lists its OpenWrt release entries).

### `scripts/publish.py`

Inputs: `matrix.json`, the current tree (exported from `gh-pages`), the plan items and the build
artifacts (`item.json`, `status`, and on success `build.json` + APK). Steps:

1. Abort if any item of the run is not `ok` (publishing is all-or-nothing).
2. Sign every APK (sha256 checked against `build.json`, item checked against the plan) into
   place with `apk adbsign --allow-untrusted --reset-signatures --sign-key`; an entry with the same
   key is replaced. `adbsign` recompresses the whole file (the bytes change when the SDK's zlib
   differs from ours) and exits 0 even when it fails, so the result is checked instead:
   `apk --root <tmp> verify` with only our public key in `<tmp>/etc/apk/keys/`, and its content
   without signatures and compression must equal the build output's.
3. **Retention** (a storage cap, never a reason to build): delete entries whose (phantun version,
   pkg_release) differs from the matrix, whose series is no longer in the distribution's
   `matrix.releases`, or whose target is no longer listed; then per (distribution, series) keep
   only the newest `retain_point_releases` point releases present in the feed (point releases
   outside the build window stay published under this cap). A schema-2 manifest's SNAPSHOT
   entries are deleted.
4. If the manifest's `pubkey_sha256` differs from the public key (rotation, or a schema-1 feed with
   unsigned APKs), re-sign every kept APK the same way (a schema-1 `apk_sha256` is the unsigned
   hash).
5. Remove emptied directories; re-sign `packages.adb` **only** in directories whose APK set changed
   (ECDSA signatures are randomized; re-signing everything would change the tree on every run), or
   in every directory after step 4. The index is built from the signed APKs (it records their
   size) and checked with `apk --root <tmp> verify`.
6. Write `manifest.json`, `index.html` (`webpage.py`), `phantun-openwrt.pem`, `pages-state.json` —
   deterministic (no timestamps), so an unchanged input gives a byte-identical tree.
7. Sanity: APKs on disk == manifest (paths and sha256), exactly one APK + index per kmods
   directory, no stray files, total < 500 MB.

`apk` here is apk-tools v3.0.5 (commit `b5a31c0d865342ad80be10d68f1bb3d3ad9b0866`, the version
OpenWrt 25.12.6 and ImmortalWrt 25.12.2 use) built from source with meson and cached by commit; it
is cloned from the GitHub mirror `alpinelinux/apk-tools` because gitlab.alpinelinux.org rejects
GitHub runners (HTTP 418). Ubuntu's `apk-tools` is v2 and has no `mkndx`.

## CI (`.github/workflows/ci.yml`)

| Event | Effect |
|---|---|
| `schedule` 04:23 UTC daily | `bump`, build, publish, deploy |
| `workflow_dispatch` (`bump`, `force_deploy`) | `bump=false` runs `fill` only; `force_deploy` redeploys gh-pages |
| `push` to `master` touching `matrix.json`, `openwrt/**`, `scripts/**`, `keys/**`, `web/**`, the workflow | `fill`, build missing, publish, deploy |
| `push` to `master` touching only `web/**` and `scripts/webpage.py` | site-only: no `fill`, no builds; publish re-renders `index.html`, deploy |
| `pull_request` (same paths) | validate, test-build, render the page; never publish |

```mermaid
flowchart LR
  bump["bump (not PR; skipped steps on a site-only push)<br/>bump or fill → validate --complete<br/>commit matrix.json to master"] --> plan
  plan["plan<br/>items = desired − manifest<br/>PR: structure → fill --in-memory → complete → plan --pr-base"] --> build
  build["build (matrix, fail-fast off, ≤20 parallel)<br/>build-one.sh (+ smoke-x86.py)<br/>artifact build-&lt;id&gt;"] --> publish
  publish["publish (not PR)<br/>publish.py → orphan commit → force-push gh-pages"] --> deploy
  deploy["deploy (always, not PR)<br/>live pages-state.json ≠ gh-pages? → deploy-pages → verify"] --> report
  report["report (always)<br/>summary; fail on failed jobs"]
```

- Pushes made with `GITHUB_TOKEN` (bump commit, gh-pages) do not trigger workflows: no loops;
  the bump commit and its build happen in the same run.
- Site-only push: the `bump` job diffs `github.event.before..github.sha`; if every changed path is
  under `web/` or is `scripts/webpage.py`, it skips fill/validate/commit and `plan` runs with
  `--site-only`, so the run builds nothing (not even items still missing from an earlier failed
  run) and `publish` adds no APK: it re-renders the page. An unknown `before` (new branch, force
  push) means a full run. Schedule and dispatch runs are always full.
- Failure policy: any failed item fails `build`, so `publish` does not run and Pages is unchanged;
  the next run retries everything missing. A build job normally takes 1–3 min; it times out after
  30 min, so a runner stuck in `apt-get` fails the run instead of holding it for hours.
- Deploy is decoupled from publishing: it runs on every non-PR run, compares the live
  `pages-state.json` (cache-busting query, `Cache-Control: no-cache`) with `gh-pages` HEAD and
  deploys `git archive gh-pages` if they differ (or `force_deploy`), then polls up to 10 min
  until the live file matches. A failed or cancelled deployment therefore heals on the next run.
  The `github-pages` environment only allows `master`.
- Build volume: only `desired − manifest`; nothing published is rebuilt. A new point release
  builds once per target; a phantun-dkms release or `pkg_release` change rebuilds
  `build_point_releases` × targets × series of both distributions. There is no "rebuild all"
  switch.
- Secrets: `APK_SIGNING_KEY` (EC P-256 private key PEM) is only exposed to `publish`, never to
  build jobs (which run SDK and phantun-dkms code). Fork PRs get no secrets and never publish; never
  use `pull_request_target` with a PR checkout.
- Third-party actions are pinned by commit SHA.

## Setup (done once)

- Repository public (free runners); default branch `master`; Pages source "GitHub Actions";
  `master` unprotected or with a bypass for the bump push; `gh-pages` must allow force pushes.
- Signing key:
  `openssl ecparam -name prime256v1 -genkey -noout -out phantun-openwrt.key` and
  `openssl ec -in phantun-openwrt.key -pubout -out keys/phantun-openwrt.pem`; private key into the
  `APK_SIGNING_KEY` secret plus an offline backup, never committed; publish the PEM's sha256 in
  the README. Rotation: update the `APK_SIGNING_KEY` secret and commit the new public key; the
  push run's `plan` sees the manifest's `pubkey_sha256` differ and `publish` re-signs every APK
  and index. Tell users to install the new key.
- OpenWrt key: compare the fingerprint of `keys/openwrt-*.asc` with openwrt.org's signatures page
  before replacing it. When OpenWrt rotates keys, `gpgv` fails and `bump` stops until `keys/` is
  updated.
- ImmortalWrt keys: when a new series appears, `bump` skips it with a notice until its key is
  committed as `keys/immortalwrt-<series>-<keyid>.pub`. Take `usign/<keyid>` from
  `github.com/immortalwrt/keyring` at the commit that ImmortalWrt's
  `package/system/openwrt-keyring/Makefile` on the series' `openwrt-<series>` branch pins, and check
  its comment names that series' release builds.

## Rollout

Phases 1 and 2 completed on 2026-10-20. New targets go through targets-only PRs.

- **Phase 1**: OpenWrt 25.12.6 × `mediatek/filogic` only, phantun-dkms 0.6.0.1, everything held,
  `build_point_releases` 1, until the maintainer verified the package on real hardware.
- **Phase 2**: OpenWrt point-release tracking (`build_point_releases: 2`), phantun tracking, the
  targets `x86/64`, `ramips/mt7621`, `ath79/generic`, `qualcommax/ipq807x`, `mediatek/mt7622`,
  `ipq40xx/generic`, `qualcommax/ipq50xx`, `bcm27xx/bcm2712`, `rockchip/armv8`, and SNAPSHOT.
  Next in line: `qualcommax/ipq60xx`, `ramips/mt7620`, `ramips/mt76x8`, `bcm27xx/bcm2711`,
  `ipq40xx/chromium`, `armsr/armv8`.
- **Phase 3**: SNAPSHOT dropped, ImmortalWrt stable releases added for the same targets (matrix
  schema 2, manifest schema 3). ImmortalWrt 25.12.2 `mediatek/filogic` and `x86/64` were built and
  smoke-tested locally before; its packages have not been tested on real hardware yet.

## Local development

Requirements: Linux x86_64, non-root, Python 3, `gpgv`, `openssl` (≥ 3.0, for Ed25519), `curl`,
`zstd`, and the SDK host tools (Ubuntu: `build-essential gawk gettext libncurses-dev python3 rsync
unzip wget file zstd bzip2 perl`); `qemu-system-x86` + `python3-pexpect` for the smoke test;
`meson ninja-build libssl-dev zlib1g-dev pkg-config` to build apk-tools. `work/` and `out/` are
git-ignored.

A CI-like environment:

```sh
cat > Dockerfile <<'EOF'
FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates build-essential gawk gettext libncurses-dev python3 rsync unzip wget file zstd \
    bzip2 perl curl git gpgv openssl qemu-system-x86 python3-pexpect meson ninja-build \
    libssl-dev zlib1g-dev pkg-config && rm -rf /var/lib/apt/lists/*
RUN userdel -r ubuntu; useradd -m -u 1000 runner
USER runner
EOF
docker build -t phantun-openwrt-ci .
docker run --rm -v "$PWD:$PWD" -w "$PWD" phantun-openwrt-ci scripts/build-one.sh …
```

Where the CI hosts are slow, download the SDK from a nearby mirror into the `--cache` directory
first; `build-one.sh` uses a cached file only if it matches the pinned sha256.

Typical checks:

```sh
python3 scripts/matrix.py validate --structure
python3 scripts/matrix.py fill --in-memory --out work/filled.json
python3 scripts/matrix.py validate --complete --matrix work/filled.json
python3 scripts/matrix.py plan --matrix work/filled.json --manifest <(echo '{"entries":[]}')
scripts/build-one.sh --item-json "$(python3 scripts/matrix.py plan --matrix work/filled.json \
    --manifest <(echo '{"entries":[]}') | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin)["items"][0]))')" \
    --out work/out --work work/build --cache work/cache
python3 scripts/smoke-x86.py --distro openwrt --version 25.12.6 --kernel <pin kernel> \
    --apk work/out/kmod-phantun-*.apk --apk-bin work/build/sdk/staging_dir/host/bin/apk \
    --work work/smoke --log work/smoke/console.log
python3 scripts/publish.py --matrix matrix.json --pages work/pages --items items.json \
    --artifacts work/artifacts --signing-key test.key --pubkey test.pem --apk work/apk-tools/bin/apk
python3 scripts/webpage.py --manifest work/pages/manifest.json --out work/index.html
actionlint .github/workflows/ci.yml && shellcheck scripts/build-one.sh
```

`smoke-x86.py` reuses `<work>/<distro>-<ver>-x86-64-generic-ext4-combined.img.gz` when its sha256
matches; put a mirror download there to skip the official host.

apk-tools for `publish.py`:

```sh
git clone --depth 1 --branch v3.0.5 https://github.com/alpinelinux/apk-tools.git work/apk-tools-src
cd work/apk-tools-src && meson setup build --prefix="$PWD/../apk-tools" -Ddefault_library=static \
  -Dcrypto_backend=openssl -Ddocs=disabled -Dhelp=disabled -Dlua=disabled -Dpython=disabled \
  -Dtests=disabled -Dzstd=disabled && ninja -C build && meson install -C build
```

Synthetic APKs for publish tests: `apk mkpkg --info name:kmod-phantun --info version:<v>
--info arch:<arch> --info "depends:kernel=<v>~<hash>-r1 kmod-nf-conntrack" --files <dir>
--output <file>.apk`.

## Caveats

SDK pitfalls:

- `Config-build.in` turns the buildbot's package selection into prompt-less `default m/y`;
  `make defconfig` re-enables ~1080 kmods regardless of `.config`. Without the trim (step 6) the
  build first recompiles all kmods (~9 min instead of ~30 s); the resulting `phantun.ko` is
  identical either way.
- `NO_DEPS=1` breaks the dependency check (`.provides` never generated). Don't run
  `scripts/feeds update` (slow, network, unnecessary).
- `openwrt/gh-action-sdk` and `ghcr.io/openwrt/sdk:<arch>-<ver>` arch-alias tags map to an arbitrary
  target's SDK: fine for userspace, wrong for kmods. Use the per-target tarballs.
- `make defconfig` prints Kconfig warnings and an `openssl.cnf` message: harmless; so are the
  ImmortalWrt SDK's "has a dependency on '…-firmware', which does not exist" warnings.
- `configure` probes see only `ARCH`/`CROSS_COMPILE` plus the kernel's `CONFIG_WERROR`; the real
  build uses the SDK's `KERNEL_MAKE_FLAGS`.
- SDK names carry the GCC version: always take the file name from `sha256sums`.
- SDK host tools are prebuilt by the upstream buildbot; a future SDK needing a newer host glibc
  would break builds loudly.

Upstream timing:

- `.versions.json` is unsigned and may list a version before all targets are uploaded (handled by
  the completeness rule). ImmortalWrt uploaded 25.12.2's SDKs over about a day.
- `downloads.immortalwrt.org` is a single server (no CDN); `immortalwrt.kyarucloud.moe` is the
  fallback.
- After a phantun-dkms bump, old point releases outside the build window lose their packages
  (accepted to bound runner usage).
- A target can disappear or be renamed in a new series (pin `null`); update `targets` by hand.
- Upstream re-spins of a release (sha256 changed) fail validation instead of being re-pinned.
- phantun-dkms's own CI publishes GitHub releases as pre-releases; `bump` only sees a release once
  the maintainer marks it stable. A replaced asset with the same version is an error.

phantun-dkms compatibility:

- Every `configure` probe must compile warning-free under `-Werror`, use what it defines, and log
  to `config.log`; v0.6.0's `timer_container_of` probe did not and broke on kernels ≥ 6.16
  (fixed in `bfaa751`, released in 0.6.0.1).
- Supported kernels 5.10–7.2.
- 32-bit MIPS targets built without 64-bit division helpers; the `undefined!` check guards a
  regression.

Runtime on the router:

- `modprobe` (ubox) does not pass parameters; `insmod phantun <params>` does.
- Default `ip_families=both` registers IPv4 and IPv6 hooks; stock kernels have `CONFIG_IPV6=y`.
- `CONFIG_MODULE_STRIPPED` removes descriptions; `modinfo phantun` shows little.
- ImmortalWrt default images add `kmod-nft-fullcone` and other netfilter extras to OpenWrt's.

GitHub platform:

- 256 jobs per matrix, 20 concurrent jobs (Free), 6 h per job; standard runners are free for
  public repos.
- Scheduled workflows are disabled after 60 days without repository activity; re-enable if the
  repository goes quiet. Failure emails go to whoever last edited the cron line.
- `GITHUB_TOKEN` cannot modify `.github/workflows/*` (bump never does). The bump push can race a
  human push: one `pull --rebase`, then fail; the next run retries.
- Pages: ~10 min CDN caching (APK names are versioned, so a retry fixes a stale edge), 1 GB site
  limit, 100 GB/month soft bandwidth.
