#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Install the checksum-verified getBibleSWORD release selected by policy.

The checked-in release policy is the default authority for every workflow.
Operators can still pass an exact version when reproducing or investigating an
older build.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import os
import platform
import re
import stat
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath


OFFICIAL_REPOSITORY = "getbible/getbiblesword"
REGISTRY = "https://get.vastdevelopmentmethod.com"
PACKAGE_URL = f"{REGISTRY}/api/packages/getBible/generic/getbiblesword"
VERSIONS_URL = f"{REGISTRY}/getBible/-/packages/generic/getbiblesword/versions"
_STABLE_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")

POLICY_SCHEMA = "getbiblesword-release-policy/v1"
DEFAULT_POLICY = (
    Path(__file__).resolve().parents[1] / "conf" / "GetBibleSwordRelease.json"
)
_VERSION_PATTERN = re.compile(
    r"^v?([0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?)$"
)
_REPOSITORY_PATTERN = re.compile(r"^[0-9A-Za-z_.-]+/[0-9A-Za-z_.-]+$")
_DOWNLOAD_ATTEMPTS = 4
_RETRYABLE_HTTP_STATUSES = {408, 429, 500, 502, 503, 504}
_MAX_RETRY_DELAY = 60


class InstallError(RuntimeError):
    pass


class DownloadError(InstallError):
    """A transient transport failure that persisted through bounded retries."""


@dataclass(frozen=True)
class ReleasePolicy:
    """Central selection policy shared by local and GitHub builds."""

    repository: str
    version: str


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    digest: str | None
    fallback_url: str | None = None


@dataclass(frozen=True)
class Release:
    version: str
    release_id: int
    release_url: str
    assets: list[Asset]
    manifest_url: str | None = None
    source_commit: str | None = None

    def asset(self, name: str) -> Asset:
        matches = [asset for asset in self.assets if asset.name == name]
        if len(matches) != 1:
            raise InstallError(f"release must contain exactly one {name!r} asset")
        return matches[0]


@dataclass(frozen=True)
class InstalledRelease:
    """Auditable facts about the exact release installed for this build."""

    repository: str
    release_id: int
    release_url: str
    tag: str
    version: str
    asset: str
    sha256: str
    executable: str
    manifest_url: str | None = None
    source_commit: str | None = None


def _retry_delay(attempt: int, retry_after: str | None) -> float:
    delay = 2 ** (attempt - 1)
    if retry_after is not None:
        try:
            delay = max(delay, int(retry_after))
        except ValueError:
            try:
                delay = max(delay, parsedate_to_datetime(retry_after).timestamp() - time.time())
            except (ValueError, TypeError, OverflowError):
                pass
    return min(delay, _MAX_RETRY_DELAY)


class _RegistryRedirects(urllib.request.HTTPRedirectHandler):
    # Package files and the versions catalogue have direct URLs.
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


_registry_opener = urllib.request.build_opener(_RegistryRedirects())


def _request(url: str, *, accept: str) -> bytes:
    """Retry the same resource without changing the resolved release.

    The whole response must arrive before it is returned. A failed or truncated
    transfer is discarded, and integrity checks remain the caller's obligation.
    """
    headers = {
        "Accept": accept,
        "User-Agent": "getbible-v3-builder",
    }
    if url.startswith(REGISTRY + "/"):
        open_request = _registry_opener.open
    else:
        open_request = urllib.request.urlopen
        headers["X-GitHub-Api-Version"] = "2022-11-28"
    for attempt in range(1, _DOWNLOAD_ATTEMPTS + 1):
        retry_after = None
        try:
            with open_request(
                urllib.request.Request(url, headers=headers), timeout=120
            ) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            exc.close()
            if exc.code not in _RETRYABLE_HTTP_STATUSES:
                raise InstallError(f"HTTP {exc.code} for {url}") from exc
            failure = exc
            detail = f"HTTP {exc.code}"
        except (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            http.client.IncompleteRead,
        ) as exc:
            failure = exc
            detail = type(exc).__name__
        if attempt == _DOWNLOAD_ATTEMPTS:
            raise DownloadError(
                f"download failed after {attempt} attempts ({detail}) for {url}"
            ) from failure
        delay = _retry_delay(attempt, retry_after)
        print(
            f"warning: {detail} downloading {url}; "
            f"retry {attempt + 1}/{_DOWNLOAD_ATTEMPTS} in {delay:g}s",
            file=sys.stderr,
        )
        time.sleep(delay)
    raise AssertionError("download retry loop did not terminate")


