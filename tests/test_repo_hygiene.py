# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Repo hygiene: no tracked secrets, no real ids, no non-allowlisted addresses or hosts, REUSE-clean,
no source-bot imports.

Secret files are matched by name only and are never opened by the scan.
"""

from __future__ import annotations

import ast
import builtins
import fnmatch
import hashlib
from collections.abc import Iterable
import ipaddress
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]

SECRET_NAMES = {".env"}
SECRET_GLOBS = (".env.*", "*.pem", "*.key", "id_rsa*")
SECRET_EXEMPT_NAMES = {".env.example"}


def is_secret(path: Path) -> bool:
    name = path.name
    if name in SECRET_EXEMPT_NAMES:
        return False
    return name in SECRET_NAMES or any(fnmatch.fnmatchcase(name, glob) for glob in SECRET_GLOBS)


def tracked_files(root: Path) -> list[Path]:
    """Paths git tracks under `root`. Lists names only; opens no file."""
    try:
        listing = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True, check=True, timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        pytest.skip("no git index")
    return [root / name for name in listing.decode("utf-8", "surrogateescape").split("\0") if name]


def test_no_secret_file_is_tracked():
    secrets = [str(p.relative_to(PROJECT)) for p in tracked_files(PROJECT) if is_secret(p)]
    assert secrets == [], f"secret files must not be tracked by git: {secrets}"


@pytest.mark.parametrize("name", [".env", ".env.local", ".env.production", "server.pem", "deploy.key",
                                  "id_rsa", "id_rsa.pub"])
def test_secret_denylist_names(name):
    assert is_secret(Path(name))


@pytest.mark.parametrize("name", [".env.example", "README.md", "pyproject.toml"])
def test_templates_and_ordinary_files_are_not_secret(name):
    assert not is_secret(Path(name))


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_hygiene_check_never_opens_secret_files(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    names = [".env", ".env.local", "key.pem", ".env.example"]
    for name in names:
        (tmp_path / name).write_text("TOKEN=placeholder\n", "utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", *names], check=True, timeout=60)

    opened: list[str] = []

    def recording(real):
        def wrapper(self, *args, **kwargs):
            opened.append(self.name)
            return real(self, *args, **kwargs)
        return wrapper

    for method in ("open", "read_text", "read_bytes"):
        monkeypatch.setattr(Path, method, recording(getattr(Path, method)))

    real_open = builtins.open

    def recording_open(file, *args, **kwargs):
        opened.append(Path(file).name)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", recording_open)

    found = sorted(p.name for p in tracked_files(tmp_path) if is_secret(p))
    assert found == [".env", ".env.local", "key.pem"]
    secret_names = {".env", ".env.local", "key.pem"}
    opened_secrets = sorted(set(opened) & secret_names)
    assert not opened_secrets, f"secret files were opened: {opened_secrets}"


# Vendored third-party code, pinned by SHA-256. A minified build may hold URLs, long digit runs or invisible characters,
# so these paths skip the digit, network and bidi scans. The denylist scan still applies to them, and the history scan
# (tools/history_scan.py) imports this same mapping. A new vendored file needs its own entry here.
VENDORED: dict[str, str] = {
    "src/lamppost_web/static/vendor/echarts.esm.min.mjs":
        "28515f26aa57f87eb1e4ed4eb446927eaf329b5f5e02b4bfd4b0264fea40d1da",
}


def _vendored(root: Path, path: Path) -> bool:
    return str(path.relative_to(root)) in VENDORED


def long_digit_offenders(root: Path) -> list[str]:
    """Tracked files under `root` that contain a 15+ digit run. Secrets are skipped before any read.

    A tracked path that is missing on disk (deleted but still tracked) or is no longer a regular
    file (e.g. now a directory) is skipped rather than read.
    """
    offenders = []
    for path in tracked_files(root):
        if is_secret(path):
            continue
        if not path.is_file():
            continue
        if _vendored(root, path):
            continue
        text = path.read_bytes().decode("utf-8", "ignore")
        if re.search(r"[0-9]{15,}", text) is not None:
            offenders.append(str(path.relative_to(root)))
    return offenders


def test_vendored_files_match_their_pins():
    for name, pin in VENDORED.items():
        digest = hashlib.sha256((PROJECT / name).read_bytes()).hexdigest()
        assert digest == pin, f"{name} does not match its pinned SHA-256"


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_vendored_exemption_skips_the_digit_network_and_bidi_scans_but_not_the_denylist(tmp_path):
    vendored = next(iter(VENDORED))
    literal = "".join(["VENDOR", "-PLANTED-", "7c2e"])
    body = "1" * 15 + "\nhttps://" + SAMPLE_HOST + "/x\n\u202e\n" + literal + "\n"
    root = _tracked_repo(tmp_path / "repo", {vendored: body, "src/other.mjs": body})

    assert long_digit_offenders(root) == ["src/other.mjs"]
    url = "".join(["https", "://", SAMPLE_HOST, "/x"])   # built from parts, as the other network tests do
    assert network_offenders(root) == [f"src/other.mjs:2 {k}" for k in network_kinds(url)]
    assert invisible_offenders(root) == ["src/other.mjs:3"]
    found = sorted({offender.split(":")[0] for offender in denylist_offenders(root, [literal])})
    assert found == sorted([vendored, "src/other.mjs"])


def test_no_long_digit_runs_in_tracked_files():
    offenders = long_digit_offenders(PROJECT)
    assert offenders == [], f"tracked files contain 15+ digit runs (possible real ids): {offenders}"


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_digit_scan_skips_tracked_file_deleted_from_disk(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    (tmp_path / "gone.txt").write_text("deleted after add\n", "utf-8")
    (tmp_path / "live.txt").write_text("1" * 15 + "\n", "utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", "gone.txt", "live.txt"], check=True, timeout=60)
    (tmp_path / "gone.txt").unlink()

    assert sorted(p.name for p in tracked_files(tmp_path)) == ["gone.txt", "live.txt"]
    assert long_digit_offenders(tmp_path) == ["live.txt"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_digit_scan_skips_tracked_path_that_became_directory(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    (tmp_path / "item").write_text("plain\n", "utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", "item"], check=True, timeout=60)
    (tmp_path / "item").unlink()
    (tmp_path / "item").mkdir()
    (tmp_path / "item" / "inner.txt").write_text("plain\n", "utf-8")

    assert long_digit_offenders(tmp_path) == []


# Network scan. Everything not listed here is a finding. The allowlist holds only what tracked files
# contain today, plus the reserved and public names a fixture or a doc may need.
NETWORK_SCHEMES = ("http", "https", "ws", "wss", "ftp", "ssh")
ALLOWED_IPS = frozenset({"127.0.0.1", "0.0.0.0", "::1", "::"})  # loopback and unspecified addresses only
ALLOWED_HOSTS = frozenset({
    "example.com", "example.org", "example.net",  # reserved for documentation (RFC 2606)
    "www.gnu.org", "fsf.org",                     # the AGPL text in LICENSES/
    "www.apache.org",                             # the Apache-2.0 licence text and the ECharts NOTICE
    "docs.fluxer.app",                            # Fluxer's public documentation
    "unused", "override",                         # placeholder hosts in test fixtures
    "lamppost.app",                               # the composition root's module path, not a host
})
RESERVED_SUFFIXES = (".invalid", ".test", ".example", ".localhost")  # RFC 2606 and RFC 6761
# Bare dotted names are checked only when they end in one of these: public TLDs and the names a
# private network uses. Other dotted words (file names, Python attribute access) are ignored.
# "info", "online", "network" and "site" are left out on purpose: `log.info(...)`, `CardKind.ONLINE`,
# `self.network` and `self.site` are ordinary code and would be findings on every run. A host on one of
# those TLDs is still caught inside a URL, because the URL branch has no TLD filter.
# Tailnet names need no entry of their own: their last label is "net", which is already checked.
CHECKED_TLDS = frozenset({
    "com", "net", "org", "io", "app", "cloud", "dev", "me", "xyz", "co", "uk", "de",
    "lan", "local", "home", "arpa", "internal", "intranet", "corp",
    "family", "tech", "biz", "us", "ca", "eu", "nl", "fr",
})
URL_AUTHORITY = re.compile(r"\b(?:" + "|".join(NETWORK_SCHEMES) + r")://([^\s/?#'\"`<>]*)", re.IGNORECASE)
# Every 4-part dotted quad is a finding unless it is literally allowlisted. No parse is required, so a
# zero-padded form (octets with leading zeros) is still caught.
DOTTED_IPV4 = re.compile(r"(?<![\w.])((?:\d{1,3}\.){3}\d{1,3})(?![\w]|\.\d)")
DOTTED_QUAD = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")
# A bare IPv6 candidate has at least two colons and hex groups. It is a finding only if ipaddress parses
# it as IPv6, which rules out times (12:30:45) and MAC-style runs (6 groups, no ::). Bracketed forms are
# URL host syntax and are checked by the URL branch; inside brackets a candidate is a Python slice
# (xs[::2]), so brackets are excluded here.
IPV6_CANDIDATE = re.compile(r"(?<![\w:.\[])([0-9A-Fa-f]*(?::[0-9A-Fa-f]*){2,8})(?![\w:\]]|\.[0-9A-Za-z])")
BARE_NAME = re.compile(r"(?<![\w./-])((?:[a-z0-9-]+\.)+[a-z]{2,63})(?![\w-])", re.IGNORECASE)


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _ip_outside_allowlist(value: str) -> bool:
    return _is_ip(value) and str(ipaddress.ip_address(value)) not in ALLOWED_IPS


def _host_allowed(host: str) -> bool:
    return host in ALLOWED_HOSTS or host.endswith(RESERVED_SUFFIXES)


def _url_host(authority: str) -> str:
    """The host of a URL authority, with userinfo, port and brackets removed. Empty when there is none."""
    host = authority.rsplit("@", 1)[-1]
    if host.startswith("["):
        inside = host[1:].split("]", 1)[0]
        return inside if _is_ip(inside) else ""  # a bracket with no address is a fragment, not a host
    return host.split(":", 1)[0].rstrip(".").lower()


def network_kinds(line: str) -> list[str]:
    """The kinds of non-allowlisted address or host on one line. Values are never returned, only kinds."""
    kinds: set[str] = set()
    for match in DOTTED_IPV4.finditer(line):
        if match.group(1) not in ALLOWED_IPS:
            kinds.add("ipv4")
    for match in IPV6_CANDIDATE.finditer(line):
        if _ip_outside_allowlist(match.group(1)):
            kinds.add("ipv6")
    for match in URL_AUTHORITY.finditer(line):
        host = _url_host(match.group(1))
        if not host:
            continue
        if DOTTED_QUAD.fullmatch(host):
            if host not in ALLOWED_IPS:
                kinds.add("ipv4")
        elif _is_ip(host):
            if ":" in host and _ip_outside_allowlist(host):
                kinds.add("ipv6")
        elif not _host_allowed(host):
            kinds.add("url-host")
    for match in BARE_NAME.finditer(line):
        host = match.group(1).lower()
        if host.rsplit(".", 1)[-1] in CHECKED_TLDS and not _host_allowed(host):
            kinds.add("host")
    return sorted(kinds)


def network_offenders(root: Path) -> list[str]:
    """Tracked files under `root` with a non-allowlisted address or host, as `path:line kind`.

    Secrets are skipped before any read, and a tracked path that is missing or no longer a regular
    file is skipped. A finding names the location and kind only, never the value: CI logs are public.
    """
    offenders = []
    for path in tracked_files(root):
        if is_secret(path):
            continue
        if not path.is_file():
            continue
        if _vendored(root, path):
            continue
        text = path.read_bytes().decode("utf-8", "ignore")
        for number, line in enumerate(text.splitlines(), start=1):
            for kind in network_kinds(line):
                offenders.append(f"{path.relative_to(root)}:{number} {kind}")
    return offenders


def test_no_network_leaks_in_tracked_files():
    offenders = network_offenders(PROJECT)
    assert offenders == [], f"tracked files contain non-allowlisted addresses or hosts (path:line kind): {offenders}"


def _tracked_repo(root: Path, files: dict[str, str]) -> Path:
    subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=60)
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, "utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-f", *files], check=True, timeout=60)
    return root


# Built from parts so this file carries no dotted address or private host as a literal.
SAMPLE_IP = ".".join(["203", "0", "113", "9"])  # a documentation address, not on the allowlist
SAMPLE_HOST = "".join(["nas", ".", "lan"])      # a private-network name, not on the allowlist


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_catches_ipv4_outside_allowlist(tmp_path):
    repo = _tracked_repo(tmp_path, {"notes.txt": f"reach it at {SAMPLE_IP}\n"})
    offenders = network_offenders(repo)
    assert offenders == ["notes.txt:1 ipv4"]
    assert SAMPLE_IP not in "".join(offenders), "a finding must not echo the value"


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_catches_private_host_in_url(tmp_path):
    url = "".join(["ws://", SAMPLE_HOST, "/gateway"])
    repo = _tracked_repo(tmp_path, {"cfg.txt": f"gateway {url}\n"})
    assert network_offenders(repo) == ["cfg.txt:1 url-host"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_catches_bare_private_host(tmp_path):
    repo = _tracked_repo(tmp_path, {"ops.txt": f"log in to {SAMPLE_HOST} first\n"})
    assert network_offenders(repo) == ["ops.txt:1 host"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_passes_allowlisted_hosts_and_code_shapes(tmp_path):
    text = "\n".join([
        "https://fluxer.invalid/api", "ws://fake-gateway.test/gateway", "http://example.com/",
        "ws://unused/gw", "docs.fluxer.app", "127.0.0.1:8080", "0.0.0.0", "http://[::1]:9000/", "bind ::",
        "https://<instance>/api", "attachment://card.png",
        "self.rest.request(logging.getLogger(__name__))  # os.environ, asyncio.run",
        "panel.db ci.yml REVIEW.md pyproject.toml .env.example build 2026.1031.154542",
    ]) + "\n"
    repo = _tracked_repo(tmp_path, {"ok.txt": text})
    assert network_offenders(repo) == []


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_catches_private_host_after_at_sign(tmp_path):
    repo = _tracked_repo(tmp_path, {"mail.txt": f"write to k@{SAMPLE_HOST} for access\n"})
    assert network_offenders(repo) == ["mail.txt:1 host"]


# Built from parts: a dotted quad with leading zeros, which ipaddress does not parse.
LEADING_ZERO_IP = ".".join(["192", "168", "001", "005"])
# Built from parts: a unique-local IPv6 address, not on the allowlist.
SAMPLE_IPV6 = ":".join(["fd00", "", "1"])


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_catches_dotted_ip_with_leading_zeros(tmp_path):
    repo = _tracked_repo(tmp_path, {"notes.txt": f"reach it at {LEADING_ZERO_IP}\n"})
    assert network_offenders(repo) == ["notes.txt:1 ipv4"]
    assert LEADING_ZERO_IP not in "".join(network_offenders(repo)), "a finding must not echo the value"


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_catches_leading_zero_ip_in_url(tmp_path):
    url = "".join(["http://", LEADING_ZERO_IP, "/api"])
    repo = _tracked_repo(tmp_path, {"u.txt": f"call {url}\n"})
    assert network_offenders(repo) == ["u.txt:1 ipv4"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_catches_bare_ipv6_outside_url(tmp_path):
    repo = _tracked_repo(tmp_path, {"r.txt": f"route via {SAMPLE_IPV6}.\n"})
    assert network_offenders(repo) == ["r.txt:1 ipv6"]
    assert SAMPLE_IPV6 not in "".join(network_offenders(repo)), "a finding must not echo the value"


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
@pytest.mark.parametrize("tld", ["family", "tech", "biz", "us", "ca", "eu", "nl", "fr"])
def test_network_scan_catches_host_on_added_tld(tmp_path, tld):
    repo = _tracked_repo(tmp_path, {"hosts.txt": f"ssh to nas.{tld} today\n"})
    assert network_offenders(repo) == ["hosts.txt:1 host"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
@pytest.mark.parametrize("tld", ["online", "network", "site"])
def test_network_scan_catches_url_host_on_tld_left_out_of_bare_names(tmp_path, tld):
    url = "".join(["wss://", ".".join(["nas", tld]), "/socket"])
    repo = _tracked_repo(tmp_path, {"gw.txt": f"open {url}\n"})
    assert network_offenders(repo) == ["gw.txt:1 url-host"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_catches_tailnet_host(tmp_path):
    host = ".".join(["box", "tail1234", "ts", "net"])
    repo = _tracked_repo(tmp_path, {"t.txt": f"ssh {host}\n"})
    assert network_offenders(repo) == ["t.txt:1 host"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_passes_times_slices_and_logging_levels(tmp_path):
    text = "\n".join([
        "log.info(msg) logging.INFO timeout 12:30:45 xs[1:2] ys[::2] ops@example.com",
        "at 2026-11-01T12:30:45Z mac aa:bb:cc:dd:ee:ff",
        "kind CardKind.ONLINE Kind.online self.network self.site",
    ]) + "\n"
    repo = _tracked_repo(tmp_path, {"code.txt": text})
    assert network_offenders(repo) == []


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_never_opens_secret_files(tmp_path, monkeypatch):
    repo = _tracked_repo(tmp_path, {
        ".env": f"HOST={SAMPLE_HOST}\n",
        "key.pem": f"{SAMPLE_IP}\n",
        ".env.example": "FLUXER_TOKEN=\n",
    })

    opened: list[str] = []

    def recording(real):
        def wrapper(self, *args, **kwargs):
            opened.append(self.name)
            return real(self, *args, **kwargs)
        return wrapper

    monkeypatch.setattr(Path, "open", recording(Path.open))
    real_open = builtins.open

    def recording_open(file, *args, **kwargs):
        opened.append(Path(file).name)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", recording_open)

    assert network_offenders(repo) == []
    assert ".env.example" in opened, "the scan must still read ordinary tracked files"
    assert not set(opened) & {".env", "key.pem"}, f"secret files were opened: {sorted(set(opened))}"


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_network_scan_skips_tracked_file_deleted_from_disk(tmp_path):
    repo = _tracked_repo(tmp_path, {"gone.txt": f"{SAMPLE_IP}\n"})
    (repo / "gone.txt").unlink()
    assert network_offenders(repo) == []


def _imported_modules(tree: ast.AST) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


# Built from parts so the source bot's package name never appears as a literal in published files.
SOURCE_BOT_PACKAGE = "_".join(["green", "oaks", "bot"])


def test_no_source_bot_imports():
    offenders = []
    for top in ("src", "tests"):
        for path in sorted((PROJECT / top).rglob("*.py")):
            tree = ast.parse(path.read_text("utf-8"), filename=str(path))
            for module in _imported_modules(tree):
                if module == SOURCE_BOT_PACKAGE or module.startswith(SOURCE_BOT_PACKAGE + "."):
                    offenders.append(f"{path.relative_to(PROJECT)}: {module}")
    assert offenders == [], f"source bot imports found: {offenders}"


# What fluxer_client may never import: the bot packages, and Pillow with the heatmap packages (CLAUDE.md: "fluxer_client
# never imports Pillow or card rendering").
FLUXER_CLIENT_FORBIDDEN = ("lamppost_fluxer", "fluxer_panel", "lamppost", "lamppost_draw", "lamppost_web", "PIL")


def fluxer_client_offenders(root: Path) -> list[str]:
    """The imports of `root/src/fluxer_client` that name a forbidden package, as `path: module`."""
    offenders = []
    for path in sorted((root / "src" / "fluxer_client").rglob("*.py")):
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        for module in _imported_modules(tree):
            if module.split(".")[0] in FLUXER_CLIENT_FORBIDDEN:
                offenders.append(f"{path.relative_to(root)}: {module}")
    return offenders


def test_fluxer_client_never_imports_lamppost_fluxer():
    # Guard against a vacuous pass: the boundary is only meaningful once the bot package exists.
    assert (PROJECT / "src" / "lamppost_fluxer" / "__init__.py").is_file(), "lamppost_fluxer package is missing"
    offenders = fluxer_client_offenders(PROJECT)
    assert offenders == [], f"fluxer_client imports a bot package: {offenders}"


def test_fluxer_client_refuses_pillow_and_the_heatmap_packages_when_planted(tmp_path):
    client = tmp_path / "src" / "fluxer_client"
    client.mkdir(parents=True)
    (client / "a.py").write_text("import PIL.Image\nfrom lamppost_draw import render_heatmap\n"
                                 "from lamppost_web.app import X\nimport json\n", "utf-8")
    assert sorted(fluxer_client_offenders(tmp_path)) == sorted([
        "src/fluxer_client/a.py: PIL.Image",
        "src/fluxer_client/a.py: lamppost_draw",
        "src/fluxer_client/a.py: lamppost_web.app",
    ])


def test_fluxer_panel_is_only_the_shim():
    # Guard against a vacuous pass: the shim must exist before its shape can be checked.
    shim = PROJECT / "src" / "fluxer_panel"
    assert (shim / "__main__.py").is_file(), "fluxer_panel shim is missing"
    files = sorted(p.name for p in shim.iterdir() if p.is_file() and p.suffix == ".py")
    assert files == ["__init__.py", "__main__.py"], f"fluxer_panel holds more than the shim: {files}"
    tree = ast.parse((shim / "__main__.py").read_text("utf-8"), filename="fluxer_panel/__main__.py")
    project_imports = {m for m in _imported_modules(tree)
                       if m.split(".")[0] in ("lamppost_fluxer", "fluxer_client", "fluxer_panel", "lamppost")}
    assert project_imports == {"lamppost_fluxer.__main__"}, f"shim imports beyond the entry point: {project_imports}"


CORE_FORBIDDEN = (
    "lamppost_fluxer", "lamppost_sources", "lamppost_web", "lamppost_draw", "fluxer_panel", "fluxer_client",
    "PIL", "aiohttp", "yarl", "mcstatus", "a2s",
)
SOURCES_FORBIDDEN = ("lamppost_fluxer", "lamppost_web", "lamppost_draw", "fluxer_panel", "fluxer_client")
SOURCES_ALLOWED_PROJECT = ("lamppost.ports", "lamppost.logs", "lamppost_sources")


def _is_project_module(module: str) -> bool:
    top = module.split(".")[0]
    return top == "lamppost" or top.startswith("lamppost_") or top.startswith("fluxer_")


def boundary_offenders(root: Path, forbidden: Iterable[str], allowed_project: Iterable[str] | None = None) -> list[str]:
    """`path: module` for each import under `root` that is, or is inside, a forbidden top-level name. With
    allowed_project, imports of project packages (lamppost*, fluxer_*) must also be one of those modules or inside one.
    Imports under `if TYPE_CHECKING:` count, and relative imports stay inside their own package."""
    forbidden_tops = set(forbidden)
    allowed = tuple(allowed_project) if allowed_project is not None else None
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                continue
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                if module.split(".")[0] in forbidden_tops:
                    offenders.append(f"{path.relative_to(root)}: {module}")
                elif allowed is not None and _is_project_module(module):
                    if not any(module == a or module.startswith(a + ".") for a in allowed):
                        offenders.append(f"{path.relative_to(root)}: {module}")
    return offenders


def test_boundary_offenders_reports_planted_violations(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "a.py").write_text("import aiohttp\n", "utf-8")
    (pkg / "b.py").write_text(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from fluxer_client.rest import X\n",
        "utf-8",
    )
    (pkg / "c.py").write_text("import json\nfrom pathlib import Path\n", "utf-8")
    offenders = boundary_offenders(tmp_path, forbidden=("aiohttp", "fluxer_client"))
    assert offenders == ["pkg/a.py: aiohttp", "pkg/b.py: fluxer_client.rest"]


def test_boundary_offenders_checks_project_imports_against_the_allowed_list(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "a.py").write_text("from lamppost.domain.cards import X\n", "utf-8")
    (pkg / "b.py").write_text("from lamppost.ports import Y\nimport lamppost.logs\n", "utf-8")
    (pkg / "c.py").write_text("from lamppost_sources.base import Z\nfrom lamppost.store import db\n", "utf-8")
    offenders = boundary_offenders(
        tmp_path, forbidden=("fluxer_client",), allowed_project=("lamppost.ports", "lamppost.logs", "lamppost_sources"),
    )
    assert offenders == ["pkg/a.py: lamppost.domain.cards", "pkg/c.py: lamppost.store"]


def test_core_never_imports_an_adapter_or_the_client():
    # Guard against a vacuous pass: the core package must exist before its imports can be checked.
    assert (PROJECT / "src" / "lamppost" / "__init__.py").is_file(), "lamppost core package is missing"
    assert boundary_offenders(PROJECT / "src" / "lamppost", forbidden=CORE_FORBIDDEN) == []


# The session use-case layer and its jobs and purge are core code. Each must exist, or the core-wide scans above
# would still pass over a tree where they were moved away.
SESSION_CORE_MODULES = ("usecases/sessions.py", "jobs/session_jobs.py", "jobs/purge.py")


def test_session_core_modules_exist_and_stay_in_the_boundary():
    # Guard against a vacuous pass: each named module must be present before the boundary is checked for it.
    core = PROJECT / "src" / "lamppost"
    for rel in SESSION_CORE_MODULES:
        assert (core / rel).is_file(), f"lamppost core module is missing: {rel}"
    assert boundary_offenders(core, forbidden=CORE_FORBIDDEN) == []


def test_sources_import_only_the_ports_logs_and_their_own_package():
    # Guard against a vacuous pass: the sources package must exist before its imports can be checked.
    assert (PROJECT / "src" / "lamppost_sources" / "__init__.py").is_file(), "lamppost_sources package is missing"
    offenders = boundary_offenders(
        PROJECT / "src" / "lamppost_sources", forbidden=SOURCES_FORBIDDEN, allowed_project=SOURCES_ALLOWED_PROJECT,
    )
    assert offenders == [], f"lamppost_sources imports beyond its boundary: {offenders}"


def test_reuse_lint_passes():
    result = subprocess.run(
        [sys.executable, "-m", "reuse", "--root", str(PROJECT), "lint"],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


CI_WORKFLOW = PROJECT / ".github" / "workflows" / "ci.yml"
CI_REQUIRED_STEPS = (
    "run: python -m pytest -q -W error",
    "run: ruff check src tests tools",
    "run: reuse --root . lint",
)


def test_ci_runs_the_three_checks():
    lines = {line.strip().removeprefix("- ") for line in CI_WORKFLOW.read_text("utf-8").splitlines()}
    missing = [step for step in CI_REQUIRED_STEPS if step not in lines]
    assert missing == [], f"ci.yml is missing these steps: {missing}"


DENYLIST_RELATIVE = Path("docs") / "private" / "lamppost" / "denylist.txt"
DENYLIST_MIN_LENGTH = 4  # shorter literals would match nearly every line


def denylist_path(root: Path) -> Path | None:
    """Where the private denylist lives: the main checkout's `docs/private/`, even from a worktree.

    Only the path is computed; the file is not opened here. None when git cannot answer.
    In the published split repo there is no `docs/private/`, so the file is absent there.
    """
    try:
        common = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=True, timeout=60,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(common).parent / DENYLIST_RELATIVE


def load_denylist(path: Path) -> list[str]:
    """One literal per line. Blank lines and `#` comments are skipped. Short entries are refused."""
    literals = []
    for raw in path.read_text("utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if len(line) < DENYLIST_MIN_LENGTH:
            raise ValueError("denylist entry shorter than 4 characters")
        literals.append(line)
    return literals


def denylist_offenders(root: Path, literals: list[str]) -> list[str]:
    """Tracked, non-secret files under `root` with a denylisted literal, as `path:line`.

    Secrets are skipped before any read. A finding names the location only, never the literal.
    """
    offenders = []
    for path in tracked_files(root):
        if is_secret(path) or not path.is_file():
            continue
        text = path.read_text("utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            if any(literal in line for literal in literals):
                offenders.append(f"{path.relative_to(root)}:{number}")
    return offenders


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_denylist_offenders_flags_a_tracked_literal(tmp_path):
    literal = "SENT" + "INEL-DENY-4b2e"  # built from parts so this file never holds the literal
    repo = _tracked_repo(tmp_path, {"notes.txt": f"clean line\nhas {literal} inside\n"})
    (repo / "untracked.txt").write_text(f"{literal}\n", "utf-8")

    offenders = denylist_offenders(repo, [literal])

    assert offenders == ["notes.txt:2"], "only the tracked file, at its line, is reported"
    assert literal not in " ".join(offenders), "the literal must never appear in the output"


def test_load_denylist_skips_comments_and_refuses_short_entries(tmp_path):
    good = tmp_path / "good.txt"
    good.write_text("# a comment\n\n  alpha-entry  \n# another\nbeta-entry\n", "utf-8")
    assert load_denylist(good) == ["alpha-entry", "beta-entry"]

    short = tmp_path / "short.txt"
    short.write_text("abc\n", "utf-8")
    with pytest.raises(ValueError, match="denylist entry shorter than 4 characters") as info:
        load_denylist(short)
    assert "abc" not in str(info.value), "the refused entry must not be echoed"


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_denylist_path_points_at_the_main_checkout_from_a_worktree(tmp_path):
    main = tmp_path / "main"
    main.mkdir()
    subprocess.run(["git", "init", "-q", str(main)], check=True, timeout=60)
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    subprocess.run(["git", "-C", str(main), *identity, "commit", "-q", "--allow-empty", "-m", "init"],
                   check=True, timeout=60)
    worktree = tmp_path / "wt"
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(worktree)], check=True, timeout=60)

    expected = main.resolve() / "docs" / "private" / "lamppost" / "denylist.txt"
    assert denylist_path(main) == expected
    assert denylist_path(worktree) == expected


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_denylist_path_for_this_project_is_the_lamppost_denylist():
    path = denylist_path(PROJECT)
    assert path is not None, "git must answer for the project's denylist location"
    assert path.parts[-4:] == ("docs", "private", "lamppost", "denylist.txt")


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_no_denylisted_literal_in_tracked_files():
    path = denylist_path(PROJECT)
    if path is None or not path.is_file():
        pytest.skip("private denylist absent")
    offenders = denylist_offenders(PROJECT, load_denylist(path))
    assert offenders == [], f"tracked files contain denylisted literals (path:line only): {offenders}"


# Bidi controls (U+202A-U+202E, U+2066-U+2069) and zero-width characters (U+200B-U+200F, U+2060-U+2069, U+FEFF)
# can hide or reorder source text. The pattern is written as escapes so this file holds none of them.
INVISIBLE_CHARACTER = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")


def invisible_offenders(root: Path) -> list[str]:
    """Tracked text under `root` with a bidi control or zero-width character, as `path:line`.

    Secrets are skipped before any read, and a tracked path that is missing or no longer a regular file is
    skipped. A finding names the location only, never the character: CI logs are public.
    """
    offenders = []
    for path in tracked_files(root):
        if is_secret(path):
            continue
        if not path.is_file():
            continue
        if _vendored(root, path):
            continue
        text = path.read_bytes().decode("utf-8", "ignore")
        for number, line in enumerate(text.splitlines(), start=1):
            if INVISIBLE_CHARACTER.search(line):
                offenders.append(f"{path.relative_to(root)}:{number}")
    return offenders


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")
def test_invisible_scan_reports_the_tracked_line_and_never_the_character(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    (tmp_path / "clean.txt").write_text("plain text\n", "utf-8")
    (tmp_path / "bidi.txt").write_text("first\nx" + chr(0x202E) + "y\n", "utf-8")
    (tmp_path / "zero.txt").write_text("a" + chr(0x200B) + "b\n", "utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", "clean.txt", "bidi.txt", "zero.txt"],
                   check=True, timeout=60)

    offenders = invisible_offenders(tmp_path)
    assert offenders == ["bidi.txt:2", "zero.txt:1"]
    assert chr(0x202E) not in " ".join(offenders)


def test_no_bidi_or_zero_width_characters_in_tracked_files():
    offenders = invisible_offenders(PROJECT)
    assert offenders == [], f"tracked files contain bidi or zero-width characters (path:line only): {offenders}"


@pytest.mark.parametrize("source", [
    'x = "Your card is live!"\n',
    'NOTE = "\U0001F514"\n',
    'def f(slug):\n    reply = f"Card {slug} archived."\n    return reply\n',
    'def f():\n    return "Card " + "archived"\n',
])
def test_core_prose_scan_flags_user_facing_strings(tmp_path, source):
    (tmp_path / "m.py").write_text(source, "utf-8")
    assert core_prose_offenders(tmp_path) == ["m.py:" + ("2" if "def f" in source else "1")]


@pytest.mark.parametrize("source", [
    'Q = "SELECT id FROM cards WHERE state = ?"\n',
    'import re\nP = re.compile(r"[0-9]{1,25}")\n',
    'COLS = "id, card_id, guild_id"\n',
    'def f():\n    raise ValueError("bad component name")\n',
    'def f():\n    """A docstring that reads as a sentence."""\n',
    'S = "copy_paused"\n',
    'from lamppost.logs import log_event\n'
    'def f(log):\n    log_event(log, "probe_alert", card_id=1)\n',
    'Q = "UPDATE cards SET state = ?"\n',
    'Q = "WHERE id = ? AND state = ?"\n',
    'Q = "ORDER BY id LIMIT 5"\n',
])
def test_core_prose_scan_passes_code_shapes(tmp_path, source):
    (tmp_path / "m.py").write_text(source, "utf-8")
    assert core_prose_offenders(tmp_path) == []


@pytest.mark.parametrize("source", [
    'x = "Update your card now"\n',
    'x = "Select a time"\n',
    'x = "With a friend"\n',
])
def test_core_prose_scan_flags_prose_that_starts_with_an_sql_word_in_any_case(tmp_path, source):
    # The SQL keywords are matched in upper case only, so a sentence that opens with one of them is still prose.
    (tmp_path / "m.py").write_text(source, "utf-8")
    assert core_prose_offenders(tmp_path) == ["m.py:1"]


@pytest.mark.parametrize("source", [
    'x = "Where is it?"\n',
    'x = "Order by date"\n',
])
def test_core_prose_scan_flags_mixed_case_clause_words_as_prose(tmp_path, source):
    (tmp_path / "m.py").write_text(source, "utf-8")
    assert core_prose_offenders(tmp_path) == ["m.py:1"]


def test_core_text_allowed_is_empty_or_reviewed():
    # Every entry must carry a reason in the comment above it; an empty allowlist is the goal.
    assert all(isinstance(entry, str) and entry for entry in CORE_TEXT_ALLOWED)


def test_the_core_has_no_user_facing_text():
    # Guard against a vacuous pass: the core package must exist before its strings can be checked.
    assert (PROJECT / "src" / "lamppost" / "__init__.py").is_file(), "lamppost core package is missing"
    offenders = core_prose_offenders(PROJECT / "src" / "lamppost")
    assert offenders == [], f"prose in the core (path:line only; move it to the adapter or add a reason): {offenders}"


def test_the_core_imports_no_module_named_text(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "a.py").write_text("import lamppost_fluxer.text\nfrom lamppost.text import X\nimport json\n", "utf-8")
    assert core_named_text_offenders(tmp_path) == ["pkg/a.py: lamppost_fluxer.text", "pkg/a.py: lamppost.text"]
    assert core_named_text_offenders(PROJECT / "src" / "lamppost") == []


# Core code holds no user-facing text (AC3.4). Text belongs in the adapter's text.py; the core returns reason keys.
# Upper case only, so a sentence that opens with one of these words ("Update your card now") is still prose.
CORE_PROSE_SQL = re.compile(
    r"^\s*(SELECT|INSERT|UPDATE|DELETE|WITH|CREATE|DROP|ALTER|PRAGMA|BEGIN|COMMIT|ROLLBACK|REPLACE)\b")
# A SQL clause passed to a store helper (`_polls(conn, "WHERE id = ?")`). Upper case only, so a sentence is not skipped.
CORE_PROSE_SQL_CLAUSE = re.compile(r"^\s*(WHERE|ORDER BY|LIMIT|GROUP BY|HAVING|AND|OR)\b")
IDENTIFIER_LIST = re.compile(r"^\s*[A-Za-z0-9_.]+(\s*,\s*[A-Za-z0-9_.]+)*\s*$")
TWO_WORDS = re.compile(r"[A-Za-z]+\s+[A-Za-z]+")
# Strings that look like prose but are not user-facing. Each entry needs a reason; the goal is an empty set.
CORE_TEXT_ALLOWED: frozenset[str] = frozenset({
    # The nine bidi overrides and isolates that the card field validator refuses: a character set, not text.
    "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069",
    # The fallback log message for a record whose arguments do not format (`logs.py`). It is developer-facing and
    # pinned by tests/test_logs.py, so its wording stays. An f-string placeholder counts as one space.
    "  (unformattable args)",
    # The text of DatabaseRefused (`store/db.py`). The exit path reads only its `reason` key; the text is for tracebacks.
    "database refused:  ",
    # The retention purge's due predicate over the sessions table (`sessions.PURGE_DUE_SQL`, a SQL fragment, not prose).
    "state <> 'upcoming' AND closed_at < ? AND NOT (recurrence IS 'weekly' AND next_posted = 0)",
    # The message id of a session's mirror in one subscription (`sessions._MIRROR_MESSAGE`, a SQL subquery).
    "(SELECT message_id FROM mirror_message WHERE session_id = ? AND sub_id = ?)",
})


def _is_str_unit(node: ast.AST) -> bool:
    """A str constant, an f-string, or a concatenation of those: judged as one piece of text."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.JoinedStr):
        return True
    return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and _is_str_unit(node.left) \
        and _is_str_unit(node.right)


