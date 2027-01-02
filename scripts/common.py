"""Shared helpers for matrix.py, publish.py and smoke-x86.py (Python 3 stdlib only)."""

from __future__ import annotations

import base64
import copy
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
KEYS_DIR = REPO_ROOT / "keys"
OPENWRT_KEY = KEYS_DIR / "openwrt-8A8BC12F46B836C0F9CDB36F1D53D1877742E911.asc"
APK_PUBKEY = KEYS_DIR / "phantun-openwrt.pem"

SCHEMA = 2
MANIFEST_SCHEMA = 3
MIN_SERIES = (25, 12)
MAX_ITEMS = 256

TARGET_RE = re.compile(r"^[a-z0-9_-]+/[a-z0-9_-]+$")
SERIES_RE = re.compile(r"^\d{2}\.\d{2}$")
POINT_RE = re.compile(r"^\d{2}\.\d{2}\.\d+$")
KERNEL_RE = re.compile(r"^(\d+\.\d+\.\d+)-(\d+)-([0-9a-f]{32})$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PHANTUN_VERSION_RE = re.compile(r"^\d+(\.\d+)*$")
PIN_FIELDS = ("sdk", "sdk_sha256", "kernel", "arch", "version_code")


@dataclass(frozen=True)
class Distro:
    """An upstream whose official release SDKs we build with (DEVELOPMENT.md, "Distributions")."""

    name: str  # matrix.json and manifest key; prefix of upstream SDK and image file names
    title: str
    feed_prefix: str  # path of its feed below the Pages root
    # Download roots holding releases/<version>/: the official host first, then mirrors with a
    # global CDN or in the US (close to GitHub runners). Keep in sync with build-one.sh.
    hosts: tuple[str, ...]
    capped: bool  # the official host is bandwidth-capped: large files come from the mirrors first
    archive: str | None  # where old releases move; never asked for .versions.json
    # "gpg": sha256sums.asc, signed with OPENWRT_KEY; "usign": sha256sums.sig, signed with the
    # series' key keys/<name>-<series>-<keyid>.pub.
    signature: str


DISTROS = (
    Distro("openwrt", "OpenWrt", "",
           ("https://downloads.openwrt.org", "https://mirrors.cicku.me/openwrt",
            "https://openwrt.pixeldeck.net"),
           True, "https://archive.openwrt.org", "gpg"),
    Distro("immortalwrt", "ImmortalWrt", "immortalwrt/",
           ("https://downloads.immortalwrt.org", "https://immortalwrt.kyarucloud.moe"),
           False, None, "usign"),
)
DISTRO = {d.name: d for d in DISTROS}


class Fatal(Exception):
    """Unrecoverable error; the command must fail."""


class BadSignature(Fatal):
    """Upstream's sha256sums could not be verified: never treated as "not uploaded yet"."""


class NotFound(Exception):
    """HTTP 404."""


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def notice(msg: str) -> None:
    prefix = "::notice::" if os.environ.get("GITHUB_ACTIONS") == "true" else "notice: "
    print(prefix + msg, file=sys.stderr, flush=True)


def warning(msg: str) -> None:
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else "warning: "
    print(prefix + msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- HTTP


def _request(url: str, method: str, headers: dict | None) -> urllib.request.Request:
    req = urllib.request.Request(url, method=method)
    req.add_header("User-Agent", "phantun-dkms-openwrt")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    return req


def http_get(url: str, *, headers: dict | None = None, method: str = "GET",
             attempts: int = 5, timeout: int = 60) -> bytes:
    """GET with retries/backoff and byte-range resume. 404 raises NotFound; other 4xx raise Fatal."""
    delay = 2.0
    buf = bytearray()
    etag: str | None = None
    total: int | None = None
    stalled = 0
    for attempt in range(1, 65):
        prev_len = len(buf)
        req_headers = dict(headers or {})
        if method == "GET" and buf:
            req_headers["Range"] = f"bytes={len(buf)}-"
            if etag and not etag.startswith("W/"):
                req_headers["If-Range"] = etag
        try:
            with urllib.request.urlopen(_request(url, method, req_headers), timeout=timeout) as resp:
                if resp.status == 206:
                    cr = (resp.headers.get("Content-Range") or "").strip()
                    m = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", cr)
                    if (not m or int(m.group(1)) != len(buf)
                            or int(m.group(2)) < int(m.group(1))
                            or int(m.group(2)) >= int(m.group(3))
                            or (total is not None and int(m.group(3)) != total)):
                        buf.clear()
                        etag = None
                        total = None
                        raise http.client.HTTPException(f"bad Content-Range {cr!r}")
                    end = int(m.group(2)) + 1
                    total = int(m.group(3))
                else:
                    buf.clear()
                    etag = resp.headers.get("ETag")
                    total = resp.length if method != "HEAD" else None
                    end = total
                while chunk := resp.read(1 << 16):
                    buf.extend(chunk)
                if method != "HEAD" and resp.length:
                    raise http.client.IncompleteRead(b"", resp.length)
                if end is not None and len(buf) > end:
                    buf.clear()
                    etag = None
                    total = None
                    raise http.client.HTTPException(f"read {len(buf)} > {end} bytes")
                if total is not None and len(buf) < total:
                    raise http.client.IncompleteRead(b"", total - len(buf))
                return bytes(buf)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise NotFound(url) from None
            if e.code == 416 and buf:
                buf.clear()
                etag = None
                total = None
                err = "HTTP 416"
            elif e.code < 500 and e.code != 429:
                raise Fatal(f"{method} {url}: HTTP {e.code}") from None
            else:
                err = f"HTTP {e.code}"
        except (urllib.error.URLError, http.client.HTTPException,
                TimeoutError, ConnectionError, OSError) as e:
            err = str(e)
        if len(buf) > prev_len:
            stalled = 0
            delay = 2.0
        else:
            stalled += 1
        if stalled >= attempts or attempt == 64:
            raise Fatal(f"{method} {url}: {err} (after {attempt} attempts)")
        log(f"{method} {url}: {err} ({len(buf)} bytes); retry {attempt} in {delay:.0f}s")
        time.sleep(delay)
        if stalled:
            delay = min(delay * 2, 16.0)
    raise AssertionError("unreachable")


def http_exists(url: str) -> bool:
    try:
        http_get(url, method="HEAD")
        return True
    except NotFound:
        return False


def http_download(url: str, dest: Path, *, headers: dict | None = None) -> str:
    """Download to dest (retrying); returns sha256 hex."""
    data = http_get(url, headers=headers, timeout=600)
    dest.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- versions


def version_key(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def series_of(point: str) -> str:
    return ".".join(point.split(".")[:2])


# --------------------------------------------------------------------------- signatures


def dearmor(armored: str) -> bytes:
    lines = armored.strip().splitlines()
    try:
        start = next(i for i, l in enumerate(lines) if l.startswith("-----BEGIN PGP PUBLIC KEY BLOCK"))
        end = next(i for i, l in enumerate(lines) if l.startswith("-----END PGP PUBLIC KEY BLOCK"))
    except StopIteration:
        raise Fatal("malformed armored key") from None
    body = lines[start + 1:end]
    while body and body[0].strip():  # armor headers
        if ":" not in body[0]:
            break
        body.pop(0)
    data = [l.strip() for l in body if l.strip() and not l.startswith("=")]
    return base64.b64decode("".join(data))


def gpg_verify(signature: bytes, data: bytes, what: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        keyring = Path(tmp, "openwrt.gpg")
        keyring.write_bytes(dearmor(OPENWRT_KEY.read_text()))
        sig = Path(tmp, "sig.asc")
        sig.write_bytes(signature)
        dat = Path(tmp, "data")
        dat.write_bytes(data)
        r = subprocess.run(["gpgv", "--keyring", str(keyring), str(sig), str(dat)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise BadSignature(f"gpgv failed for {what}:\n{r.stderr}")


# DER SubjectPublicKeyInfo header of a raw 32-byte Ed25519 public key.
ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")


def usign_key(distro: str, series: str) -> Path | None:
    """keys/<distro>-<series>-<keyid>.pub, the usign key upstream signs the series' releases with."""
    keys = sorted(KEYS_DIR.glob(f"{distro}-{series}-*.pub"))
    if len(keys) > 1:
        raise Fatal(f"several usign keys for {distro} {series}: {[k.name for k in keys]}")
    return keys[0] if keys else None


def trusts(distro: str, series: str) -> bool:
    """Whether a key to verify the series' sha256sums is vendored in keys/."""
    return DISTRO[distro].signature == "gpg" or usign_key(distro, series) is not None


def usign_blob(text: str, size: int, what: str) -> bytes:
    """A usign (signify) file: an "untrusted comment:" line, then base64 of "Ed", the 8-byte key id
    and size payload bytes (public key 32, signature 64)."""
    lines = text.strip().splitlines()
    try:
        if len(lines) != 2 or not lines[0].startswith("untrusted comment:"):
            raise ValueError
        blob = base64.b64decode(lines[1], validate=True)
    except ValueError:
        raise BadSignature(f"{what}: malformed usign file") from None
    if len(blob) != 10 + size or blob[:2] != b"Ed":
        raise BadSignature(f"{what}: malformed usign file")
    return blob


def usign_verify(key: Path, signature: bytes, data: bytes, what: str) -> None:
    """Ed25519 check of a usign signature with openssl (the stdlib has no Ed25519)."""
    pub = usign_blob(key.read_text(), 32, str(key))
    if key.stem.rsplit("-", 1)[1] != pub[2:10].hex():
        raise BadSignature(f"{key.name}: file name does not match its key id {pub[2:10].hex()}")
    sig = usign_blob(signature.decode(errors="replace"), 64, what + ".sig")
    if sig[2:10] != pub[2:10]:
        raise BadSignature(f"{what}: signed by usign key {sig[2:10].hex()}, not {key.name}")
    with tempfile.TemporaryDirectory() as tmp:
        der, sig_file, dat = Path(tmp, "key.der"), Path(tmp, "sig"), Path(tmp, "data")
        der.write_bytes(ED25519_SPKI_PREFIX + pub[10:])
        sig_file.write_bytes(sig[10:])
        dat.write_bytes(data)
        r = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey",
                            str(der), "-rawin", "-in", str(dat), "-sigfile", str(sig_file)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise BadSignature(f"usign signature check failed for {what} ({key.name}):\n"
                               f"{r.stdout}{r.stderr}")


def parse_sha256sums(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        m = re.match(r"^([0-9a-f]{64}) \*(.+)$", line)
        if m:
            out[m.group(2)] = m.group(1)
    return out


# --------------------------------------------------------------------------- upstream


def release_roots(distro: str, *, bulk: bool = False) -> list[str]:
    """Hosts holding releases/<version>/, in the order they are tried. bulk is for large files of a
    pinned release; what decides a pin comes from the official host first, as mirrors lag."""
    d = DISTRO[distro]
    hosts = (*d.hosts[1:], d.hosts[0]) if bulk and d.capped else d.hosts
    return [*hosts, *([d.archive] if d.archive else [])]


def target_bases(distro: str, version: str, target: str, *, bulk: bool = False) -> list[str]:
    return [f"{h}/releases/{version}/targets/{target}/" for h in release_roots(distro, bulk=bulk)]


def fetch_verified_sums(distro: str, series: str, base: str) -> tuple[str, dict[str, str]]:
    what = base + "sha256sums"
    sums_raw = http_get(what)
    if DISTRO[distro].signature == "gpg":
        gpg_verify(http_get(what + ".asc"), sums_raw, what)
    else:
        key = usign_key(distro, series)
        if key is None:
            raise BadSignature(f"{what}: no keys/{distro}-{series}-<keyid>.pub to verify it with")
        usign_verify(key, http_get(what + ".sig"), sums_raw, what)
    text = sums_raw.decode()
    return text, parse_sha256sums(text)


class Upstream:
    """Fetches release pins from the distributions' download hosts, cached per process."""

    def __init__(self) -> None:
        self._pins: dict[tuple[str, str, str], dict | None] = {}

    def pin(self, distro: str, version: str, target: str) -> dict | None:
        key = (distro, version, target)
        if key not in self._pins:
            self._pins[key] = self._fetch_pin(DISTRO[distro], version, target)
        return copy.deepcopy(self._pins[key])

    def _fetch_pin(self, d: Distro, version: str, target: str) -> dict | None:
        what = f"{d.title} {version} {target}"
        last_err: Fatal | None = None
        for base in target_bases(d.name, version, target):
            try:
                profiles_raw = http_get(base + "profiles.json")
            except NotFound:
                continue
            except Fatal as e:
                last_err = e
                log(f"{what}: {e}; trying next mirror")
                continue
            try:
                return self._fetch_pin_from(d, base, version, target, profiles_raw)
            except BadSignature:
                raise
            except Inconsistent as e:
                # Mirrors lag the official host; the next run checks again.
                raise Fatal(str(e)) from None
            except (NotFound, Fatal) as e:
                last_err = e if isinstance(e, Fatal) else Fatal(f"GET {e}: 404")
                log(f"{what}: {last_err}; trying next mirror")
        if last_err is not None:
            raise last_err
        log(f"{what}: profiles.json 404 -> target absent")
        return None

    def _fetch_pin_from(self, d: Distro, base: str, version: str, target: str,
                        profiles_raw: bytes) -> dict:
        what = f"{d.title} {version} {target}"
        _, sums = fetch_verified_sums(d.name, series_of(version), base)
        sdk_lines = [(h, n) for n, h in sums.items()
                     if re.fullmatch(rf"{d.name}-sdk-[^/]+\.Linux-x86_64\.tar\.zst", n)]
        if len(sdk_lines) != 1:
            raise Fatal(f"{what}: expected exactly one SDK in {base}sha256sums, found {len(sdk_lines)}")
        sdk_sha, sdk = sdk_lines[0]
        got = hashlib.sha256(profiles_raw).hexdigest()
        profiles_signed = sums.get("profiles.json") == got
        p = json.loads(profiles_raw)
        lk = p["linux_kernel"]
        kernel = f"{lk['version']}-{lk['release']}-{lk['vermagic']}"
        if not KERNEL_RE.match(kernel):
            raise Fatal(f"{what}: malformed kernel identity {kernel!r}")
        if p.get("target") != target:
            raise Fatal(f"{what}: profiles.json target is {p.get('target')!r}")
        if p.get("version_number") != version:
            raise Inconsistent(f"{what}: profiles.json version_number is {p.get('version_number')!r}")
        arch, version_code = p.get("arch_packages"), p.get("version_code")
        if not arch or not version_code:
            raise Fatal(f"{what}: profiles.json lacks arch_packages/version_code")
        adb = f"kmods/{kernel}/packages.adb"
        if adb not in sums:
            raise Inconsistent(f"{what}: {adb} not listed in sha256sums")
        if not http_exists(base + adb):
            raise Inconsistent(f"{what}: {base}{adb} missing")
        # Upstream uploads release metadata and SDKs separately; a pin whose SDK is not there yet
        # would fail its build and so block the whole run's publish.
        if not http_exists(base + sdk):
            raise Inconsistent(f"{what}: {base}{sdk} not uploaded yet")
        if not profiles_signed:
            # Upstream rewrote a release's profiles.json without re-signing sha256sums (OpenWrt
            # 25.12.6 qualcommax/ipq50xx, 2026-10-20). Accept it only when the signed files confirm
            # its kernel identity and version_code; its arch is checked by build-one.sh against the
            # APK that the verified SDK builds.
            kmods = sorted({n.split("/")[1] for n in sums if re.fullmatch(r"kmods/[^/]+/packages\.adb", n)})
            buildinfo = http_get(base + "version.buildinfo")
            if sums.get("version.buildinfo") != hashlib.sha256(buildinfo).hexdigest():
                raise Fatal(f"{what}: neither profiles.json nor version.buildinfo match verified sha256sums")
            signed_code = buildinfo.decode().strip()
            if kmods != [kernel] or signed_code != version_code:
                raise Fatal(f"{what}: unsigned profiles.json ({kernel}, {version_code}) disagrees with "
                            f"signed sha256sums kmods {kmods} / version.buildinfo {signed_code!r}")
            notice(f"{what}: profiles.json sha256 {got} is not in the signed sha256sums; kernel and "
                   f"version_code confirmed by signed files, arch {arch} is checked by the build")
        pin = {"sdk": sdk, "sdk_sha256": sdk_sha, "kernel": kernel, "arch": arch,
               "version_code": version_code}
        log(f"{what}: {pin}")
        return pin


class Inconsistent(Exception):
    """Upstream files disagree or are missing (upload in progress)."""


def fetch_versions(distro: str) -> dict:
    last_err: Fatal | None = None
    for host in DISTRO[distro].hosts:
        try:
            return json.loads(http_get(f"{host}/.versions.json"))
        except (NotFound, Fatal) as e:
            last_err = e if isinstance(e, Fatal) else Fatal(f"{host}/.versions.json: 404")
            log(f"{last_err}; trying next mirror")
    assert last_err is not None
    raise last_err


def fetch_release_targets(distro: str, version: str) -> set[str] | None:
    """Targets listed in the release's .targets.json; None if not (yet) published."""
    last_err: Fatal | None = None
    for host in release_roots(distro):
        try:
            return set(json.loads(http_get(f"{host}/releases/{version}/.targets.json")))
        except NotFound:
            continue
        except Fatal as e:
            last_err = e
            log(f"{e}; trying next mirror")
    if last_err is not None:
        raise last_err
    return None


# --------------------------------------------------------------------------- matrix


def load_json(path: str | Path):
    with open(path) as f:
        return json.load(f)


def _ordered(d: dict, first: tuple[str, ...]) -> dict:
    out = {k: d[k] for k in first if k in d}
    for k in sorted(d):
        if k not in out:
            out[k] = d[k]
    return out


def canonical_pin(pin: dict | None) -> dict | None:
    return None if pin is None else _ordered(pin, PIN_FIELDS)


def canonical_matrix(m: dict) -> dict:
    out = _ordered(m, ("schema", "phantun", "policy", "targets", "releases"))
    if isinstance(m.get("phantun"), dict):
        out["phantun"] = _ordered(m["phantun"], ("version", "tarball_sha256", "pkg_release", "hold"))
    if isinstance(m.get("policy"), dict):
        out["policy"] = _ordered(m["policy"], ("hold_releases", "build_point_releases",
                                               "retain_point_releases"))
    if isinstance(m.get("releases"), dict):
        out["releases"] = {d: _canonical_series(series) if isinstance(series, dict) else series
                           for d, series in _ordered(m["releases"], tuple(DISTRO)).items()}
    return out


def _canonical_series(series: dict) -> dict:
    rel = {}
    for s in sorted(series, key=_safe_version_key, reverse=True):
        points = series[s]
        if isinstance(points, dict):
            rel[s] = {}
            for p in sorted(points, key=_safe_version_key, reverse=True):
                pins = points[p]
                rel[s][p] = ({t: canonical_pin(pins[t]) if isinstance(pins[t], dict) else pins[t]
                              for t in sorted(pins)} if isinstance(pins, dict) else pins)
        else:
            rel[s] = points
    return rel


def _safe_version_key(v: str) -> tuple:
    try:
        return (0, version_key(v))
    except ValueError:
        return (1, v)


def dump_matrix(m: dict) -> str:
    return json.dumps(canonical_matrix(m), indent=2) + "\n"


def pin_equal(a: dict | None, b: dict | None) -> bool:
    if a is None or b is None:
        return a is b
    return all(a.get(k) == b.get(k) for k in PIN_FIELDS)


# --------------------------------------------------------------------------- manifest / feed


def entry_key(e: dict) -> tuple:
    """Identity of a manifest entry or plan item."""
    return (e["distro"], e["version"], e["target"], e["kernel"], e["phantun_version"],
            int(e["pkg_release"]))


def kmods_dir(distro: str, version: str, target: str, kernel: str) -> str:
    return f"{DISTRO[distro].feed_prefix}releases/{version}/targets/{target}/kmods/{kernel}"


def apk_version(kernel: str, phantun_version: str, pkg_release: int) -> str:
    m = KERNEL_RE.match(kernel)
    if not m:
        raise Fatal(f"malformed kernel identity {kernel!r}")
    linux_version = m.group(1)
    return f"{linux_version}.{phantun_version}-r{pkg_release}"


def apk_path(distro: str, version: str, target: str, kernel: str, phantun_version: str,
             pkg_release: int) -> str:
    return (f"{kmods_dir(distro, version, target, kernel)}/"
            f"kmod-phantun-{apk_version(kernel, phantun_version, pkg_release)}.apk")


def manifest_entries(manifest: dict) -> tuple[list[dict], list[dict]]:
    """(entries, discontinued) of a published manifest.json. Schema 2 (OpenWrt only, with SNAPSHOT)
    has "channel" instead of "distro": its release entries are OpenWrt's, its SNAPSHOT entries are
    returned as discontinued, for publish.py to delete."""
    entries = manifest.get("entries", [])
    if manifest.get("schema") != 2:
        return entries, []
    kept = [{"distro": "openwrt", **{k: v for k, v in e.items() if k != "channel"}}
            for e in entries if e["channel"] == "release"]
    return kept, [e for e in entries if e["channel"] != "release"]


def retention(entries: list[dict], matrix: dict) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Feed retention (DEVELOPMENT.md, "publish.py"). Returns (kept, [(deleted entry, reason)])."""
    ph = (matrix["phantun"]["version"], int(matrix["phantun"]["pkg_release"]))
    targets = set(matrix["targets"])
    retain = matrix["policy"]["retain_point_releases"]
    kept: list[dict] = []
    deleted: list[tuple[dict, str]] = []

    survivors = []
    for e in entries:
        if (e["phantun_version"], int(e["pkg_release"])) != ph:
            deleted.append((e, "phantun version/pkg_release differs from matrix"))
        elif e["series"] not in matrix["releases"][e["distro"]]:
            deleted.append((e, f"{DISTRO[e['distro']].title} series {e['series']} no longer tracked"))
        elif e["target"] not in targets:
            deleted.append((e, "target no longer listed"))
        else:
            survivors.append(e)
    by_series: dict[tuple[str, str], set[str]] = {}
    for e in survivors:
        by_series.setdefault((e["distro"], e["series"]), set()).add(e["version"])
    keep_points = set()
    for (d, _), points in by_series.items():
        keep_points.update((d, p) for p in sorted(points, key=version_key, reverse=True)[:retain])
    for e in survivors:
        if (e["distro"], e["version"]) in keep_points:
            kept.append(e)
        else:
            deleted.append((e, f"point release {e['version']} beyond the newest {retain} in the feed"))
    return kept, deleted


def sort_entries(entries: list[dict]) -> list[dict]:
    order = {d.name: i for i, d in enumerate(DISTROS)}
    return sorted(entries, key=lambda e: (order[e["distro"]], version_key(e["version"]), e["target"],
                                          e["kernel"]))


def write_github_output(pairs: dict[str, str]) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        raise Fatal("GITHUB_OUTPUT is not set")
    with open(path, "a") as f:
        for k, v in pairs.items():
            if "\n" in v:
                raise Fatal(f"multi-line output {k}")
            f.write(f"{k}={v}\n")
