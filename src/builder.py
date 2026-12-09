#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""getBible JSON API v3 builder using the official SWORD engine boundary."""

import argparse
import glob
import json
import logging
import os
import shutil
import sys
import time
from dataclasses import dataclass

_src_dir = os.path.dirname(os.path.abspath(__file__))
if _src_dir not in sys.path:
    sys.path.insert(0, _src_dir)

from converter import ConversionConfig
from download import download_modules, download_published_book_names
from file_ops import clean_empty_files, move_public_hash_files
from getbiblesword_converter import GetBibleSwordConverter
from getbiblesword_reader import GetBibleSwordReader, materialize_sword_root
from git_ops import GitRepository, push_all_repos
from hasher import DEFAULT_API_BASE_URL, RESERVED_ROOT_NAMES, ContentHasher
from openapi import describe_tree, mount_from_base_url, normalize_base_url
from publication_policy import PublicationPolicy


log = logging.getLogger("builder")


@dataclass
class BuildConfig:
    base_dir: str
    api_path: str
    zip_dir: str
    bible_conf: str
    config_file: str
    conf_dir: str
    repo_hash: str
    repo_scripture: str
    download: bool = True
    pull: bool = False
    push: bool = False
    hash_only: bool = False
    test: bool = False
    dry: bool = False
    set_active: bool = False
    github: bool = False
    verbose: bool = False
    contracts_dir: str = ""
    sword_root: str = ""
    getbiblesword: str = "getbiblesword"
    publication_policy: str = ""
    api_base_url: str = DEFAULT_API_BASE_URL
    schema_dir: str = ""

    @classmethod
    def from_args(cls, argv=None):
        args = _parse_raw_args(argv)
        return cls(
            base_dir=args.base_dir,
            api_path=args.api,
            zip_dir=args.zip_dir,
            bible_conf=args.bible_conf,
            config_file=args.config_file,
            conf_dir=os.path.join(args.base_dir, "conf"),
            repo_hash=args.repo_hash,
            repo_scripture=args.repo_scripture,
            download=args.download,
            pull=args.pull,
            push=args.push,
            hash_only=args.hash_only,
            test=args.test,
            dry=args.dry,
            set_active=args.set_active,
            github=args.github,
            verbose=args.verbose,
            contracts_dir=args.contracts_dir,
            sword_root=args.sword_root,
            getbiblesword=args.getbiblesword,
            publication_policy=args.publication_policy,
            api_base_url=args.api_base_url,
            schema_dir=os.path.join(args.base_dir, "schema"),
        )