def _str_text(node: ast.AST) -> str:
    """The text of a str unit, with each f-string placeholder read as a space."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_str_text(part) if isinstance(part, ast.Constant) else " " for part in node.values)
    return _str_text(node.left) + _str_text(node.right)


def _called_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _is_docstring(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    stmt = parents.get(id(node))
    if not isinstance(stmt, ast.Expr):
        return False
    owner = parents.get(id(stmt))
    return isinstance(owner, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and owner.body[0] is stmt


def _prose_skipped(node: ast.AST, text: str, parents: dict[int, ast.AST]) -> bool:
    if _is_docstring(node, parents) or CORE_PROSE_SQL.match(text) or CORE_PROSE_SQL_CLAUSE.match(text) \
            or IDENTIFIER_LIST.match(text):
        return True
    if text in CORE_TEXT_ALLOWED:
        return True
    parent = parents.get(id(node))
    if not isinstance(parent, ast.Call):
        return False
    if isinstance(parent.func, ast.Attribute) and isinstance(parent.func.value, ast.Name) \
            and parent.func.value.id == "re":
        return True  # a regex pattern
    if _called_name(parent) == "log_event" and len(parent.args) > 1 and parent.args[1] is node:
        return True  # the event name, the second argument (the first is the logger)
    grand = parents.get(id(parent))
    return isinstance(grand, ast.Raise) and any(arg is node for arg in parent.args)  # developer-facing


def core_prose_offenders(root: Path) -> list[str]:
    """`path:line` for each string in the Python under `root` that reads as prose: two alphabetic words in a row, or
    any non-ASCII character. Docstrings, raise messages, log event names, regex patterns, SQL, identifier lists and the
    reviewed CORE_TEXT_ALLOWED entries are skipped."""
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        parents = {id(child): parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if not _is_str_unit(node):
                continue
            parent = parents.get(id(node))
            if isinstance(parent, ast.JoinedStr) or (isinstance(parent, ast.BinOp) and _is_str_unit(parent)):
                continue  # part of an enclosing f-string or concatenation, judged with it
            text = _str_text(node)
            if _prose_skipped(node, text, parents):
                continue
            if TWO_WORDS.search(text) or any(ord(ch) > 127 for ch in text):
                offenders.append(f"{path.relative_to(root)}:{node.lineno}")
    return offenders


def core_named_text_offenders(root: Path) -> list[str]:
    """`path: module` for each import under `root` whose module path has a segment named `text`."""
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        for module in _imported_modules(tree):
            if "text" in module.split("."):
                offenders.append(f"{path.relative_to(root)}: {module}")
    return offenders


# The core's chat-neutral vocabulary (AC3.7). The planted literals use escapes, so this file carries no emoji itself.
def _core_tree(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / "src" / "lamppost" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
    return root


# A case-insensitive word match. `guild` is not here: guild ids are opaque place ids the core stores.
CORE_VOCABULARY = re.compile(r"snowflake|emoji|embed|reaction|allowed_mentions|webhook", re.IGNORECASE)
# Emoji and symbol ranges that a chat renders as pictures, plus the variation selector that makes one.
CHAT_SYMBOL = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
# Legacy SQL names the core migrations 0014 and 0015 rename or drop. Exact tokens, in .sql files only.
LEGACY_SQL_NAMES = frozenset({"rsvp_reaction", "reaction_degraded"})
LEGACY_SQL_TOKEN = re.compile(r"\b(?:" + "|".join(sorted(LEGACY_SQL_NAMES)) + r")\b")
CORE_SQL_FIRST_VERSION = 11   # released migrations 0001-0010 cannot be edited, so they are not scanned


def core_vocabulary_files(root: Path) -> list[Path]:
    """The core's Python files and the unreleased-or-later core migrations (0011 and up)."""
    core = root / "src" / "lamppost"
    migrations = core / "store" / "migrations"
    sql = [path for path in sorted(migrations.glob("*.sql")) if path.name[:4].isdigit()
           and int(path.name[:4]) >= CORE_SQL_FIRST_VERSION]
    return sorted(core.rglob("*.py")) + sql