def _requested_version(version: str) -> str:
    if version == "latest":
        return version
    match = _VERSION_PATTERN.fullmatch(version)
    if not match:
        raise InstallError("version must be 'latest' or a semantic release version")
    return match.group(1)


def load_release_policy(path: str | Path) -> ReleasePolicy:
    """Load and strictly validate the central getBibleSWORD release policy."""

    source = Path(path).resolve()
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise InstallError(f"release policy is missing: {source}") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise InstallError(f"release policy is not valid UTF-8 JSON: {source}") from exc
    if not isinstance(document, dict):
        raise InstallError("release policy must be a JSON object")
    expected_fields = {"schema", "repository", "version"}
    if set(document) != expected_fields:
        raise InstallError(
            "release policy fields must be exactly: "
            + ", ".join(sorted(expected_fields))
        )
    if document["schema"] != POLICY_SCHEMA:
        raise InstallError(f"unsupported release policy schema: {document['schema']!r}")
    repository = document["repository"]
    if (
        not isinstance(repository, str)
        or _REPOSITORY_PATTERN.fullmatch(repository) is None
    ):
        raise InstallError("release policy repository must be in owner/name form")
    version = document["version"]
    if not isinstance(version, str):
        raise InstallError("release policy version must be a string")
    return ReleasePolicy(
        repository=repository,
        version=_requested_version(version),
    )


def _github_release(repository: str, version: str) -> Release:
    requested = _requested_version(version)
    endpoint = (
        f"https://api.github.com/repos/{repository}/releases/latest"
        if requested == "latest"
        else f"https://api.github.com/repos/{repository}/releases/tags/v{requested}"
    )
    payload = _request(
        endpoint,
        accept="application/vnd.github+json",
    )
    try:
        release = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise InstallError("GitHub returned invalid release metadata") from exc
    tag = release.get("tag_name")
    if not isinstance(tag, str):
        raise InstallError("release metadata has no tag")
    match = _VERSION_PATTERN.fullmatch(tag)
    if not match:
        raise InstallError("release tag is not a supported semantic version")
    resolved = match.group(1)
    if requested != "latest" and resolved != requested:
        raise InstallError("release tag does not match the requested version")
    if release.get("draft") is True or release.get("prerelease") is True:
        raise InstallError("draft and prerelease builds are not installable")
    if not isinstance(release.get("id"), int):
        raise InstallError("release metadata has no numeric id")
    return Release(
        version=resolved,
        release_id=release["id"],
        release_url=str(release.get("html_url", "")),
        assets=[
            Asset(
                name=asset["name"],
                url=asset["url"],
                digest=asset.get("digest"),
                fallback_url=asset.get("browser_download_url"),
            )
            for asset in release.get("assets", [])
            if isinstance(asset, dict)
            and isinstance(asset.get("name"), str)
            and isinstance(asset.get("url"), str)
        ],
    )


class _VersionsPage(HTMLParser):
    """Read schema-2 package records and their files inside the VDM catalogue."""

    def __init__(self, page: int):
        super().__init__()
        self.page = page
        self.next_page: int | None = None
        self.versions: list[str] = []
        self.found_catalogue = False
        self.depth = 0
        self.record_depth = 0
        self.version = ""

    def handle_starttag(self, tag, attributes):
        if tag != "div":
            return
        attrs = dict(attributes)
        if attrs.get("id") == "vdm-package-data":
            if self.found_catalogue or attrs.get("data-schema") != "2":
                raise InstallError("invalid VDM versions catalogue schema")
            if attrs.get("data-page") != str(self.page):
                raise InstallError("VDM returned the wrong catalogue page")
            next_page = attrs.get("data-next-page")
            if next_page != "":
                if not next_page or not re.fullmatch("[1-9][0-9]*", next_page):
                    raise InstallError("invalid VDM catalogue pagination")
                self.next_page = int(next_page)
                if self.next_page <= self.page:
                    raise InstallError("VDM catalogue pagination did not advance")
            self.found_catalogue = True
            self.depth = 1
            return
        if not self.depth:
            return
        self.depth += 1
        classes = (attrs.get("class") or "").split()
        if "vdm-package-record" in classes:
            if self.record_depth:
                raise InstallError("nested package record in VDM catalogue")
            self.record_depth = self.depth
            if attrs.get("data-type") == "generic" and attrs.get("data-name") == "getbiblesword":
                version = attrs.get("data-version") or ""
                if _STABLE_VERSION.fullmatch(version):
                    self.version = version
        elif self.version and "vdm-package-file" in classes:
            if attrs.get("data-filename") == "release.json":
                self.versions.append(self.version)

    def handle_endtag(self, tag):
        if tag == "div" and self.depth:
            if self.record_depth == self.depth:
                self.version = ""
                self.record_depth = 0
            self.depth -= 1