class BuildPipeline:
    """Fail-closed build pipeline rooted in validated getBibleSWORD contracts."""

    def __init__(self, config):
        self._config = config
        self._scripture_path = config.api_path + "_scripture"
        self._hash_path = config.api_path
        self._scripture_repo = GitRepository(
            self._scripture_path,
            config.repo_scripture,
        )
        self._hash_repo = GitRepository(
            self._hash_path,
            config.repo_hash,
        )
        self._api_base_url = None

    def run(self):
        start_time = time.time()
        # The public base URL shapes every index url field and the tree
        # description: an unusable value fails here, before any download,
        # checkout, or hashing touches disk.
        self._api_base_url = normalize_base_url(self._config.api_base_url)
        if not self._config.hash_only:
            try:
                module_names = self._authorized_modules()
                self._download(module_names)
                self._prepare_scripture_repo()
                contracts = self._extract_contracts(module_names)
                self._convert_contracts(contracts, total=len(module_names))
                self._clean()
            finally:
                self._cleanup_transient_inputs()
        self._scripture_repo.validate_output()
        self._hash()
        self._describe()
        self._prepare_hash_repo()
        self._copy_public_files()
        if self._config.push:
            self._push()
        log.info("Build complete in %.1f seconds.", time.time() - start_time)

    def _authorized_modules(self):
        with open(self._config.bible_conf, "r", encoding="utf-8") as stream:
            module_map = json.load(stream)
        reserved = sorted(set(module_map.values()) & RESERVED_ROOT_NAMES)
        if reserved:
            raise RuntimeError(
                "module map uses reserved root document name(s) as abbreviation: "
                + ", ".join(reserved)
            )
        policy = PublicationPolicy.from_file(self._config.publication_policy)
        policy.require_approved(module_map)
        return list(module_map)

    def _download(self, module_names):
        if not self._config.download:
            return
        log.info("Downloading %d publication-approved Crosswire modules...", len(module_names))
        if os.path.isdir(self._config.zip_dir):
            shutil.rmtree(self._config.zip_dir)
        os.makedirs(self._config.zip_dir, exist_ok=True)
        download_modules(module_names, self._config.zip_dir)

    def _prepare_scripture_repo(self):
        self._scripture_repo.prepare(pull=self._config.pull)

    def _extract_contracts(self, module_names):
        archive_by_module = {
            os.path.basename(path)[:-4]: path
            for path in glob.glob(os.path.join(self._config.zip_dir, "*.zip"))
        }
        missing = sorted(set(module_names) - archive_by_module.keys())
        if missing:
            raise RuntimeError("downloaded module set is incomplete: " + ", ".join(missing))

        if os.path.isdir(self._config.sword_root):
            shutil.rmtree(self._config.sword_root)
        if os.path.isdir(self._config.contracts_dir):
            shutil.rmtree(self._config.contracts_dir)
        os.makedirs(self._config.contracts_dir, exist_ok=True)
        archives = [archive_by_module[module] for module in module_names]
        materialize_sword_root(archives, self._config.sword_root)

        reader = GetBibleSwordReader(self._config.getbiblesword)
        for index, module_name in enumerate(module_names, 1):
            output = os.path.join(self._config.contracts_dir, f"{module_name}.ndjson")
            log.info("[%d/%d] Extracting %s", index, len(module_names), module_name)
            summary = reader.extract(module_name, self._config.sword_root, output)
            log.info(
                "Validated %s: %d entries, %d artifacts, %s",
                module_name,
                summary.entries,
                summary.artifacts,
                summary.stream_sha256,
            )
            yield module_name, output, summary

    def _convert_contracts(self, contracts, *, total):
        conversion_config = ConversionConfig.from_files(
            self._config.conf_dir, self._config.bible_conf
        )
        converter = GetBibleSwordConverter(
            conversion_config, self._scripture_path, conf_dir=self._config.conf_dir
        )
        published_indexes = {}
        for index, (module_name, contract, summary) in enumerate(contracts, 1):
            log.info("[%d/%d] Rendering %s", index, total, module_name)
            try:
                prepared = converter.prepare(contract, module_name=module_name, summary=summary)
                edition = prepared.bible["abbreviation"]
                if self._config.download and prepared.unmapped_book_names and edition not in published_indexes:
                    published_indexes[edition] = download_published_book_names(edition)
                converter.write(prepared, published_indexes.get(edition))
                del prepared  # Release this translation before projecting the next one.
            finally:
                try:
                    os.unlink(contract)
                except FileNotFoundError:
                    pass
        log.info("Native JSON build complete.")

    def _clean(self):
        files_removed, directories_removed = clean_empty_files(self._scripture_path)
        log.info("Cleaned %d files, %d dirs", files_removed, directories_removed)

    def _cleanup_transient_inputs(self):
        """Discard reproducible module, SWORD-root, and contract working data."""
        repository_root = os.path.realpath(os.path.abspath(self._config.base_dir))
        publication_roots = (
            os.path.realpath(os.path.abspath(self._scripture_path)),
            os.path.realpath(os.path.abspath(self._hash_path)),
        )
        for label, path in (
            ("downloaded module ZIPs", self._config.zip_dir),
            ("materialized SWORD root", self._config.sword_root),
            ("validated NDJSON contracts", self._config.contracts_dir),
        ):
            if not path:
                continue
            requested = os.path.abspath(path)
            absolute = os.path.realpath(requested)
            if requested != absolute:
                raise RuntimeError(
                    f"refusing to clean symlinked transient {label} path: {requested}"
                )
            encompasses_repository = _contains_path(absolute, repository_root)
            overlaps_publication = any(
                _contains_path(absolute, publication_root)
                or _contains_path(publication_root, absolute)
                for publication_root in publication_roots
            )
            if absolute == os.path.abspath(os.sep) or encompasses_repository or overlaps_publication:
                raise RuntimeError(
                    f"refusing to clean unsafe transient {label} path: {absolute}"
                )
            if os.path.isdir(absolute):
                shutil.rmtree(absolute)
                log.info("Discarded transient %s: %s", label, absolute)
            elif os.path.lexists(absolute):
                raise RuntimeError(
                    f"refusing to clean non-directory transient {label} path: {absolute}"
                )

    def _hash(self):
        ContentHasher(
            self._scripture_path, api_base_url=self._api_base_url
        ).hash_all()

    def _describe(self):
        """Write the OpenAPI description of the hashed tree at its root."""
        schema_dir = self._config.schema_dir or os.path.join(
            self._config.base_dir, "schema"
        )
        document = describe_tree(
            self._scripture_path,
            mount=mount_from_base_url(self._api_base_url),
            schema_dir=schema_dir,
        )
        log.info("Described the generated tree in %s", document)

    def _prepare_hash_repo(self):
        self._hash_repo.prepare(pull=self._config.pull)

    def _copy_public_files(self):
        copied = move_public_hash_files(self._scripture_path, self._hash_path)
        log.info("Copied %d public hash files", copied)

    def _push(self):
        push_all_repos(self._scripture_repo, self._hash_repo)


def _contains_path(container, candidate):
    """Return whether ``container`` is ``candidate`` or one of its ancestors."""
    try:
        return os.path.commonpath((container, candidate)) == container
    except ValueError:
        return False