def core_vocabulary_offenders(root: Path) -> list[str]:
    """`path:line` for each line of the core's code, strings and comments that names chat vocabulary, or holds an
    emoji or symbol character. In .sql files the exact legacy tokens are not counted. A finding names the location
    only, never the matched text."""
    offenders = []
    for path in core_vocabulary_files(root):
        is_sql = path.suffix == ".sql"
        for number, line in enumerate(path.read_text("utf-8").splitlines(), start=1):
            checked = LEGACY_SQL_TOKEN.sub("", line) if is_sql else line
            if CORE_VOCABULARY.search(checked) or CHAT_SYMBOL.search(checked):
                offenders.append(f"{path.relative_to(root)}:{number}")
    return offenders


@pytest.mark.parametrize("source", [
    'x = "\U0001F514"\n',                          # an emoji literal
    'def is_snowflake(v): ...\n',                  # a snowflake name
    '# add the reaction\nx = 1\n',                 # a reaction in a comment
    'EMBED_LIMIT = 6000\n',                        # an embed name
    'rsvp_reaction = 1\n',                         # a legacy SQL name is not exempt in Python
    'x = "\u2713"\n',                              # a dingbat in the 2600-27BF range
    'x = "a\ufe0f"\n',                             # a variation selector
    'ALLOWED_MENTIONS = 1\n',                      # allowed_mentions in any case
    'WEBHOOK_URL = 1\n',                           # webhook
])
def test_core_vocabulary_flags_planted_python(tmp_path, source):
    _core_tree(tmp_path, {"m.py": source})
    assert core_vocabulary_offenders(tmp_path) == ["src/lamppost/m.py:1"]