def _latest_vdm_version() -> str:
    versions = []
    page = 1
    while True:
        url = VERSIONS_URL if page == 1 else f"{VERSIONS_URL}?page={page}"
        body = _request(url, accept="text/html")
        catalogue = _VersionsPage(page)
        try:
            catalogue.feed(body.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise InstallError("VDM versions catalogue is not UTF-8") from exc
        catalogue.close()
        if not catalogue.found_catalogue or catalogue.depth:
            raise InstallError("incomplete VDM versions catalogue")
        versions.extend(catalogue.versions)
        if catalogue.next_page is None:
            break
        page = catalogue.next_page
    if not versions:
        raise InstallError("VDM has no complete stable getbiblesword release")
    return max(versions, key=lambda version: tuple(map(int, version.split("."))))


def _vdm_release(version: str) -> Release:
    resolved = _requested_version(version)
    if resolved == "latest":
        resolved = _latest_vdm_version()
    if not _STABLE_VERSION.fullmatch(resolved):
        raise InstallError("VDM distributes stable X.Y.Z releases only")
    base = f"{PACKAGE_URL}/{resolved}"
    manifest_url = f"{base}/release.json"
    try:
        manifest = json.loads(_request(manifest_url, accept="application/json"))
    except ValueError as exc:
        raise InstallError("VDM returned invalid release metadata") from exc
    if not isinstance(manifest, dict) or manifest.get("schema") != "getbiblesword-distribution/v1":
        raise InstallError("unsupported VDM release manifest")
    if (manifest.get("repository"), manifest.get("version"), manifest.get("tag")) != (
        OFFICIAL_REPOSITORY, resolved, f"v{resolved}"
    ):
        raise InstallError("VDM manifest does not match the requested release")
    release_id = manifest.get("release_id")
    commit = manifest.get("source_commit")
    if type(release_id) is not int or release_id <= 0:
        raise InstallError("VDM manifest has an invalid release ID")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise InstallError("VDM manifest has an invalid source commit")
    entries = manifest.get("assets")
    if not isinstance(entries, dict):
        raise InstallError("VDM manifest has no asset digests")
    assets = []
    for name, digest in entries.items():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise InstallError("VDM manifest contains an invalid asset name")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise InstallError(f"VDM manifest contains an invalid SHA-256 for {name}")
        assets.append(Asset(name, f"{base}/{name}", f"sha256:{digest}"))
    return Release(
        version=resolved,
        release_id=release_id,
        release_url=f"https://github.com/{OFFICIAL_REPOSITORY}/releases/tag/v{resolved}",
        assets=assets,
        manifest_url=manifest_url,
        source_commit=commit,
    )


def _architecture() -> str:
    machine = platform.machine().lower()
    if machine in {"x86_64", "amd64"}:
        return "x86_64"
    if machine in {"aarch64", "arm64"}:
        return "arm64"
    raise InstallError(f"unsupported machine architecture: {machine}")


def _download_asset(asset: Asset) -> bytes:
    try:
        data = _request(asset.url, accept="application/octet-stream")
    except DownloadError:
        # A fork's GitHub release can expose a second route to the same asset.
        if not asset.fallback_url or asset.fallback_url == asset.url:
            raise
        print("warning: retrying the release asset at its public download URL", file=sys.stderr)
        data = _request(asset.fallback_url, accept="application/octet-stream")
    if asset.digest is not None and asset.digest != "sha256:" + hashlib.sha256(data).hexdigest():
        raise InstallError(f"release asset digest does not match {asset.name}")
    return data


def _expected_digest(checksum: bytes, archive_name: str) -> str:
    try:
        text = checksum.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise InstallError("checksum asset is not ASCII") from exc
    match = re.fullmatch(r"([0-9a-f]{64})\s+\*?([^\s]+)", text)
    if not match or match.group(2) != archive_name:
        raise InstallError("checksum asset has an unexpected format or filename")
    return match.group(1)


def _extract_executable(archive_bytes: bytes, destination: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
        candidates = []
        for member in archive.getmembers():
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise InstallError("release archive contains an unsafe path")
            is_executable_path = (
                path.parts[-3:] == ("usr", "bin", "getbiblesword")
            )
            if is_executable_path and not member.isfile():
                raise InstallError(
                    "getbiblesword executable in the release archive "
                    "must be a regular file"
                )
            if is_executable_path:
                candidates.append(member)
        if len(candidates) != 1:
            raise InstallError("release archive does not contain one getbiblesword executable")
        source = archive.extractfile(candidates[0])
        if source is None:
            raise InstallError("could not read getbiblesword from the release archive")
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", dir=destination.parent
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as output:
                while chunk := source.read(1024 * 1024):
                    output.write(chunk)
            temporary.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR |
                            stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)


def install_release(repository: str, version: str, destination: str) -> InstalledRelease:
    architecture = _architecture()
    if repository.casefold() == OFFICIAL_REPOSITORY:
        release = _vdm_release(version)
    else:
        if not _REPOSITORY_PATTERN.fullmatch(repository):
            raise InstallError("repository must be in owner/name form")
        release = _github_release(repository, version)
    archive_name = f"getbiblesword-{release.version}-linux-{architecture}.tar.gz"
    archive = _download_asset(release.asset(archive_name))
    checksum = _download_asset(release.asset(archive_name + ".sha256"))
    expected = _expected_digest(checksum, archive_name)
    actual = hashlib.sha256(archive).hexdigest()
    if actual != expected:
        raise InstallError("getBibleSWORD release checksum verification failed")
    target = Path(destination).resolve()
    _extract_executable(archive, target)
    return InstalledRelease(
        repository=repository,
        release_id=release.release_id,
        release_url=release.release_url,
        tag=f"v{release.version}",
        version=release.version,
        asset=archive_name,
        sha256=actual,
        executable=str(target),
        manifest_url=release.manifest_url,
        source_commit=release.source_commit,
    )


def _write_metadata(installed: InstalledRelease, destination: str) -> Path:
    target = Path(destination).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", dir=target.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            fields = {key: value for key, value in asdict(installed).items() if value is not None}
            json.dump(fields, output, sort_keys=True, separators=(",", ":"))
            output.write("\n")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def install(repository: str, version: str, destination: str) -> Path:
    """Compatibility wrapper returning only the installed executable path."""

    return Path(install_release(repository, version, destination).executable)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--policy",
        default=str(DEFAULT_POLICY),
        help="central release-policy JSON file",
    )
    parser.add_argument(
        "--repository",
        help="override the policy repository for reproduction",
    )
    parser.add_argument(
        "--version",
        help="override the policy with a semantic release version or 'latest'",
    )
    parser.add_argument("--destination", default=".tools/getbiblesword")
    parser.add_argument(
        "--metadata",
        default=".tools/getbiblesword-release.json",
        help="write exact resolved release provenance to this JSON file",
    )
    args = parser.parse_args(argv)
    try:
        policy = load_release_policy(args.policy)
        repository = (
            args.repository
            or os.environ.get("GETBIBLESWORD_REPOSITORY")
            or policy.repository
        )
        version = (
            args.version
            or os.environ.get("GETBIBLESWORD_VERSION")
            or policy.version
        )
        installed = install_release(repository, version, args.destination)
        metadata = _write_metadata(installed, args.metadata)
    except InstallError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"installed getBibleSWORD {installed.tag} at {installed.executable}")
    print(f"release metadata: {metadata}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