def _parse_raw_args(argv=None):
    parser = argparse.ArgumentParser(
        description="getBible JSON API v3 Builder",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    default_base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    default_conf = os.path.join(default_base, "conf")
    parser.add_argument("--api", default=os.path.join(default_base, "v3"))
    parser.add_argument("--zip", dest="zip_dir", default=os.path.join(default_base, "sword_zip"))
    parser.add_argument(
        "--bconf", dest="bible_conf",
        default=os.path.join(default_conf, "CrosswireModulesMap.json"),
    )
    parser.add_argument("--conf", dest="config_file", default=os.path.join(default_conf, ".config"))
    parser.add_argument(
        "--contracts", dest="contracts_dir",
        default=os.path.join(default_base, "sword_contracts"),
        help="validated NDJSON contract working directory",
    )
    parser.add_argument(
        "--sword-root", default=os.path.join(default_base, "sword_root"),
        help="materialized SWORD installation working directory",
    )
    parser.add_argument(
        "--getbiblesword", default=os.environ.get("GETBIBLESWORD_BIN", "getbiblesword"),
        help="path or command name for the getBibleSWORD executable",
    )
    parser.add_argument(
        "--publication-policy",
        default=os.path.join(default_conf, "PublicationPolicy.json"),
        help="default-deny module publication approval manifest",
    )
    parser.add_argument(
        "--api-base-url", default=DEFAULT_API_BASE_URL,
        help=(
            "public base URL recorded in the generated index files: a host plus "
            "one version segment, which is the mount openapi.json describes"
        ),
    )
    parser.add_argument("--pull", action="store_true")
    parser.add_argument("--push", action="store_true")
    parser.add_argument("-d", "--no-download", dest="download", action="store_false", default=True)
    parser.add_argument("--hash-only", action="store_true")
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--dry", action="store_true")
    parser.add_argument("--set-active", action="store_true")
    parser.add_argument("--repo-hash", default="git@github.com:getbible/v3.git")
    parser.add_argument("--repo-scripture", default="")
    parser.add_argument("--github", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    args.base_dir = default_base
    if args.test:
        args.bible_conf = os.path.join(default_conf, "CrosswireModulesMapTest.json")
        args.api = os.path.join(default_base, "v3t")
        args.zip_dir = os.path.join(default_base, "sword_zipt")
        args.contracts_dir = os.path.join(default_base, "sword_contractst")
        args.sword_root = os.path.join(default_base, "sword_roott")
    allow_download = args.download
    _apply_config_file(args)
    args.download = args.download and allow_download
    return args


def _apply_config_file(args):
    if not os.path.isfile(args.config_file):
        return
    config = {}
    with open(args.config_file, "r", encoding="utf-8") as stream:
        for line in stream:
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                key, value = line.split("=", 1)
                config[key.strip()] = value.strip()
    mapping = {
        "getbible.api": "api",
        "getbible.zip": "zip_dir",
        "getbible.bconf": "bible_conf",
        "getbible.repo-hash": "repo_hash",
        "getbible.repo-scripture": "repo_scripture",
        "getbible.contracts": "contracts_dir",
        "getbible.sword-root": "sword_root",
        "getbible.getbiblesword": "getbiblesword",
        "getbible.publication-policy": "publication_policy",
        "getbible.api-base-url": "api_base_url",
    }
    for config_key, attribute in mapping.items():
        if config.get(config_key):
            setattr(args, attribute, config[config_key])
    for config_key, attribute in {
        "getbible.download": "download",
        "getbible.pull": "pull",
        "getbible.push": "push",
        "getbible.hashonly": "hash_only",
    }.items():
        if config_key in config:
            setattr(args, attribute, config[config_key] == "1")


def parse_args(argv=None):
    return _parse_raw_args(argv)


def run_build(args):
    config = BuildConfig.from_args([])
    config.base_dir = args.base_dir
    config.api_path = args.api
    config.zip_dir = args.zip_dir
    config.bible_conf = args.bible_conf
    config.config_file = getattr(args, "config_file", "")
    config.conf_dir = os.path.join(args.base_dir, "conf")
    config.repo_hash = args.repo_hash
    config.repo_scripture = args.repo_scripture
    config.schema_dir = os.path.join(args.base_dir, "schema")
    for name in (
        "download", "pull", "push", "hash_only", "test", "dry", "set_active",
        "github", "verbose", "contracts_dir", "sword_root", "getbiblesword",
        "publication_policy", "api_base_url",
    ):
        if hasattr(args, name):
            setattr(config, name, getattr(args, name))
    BuildPipeline(config).run()


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    if args.dry:
        for name in (
            "api", "zip_dir", "bible_conf", "contracts_dir", "sword_root",
            "getbiblesword", "publication_policy", "api_base_url", "download",
            "hash_only", "pull", "push", "test", "repo_hash", "repo_scripture",
        ):
            print(f"{name}: {getattr(args, name)}")
        return 0
    if args.set_active:
        from git_ops import set_active
        set_active(args.base_dir)
        return 0
    try:
        run_build(args)
        return 0
    except Exception:
        log.exception("Build failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