def test_the_core_has_no_chat_vocabulary():
    # Guard against a vacuous pass: the core package and its migrations must exist before they can be checked.
    assert (PROJECT / "src" / "lamppost" / "__init__.py").is_file(), "lamppost core package is missing"
    assert (PROJECT / "src" / "lamppost" / "store" / "migrations" / "0014_drop_poll_message_ids.sql").is_file()
    offenders = core_vocabulary_offenders(PROJECT)
    assert offenders == [], f"chat vocabulary in the core (path:line only): {offenders}"


def test_core_vocabulary_passes_a_clean_python_file(tmp_path):
    _core_tree(tmp_path, {"m.py": 'def slug(card_id, guild_id):\n    """The card and its guild."""\n    return card_id\n'})
    assert core_vocabulary_offenders(tmp_path) == []


MIGRATION_0014 = "store/migrations/0014_planted.sql"


@pytest.mark.parametrize("sql", [
    "ALTER TABLE rsvp_reaction RENAME TO rsvp_presence;\n",
    "DROP TABLE reaction_degraded;\n",
])
def test_legacy_sql_names_are_exempt(tmp_path, sql):
    _core_tree(tmp_path, {MIGRATION_0014: sql})
    assert core_vocabulary_offenders(tmp_path) == []


def test_other_reaction_names_in_sql_are_flagged(tmp_path):
    _core_tree(tmp_path, {MIGRATION_0014: "CREATE TABLE rsvp_reaction_new (\n    id INTEGER\n);\n"})
    assert core_vocabulary_offenders(tmp_path) == [f"src/lamppost/{MIGRATION_0014}:1"]


def test_released_migrations_are_not_scanned(tmp_path):
    _core_tree(tmp_path, {"store/migrations/0010_released.sql": "CREATE TABLE reaction_x (id INTEGER);\n"})
    assert core_vocabulary_offenders(tmp_path) == []


# The adapter's imports and the core's log keys (Task 12). The adapter may import the core's public modules, but never
# a private (`_`-prefixed) module or name of the core, of lamppost_sources or of lamppost_draw, and never lamppost_web.
# lamppost_draw is the heatmap renderer, which the adapter may import through its public API (Phase 7).
ADAPTER_FORBIDDEN = ("lamppost_web",)
ADAPTER_PRIVATE_TOPS = ("lamppost", "lamppost_sources", "lamppost_draw")
# The Fluxer id keys. Only the adapter registers them (lamppost_fluxer/__init__.py); the core may never log them.
FLUXER_LOG_KEYS = frozenset({"guild_id", "channel_id", "message_id", "user_id", "role_id"})


def private_reach_offenders(root: Path, tops: Iterable[str]) -> list[str]:
    """`path: module` (or `module.name`) for each absolute import under `root` of a package in `tops` that reaches a
    `_`-prefixed module or name. Relative imports stay inside their package."""
    top_names = set(tops)
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                pairs = [(alias.name, None) for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                pairs = [(node.module, alias.name) for alias in node.names]
            else:
                continue
            for module, name in pairs:
                if module.split(".")[0] not in top_names:
                    continue
                private_module = any(part.startswith("_") for part in module.split(".")[1:])
                if private_module:
                    offenders.append(f"{path.relative_to(root)}: {module}")
                elif name is not None and name.startswith("_"):
                    offenders.append(f"{path.relative_to(root)}: {module}.{name}")
    return offenders


def adapter_boundary_offenders(root: Path) -> list[str]:
    """`path: module` for each absolute import under `root` that is a forbidden package, or reaches a private
    (`_`-prefixed) module or name of the core or of lamppost_sources. Relative imports stay inside their package."""
    offenders = boundary_offenders(root, forbidden=ADAPTER_FORBIDDEN)
    return sorted(offenders + private_reach_offenders(root, ADAPTER_PRIVATE_TOPS))


# The web applet's imports (Phase 8). lamppost_web may import the core's public modules and its own package, and nothing
# else of this repo: not the adapter, the drawing package, the game inputs or the client, and no `_`-prefixed module or
# name of the core. The core never imports lamppost_web (CORE_FORBIDDEN).
WEB_FORBIDDEN = ("lamppost_fluxer", "lamppost_draw", "lamppost_sources", "fluxer_panel", "fluxer_client")
WEB_ALLOWED_PROJECT = ("lamppost", "lamppost_web")


def web_boundary_offenders(root: Path) -> list[str]:
    """`path: module` for each import under `root` that leaves the core's public modules and lamppost_web, or reaches a
    private (`_`-prefixed) module or name of the core."""
    offenders = boundary_offenders(root, forbidden=WEB_FORBIDDEN, allowed_project=WEB_ALLOWED_PROJECT)
    return sorted(offenders + private_reach_offenders(root, ("lamppost",)))


def test_web_boundary_flags_planted_violations(tmp_path):
    pkg = tmp_path / "web"
    pkg.mkdir()
    (pkg / "a.py").write_text(
        "from lamppost_fluxer.bot import Poller\n"
        "from lamppost_draw.heatmap import render_heatmap\n"
        "from lamppost_sources.base import W\n"
        "from fluxer_client.rest import Rest\n"
        "from lamppost.store.db import _private\n"
        "from lamppost.stats._internal import Q\n"
        "from lamppost.stats.reader import SqliteStatsReader\n"
        "from lamppost.logs import log_event\n"
        "from lamppost_web.store import open_read_only\n"
        "import aiohttp\n",
        "utf-8",
    )
    assert web_boundary_offenders(tmp_path) == sorted([
        "web/a.py: lamppost_fluxer.bot",
        "web/a.py: lamppost_draw.heatmap",
        "web/a.py: lamppost_sources.base",
        "web/a.py: fluxer_client.rest",
        "web/a.py: lamppost.store.db._private",
        "web/a.py: lamppost.stats._internal",
    ])


def test_the_web_package_imports_only_the_core_public_modules():
    web = PROJECT / "src" / "lamppost_web"
    assert (web / "__init__.py").is_file(), "lamppost_web package is missing"   # guard against a vacuous pass
    assert web_boundary_offenders(web) == []


def test_adapter_boundary_flags_planted_violations(tmp_path):
    pkg = tmp_path / "adapter"
    pkg.mkdir()
    (pkg / "a.py").write_text(
        "from lamppost_web.app import X\n"
        "from lamppost_sources._probe_util import Y\n"
        "from lamppost.domain._hidden import Z\n"
        "from lamppost.ports import _private\n"
        "from lamppost.ports import ActorRef\n"
        "from lamppost_sources.base import W\n"
        "from lamppost.domain.cards import Card\n",
        "utf-8",
    )
    assert adapter_boundary_offenders(tmp_path) == sorted([
        "adapter/a.py: lamppost_web.app",
        "adapter/a.py: lamppost_sources._probe_util",
        "adapter/a.py: lamppost.domain._hidden",
        "adapter/a.py: lamppost.ports._private",
    ])


def test_the_adapter_imports_no_web_or_private_name():
    # Guard against a vacuous pass: the adapter package must exist before its imports can be checked.
    adapter = PROJECT / "src" / "lamppost_fluxer"
    assert (adapter / "__init__.py").is_file(), "lamppost_fluxer package is missing"
    assert adapter_boundary_offenders(adapter) == []


def test_adapter_boundary_allows_the_draw_public_api_and_refuses_its_private_names(tmp_path):
    # The user's rule: the adapter may import lamppost_draw's public API (the heatmap renderer), never its private names.
    pkg = tmp_path / "adapter"
    pkg.mkdir()
    (pkg / "a.py").write_text(
        "from lamppost_draw.heatmap import render_heatmap, HeatmapLabels\n"
        "from lamppost_draw import heatmap\n",
        "utf-8",
    )
    assert adapter_boundary_offenders(tmp_path) == []
    (pkg / "b.py").write_text(
        "from lamppost_draw.heatmap import _pillow\n"
        "from lamppost_draw._internal import Q\n",
        "utf-8",
    )
    assert adapter_boundary_offenders(tmp_path) == sorted([
        "adapter/b.py: lamppost_draw.heatmap._pillow",
        "adapter/b.py: lamppost_draw._internal",
    ])


def test_adapter_boundary_still_refuses_lamppost_web(tmp_path):
    pkg = tmp_path / "adapter"
    pkg.mkdir()
    (pkg / "a.py").write_text("from lamppost_web.app import X\nimport lamppost_web\n", "utf-8")
    assert adapter_boundary_offenders(tmp_path) == ["adapter/a.py: lamppost_web", "adapter/a.py: lamppost_web.app"]


def test_sources_boundary_flags_a_planted_core_import(tmp_path):
    sources = tmp_path / "src" / "lamppost_sources"
    sources.mkdir(parents=True)
    (sources / "x.py").write_text("from lamppost.domain.cards import Card\nfrom lamppost.logs import log_event\n", "utf-8")
    assert boundary_offenders(
        sources, forbidden=SOURCES_FORBIDDEN, allowed_project=SOURCES_ALLOWED_PROJECT,
    ) == ["x.py: lamppost.domain.cards"]


def core_log_call_count(root: Path) -> int:
    return sum(
        1
        for path in (root / "src" / "lamppost").rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text("utf-8"), filename=str(path)))
        if isinstance(node, ast.Call) and _called_name(node) == "log_event"
    )


def core_fluxer_log_offenders(root: Path) -> list[str]:
    """`path:line` for each core `log_event` call that passes a Fluxer id key as a keyword."""
    offenders = []
    for path in sorted((root / "src" / "lamppost").rglob("*.py")):
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _called_name(node) == "log_event":
                if any(keyword.arg in FLUXER_LOG_KEYS for keyword in node.keywords):
                    offenders.append(f"{path.relative_to(root)}:{node.lineno}")
    return offenders


def test_no_core_log_call_passes_a_fluxer_key():
    # Guard against a vacuous pass: the core must exist and log at least once before its log calls are checked.
    assert (PROJECT / "src" / "lamppost" / "logs.py").is_file(), "lamppost core logs module is missing"
    assert core_log_call_count(PROJECT) > 0
    offenders = core_fluxer_log_offenders(PROJECT)
    assert offenders == [], f"core log calls with a Fluxer key (path:line only): {offenders}"


@pytest.mark.parametrize("keyword", sorted(FLUXER_LOG_KEYS))
def test_core_log_call_with_a_fluxer_key_is_flagged(tmp_path, keyword):
    _core_tree(tmp_path, {"m.py": f'log_event(log, "x", {keyword}="1001")\n'})
    assert core_fluxer_log_offenders(tmp_path) == ["src/lamppost/m.py:1"]


def test_a_multi_line_core_log_call_with_a_fluxer_key_is_flagged(tmp_path):
    _core_tree(tmp_path, {"m.py": "logs.log_event(\n    log,\n    'x',\n    user_id='1001',\n)\n"})
    assert core_fluxer_log_offenders(tmp_path) == ["src/lamppost/m.py:1"]


def test_core_log_call_with_chat_neutral_keys_and_a_non_log_call_are_not_flagged(tmp_path):
    _core_tree(tmp_path, {"m.py": (
        'log_event(log, "x", actor_id="1001", place_id="2002", role_ref_id="3003")\n'
        'polls.create(guild_id=1, channel_id=2, user_id=3)\n'
    )})
    assert core_fluxer_log_offenders(tmp_path) == []


# The process configs and the shared parsers they call. A variable read through a shared helper is found where the helper
# is called with the literal name, so every file that reads one is listed here.
CONFIG_FILES = (
    PROJECT / "src" / "lamppost_fluxer" / "config.py",
    PROJECT / "src" / "lamppost_web" / "config.py",
    PROJECT / "src" / "lamppost" / "config_parse.py",
)
ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]*")


def config_env_names(source: str) -> set[str]:
    """Every environment name the config reads: `helper(env, "NAME", ...)` or `env.get("NAME", ...)`, with a literal name."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        first = node.args[0]
        if isinstance(node.func, ast.Attribute) and node.func.attr == "get" and \
                isinstance(node.func.value, ast.Name) and node.func.value.id == "env":
            target: ast.expr | None = first
        elif isinstance(first, ast.Name) and first.id == "env" and len(node.args) >= 2:
            target = node.args[1]
        else:
            continue
        if isinstance(target, ast.Constant) and isinstance(target.value, str) and ENV_NAME.fullmatch(target.value):
            names.add(target.value)
    return names


def test_every_config_variable_is_documented():
    names: set[str] = set()
    for path in CONFIG_FILES:
        names |= config_env_names(path.read_text(encoding="utf-8"))
    assert {"STATS_HEATMAP_BLOCKS", "LOG_LEVEL", "SESSION_TIME_ZONE", "WEB_BIND", "WEB_PORT"} <= names   # the scan sees them
    readme = (PROJECT / "README.md").read_text(encoding="utf-8")
    example = (PROJECT / ".env.example").read_text(encoding="utf-8")
    missing = sorted(name for name in names if name not in readme or name not in example)
    assert not missing, f"config variables missing from README.md or .env.example: {missing}"


# The heatmap drawing helper (Phase 7). Pillow is imported only by the drawing packages (lamppost_draw, and
# lamppost_web if it ever needs it) and by tests/test_draw.py, which decodes the PNG it draws. lamppost_draw imports
# from the project only lamppost.views and lamppost.stats.
PIL_ALLOWED = ("src/lamppost_draw/", "src/lamppost_web/", "tests/test_draw.py")
DRAW_FORBIDDEN = (
    "lamppost_fluxer", "lamppost_sources", "lamppost_web", "fluxer_panel", "fluxer_client", "aiohttp", "yarl",
    "mcstatus", "a2s",
)
DRAW_ALLOWED_PROJECT = ("lamppost.views", "lamppost.stats")


def pil_import_offenders(root: Path) -> list[str]:
    """`path: module` for each PIL import under src, tools and tests that is outside the allowed paths."""
    offenders = []
    for rel in ("src", "tools", "tests"):
        base = root / rel
        if not base.is_dir():
            continue
        for entry in boundary_offenders(base, forbidden=("PIL",)):
            path, module = entry.split(": ", 1)
            full = f"{rel}/{path}"
            if not full.startswith(PIL_ALLOWED):
                offenders.append(f"{full}: {module}")
    return sorted(offenders)


def test_only_the_drawing_packages_import_pil():
    # Guard against a vacuous pass: the drawing package must exist before its imports can be checked.
    assert (PROJECT / "src" / "lamppost_draw" / "heatmap.py").is_file(), "lamppost_draw package is missing"
    assert pil_import_offenders(PROJECT) == []


def test_pil_import_offenders_flags_planted_violations(tmp_path):
    (tmp_path / "src" / "lamppost").mkdir(parents=True)
    (tmp_path / "src" / "lamppost" / "x.py").write_text("import PIL.Image\n", "utf-8")
    (tmp_path / "src" / "lamppost_draw").mkdir()
    (tmp_path / "src" / "lamppost_draw" / "ok.py").write_text("from PIL import Image\n", "utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_draw.py").write_text("from PIL import Image\n", "utf-8")
    (tmp_path / "tests" / "test_other.py").write_text("from PIL import Image\n", "utf-8")
    assert pil_import_offenders(tmp_path) == [
        "src/lamppost/x.py: PIL.Image",
        "tests/test_other.py: PIL",
    ]


def test_lamppost_draw_imports_only_the_views_and_stats():
    draw = PROJECT / "src" / "lamppost_draw"
    assert (draw / "heatmap.py").is_file(), "lamppost_draw package is missing"
    assert boundary_offenders(draw, forbidden=DRAW_FORBIDDEN, allowed_project=DRAW_ALLOWED_PROJECT) == []


def test_lamppost_draw_boundary_flags_a_planted_import(tmp_path):
    draw = tmp_path / "src" / "lamppost_draw"
    draw.mkdir(parents=True)
    (draw / "x.py").write_text(
        "from lamppost.domain.cards import Card\n"
        "from lamppost.views import WeeklyReport\n"
        "from lamppost.stats.template import Block\n"
        "import aiohttp\n",
        "utf-8",
    )
    offenders = boundary_offenders(draw, forbidden=DRAW_FORBIDDEN, allowed_project=DRAW_ALLOWED_PROJECT)
    assert sorted(offenders) == ["x.py: aiohttp", "x.py: lamppost.domain.cards"]
