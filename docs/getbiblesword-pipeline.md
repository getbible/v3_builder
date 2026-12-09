# GetBibleSWORD pipeline

Builder v3 uses the official CrossWire SWORD engine through the separately
released `getbiblesword` executable. The executable is a subprocess dependency,
not an in-process Python extension, so the C++/GPL extraction boundary remains
explicit and both projects can release and test independently.

## Trust and publication flow

1. Builder loads the requested module map.
2. `conf/PublicationPolicy.json` must explicitly approve every module.
3. Builder freshly downloads the approved CrossWire ZIP files; no prior module or
   extraction cache is used.
4. ZIPs are installed into a fresh explicit SWORD root. Absolute paths, traversal,
   links, oversized archives, and conflicting files are rejected.
5. `conf/GetBibleSwordRelease.json` selects the GetBibleSWORD release for every
   workflow. Its `latest` policy resolves one exact stable release and checksum
   for the build before extraction begins.
6. Builder independently validates the complete v1 stream: zero-based sequence,
   LF framing, byte envelopes, artifact groups, counts, diagnostics, successful
   footer, and exact stream SHA-256.
7. Python streams the validated entries into compact translation, book, chapter,
   and verse JSON. Source OSIS identities and verified name aliases resolve the
   established numbers from `conf/bookNumbers.json`. A previously unseen book
   receives a deterministic extension number derived from its source identity.
   This never uses a testament-local index as an API address. Distinct source
   books cannot silently merge under one number. Text, complete token/span data,
   paragraph markers, book titles, chapter-level `editorial` including full footnotes, separate chapter
   `reference` objects, retained source content, and introductions
   are preserved. Introduction/title-only books remain present; empty canon
   positions do not manufacture output.
8. The module ZIPs, SWORD root, and contracts are discarded after the build
   attempt, including a failed conversion.
9. Generated Scripture files pass hard-size and filesystem safety gates before
   hashing. Content growth is accepted as upstream data rather than treated as a
   corruption signal.
10. Hashing writes the checksum and index files, each with a `.sha` sibling like
    every other JSON document. `openapi.json`, the host-free description of the
    hashed tree, is then generated from the translations of the build and the
    schemas under `schema/`, with its own `.sha` beside it.
11. Scripture publication completes before the derived hash repository is
    attempted. Any Git error fails the workflow; permanent remote rejections are
    not retried.

The build therefore fails closed. It does not publish a partial catalog when a
module is missing, extraction or validation fails, an unmapped record appears, a
generated file is unsafe or too large, or publication fails.

Publishing workflows are serialized per destination repository. JSON files are
written through same-directory temporary files and atomically replaced; an
incomplete temporary write is a publication error and cannot enter hashes or a
Git commit.

## Lossless input, lean output

The NDJSON contract is authoritative only while a build is running. Its base64
values preserve exact bytes for validation and semantic derivation; optional UTF-8
members are convenience projections. The contract is not an archive and is
never published.

The generated tree keeps its established translation/book/chapter/verse fields
and complete token/span model. It projects supported OSIS, ThML, GBF, TEI and plain-text source semantics:

- ordered chapter-level `editorial` entries: headings anchored before a verse
  and complete inclusive paragraph ranges using only `start` and `end` verse
  numbers, plus anchored footnotes and preserved source structures;
- chapter `reference` objects containing cross-reference bodies, original targets,
  and safely resolved addresses, separate from verse/editorial fields;
- recursive source `content`, including note-local headings and paragraphs;
- `paragraph: true` on a verse that begins a paragraph;
- ordered book-level `titles` for title metadata belonging to the book;
- normalized `introduction` prose at its natural structural level.

The Builder derives `editorial` from transient title semantics and public
verse-level paragraph markers after every chapter has been streamed. It
recognizes OSIS `milestone type="x-p"`, opening `p`, and CrossWire's opening
`div type="x-p|paragraph"` forms while rejecting matching `eID` closing
milestones as starts. Headings sort into chapter reading order. When at least
one explicit paragraph start exists, ranges cover every emitted verse from the
chapter's first verse through its last; no paragraph ranges are invented for a
chapter with no source marker. Finalization then removes the transient chapter
and verse `titles` arrays. Because it happens on the shared chapter object,
translation, book, and standalone chapter files receive the same ordered array
and reference object. Legacy heading and paragraph fields retain their meanings;
new study anchors use Unicode code-point offsets or explicit unresolved alignment.

Display text is content-tolerant. Builder preserves valid UTF-8 sequences and
maps isolated historic Windows-1252/Latin-1 bytes into Unicode even when a module
incorrectly declares UTF-8. Encoding-aware source normalization is separate from authoritative raw bytes.
Supported formats pass through semantic adapters; source attributes and unknown
constructs are retained with diagnostics for unsupported interpretation. Unusable
optional markup does not reject a verse whose stripped display text is available.
Native entry attributes must be populated by rendering the current entry and
snapshotted before subsequent filters mutate them. They supplement source markup;
a native `normalized_raw` projection remains transient and never replaces raw bytes. Source paragraph formatting may
place repeated `LF`, `CR`, or `CRLF` characters before a verse; Builder removes
those leading line endings from `text` while preserving line endings inside the
verse.

Raw bytes, rendered/stripped projections, base64 values, annotation segments,
module files, exact configuration-source records, `source`, and `source_contract`
are never copied into the generated documents. Unknown v1 record types fail until
an explicit, reviewed semantic mapping exists; unknown contract major versions are
rejected.

Every document type has a JSON Schema under `schema/`. `openapi.json` embeds them
all, so the description of the tree stands alone, and the unit tests validate
generated documents against the embedded schemas so the schemas and the output
cannot drift apart unnoticed.

## Release installation

`conf/GetBibleSwordRelease.json` is the single default authority for repository
and version selection. Its schema is:

```json
{
  "schema": "getbiblesword-release-policy/v1",
  "repository": "getbible/getbiblesword",
  "version": "latest"
}
```

`scripts/install_getbiblesword.py` strictly validates that policy, resolves
GitHub's latest stable release, downloads the matching architecture asset and
`.sha256` companion, verifies the checksum and GitHub asset digest, rejects unsafe
tar paths, and installs only a regular `usr/bin/getbiblesword` member. Other
members, including the library symlinks introduced by GetBibleSWORD 0.3.0, are
never extracted. It writes exact resolved release provenance to
`.tools/getbiblesword-release.json`.

Release metadata and asset requests make at most four attempts for transient
HTTP 408, 429, 500, 502, 503, and 504 responses, connection failures, timeouts,
and incomplete response bodies. Retries use exponential delays of 1, 2, and 4
seconds; a longer `Retry-After` is honored up to 60 seconds. Permanent HTTP errors
fail immediately. If an asset API transfer still fails, the installer makes the
same bounded attempt through its public download URL from the resolved release
metadata. It never resolves `latest` again during recovery, and both download
routes must pass the same checksum and GitHub digest checks before replacing the
executable. An exhausted download leaves any previous executable and provenance
untouched and fails the job.

Every workflow invokes the installer without a duplicated repository or version.
`--version X.Y.Z`, `--repository`, and `--policy` remain explicit reproduction
and incident-investigation overrides.

## Working directories

- `sword_zip/`: freshly downloaded module archives;
- `sword_root/`: fresh explicit SWORD installation;
- `sword_contracts/`: validated NDJSON working files;
- `v3_scripture/`: generated Scripture JSON repository;
- `v3/`: generated public hash/index repository.

The first three are reproducible transient inputs. Builder removes them after
each build attempt and workflows neither cache nor upload them.

## Inspectable workflows

`.github/workflows/preview-build.yml` builds the representative test catalog with
the policy-selected latest stable binary and uploads only the generated tree
preview. The catalog includes AraSVD and WEB so both real CrossWire `div`
paragraph encodings are exercised. It never pushes to public repositories.

`.github/workflows/inspect-kjv-api.yml` is a manual, KJV-only diagnostic build. It
starts from a fresh module download and prints size reports, structural summaries,
and representative full verse records for Psalms, John, and Revelation chapters
1–5. It validates required and supported additive `editorial` fields, contiguous order values, heading
anchors, boolean canonical flags, complete non-overlapping paragraph coverage,
recursive study content, unique IDs, resolved links, and Unicode anchor bounds.
It checks that every JSON document has a matching `.sha` sibling, and that
`openapi.json` is a host-free description whose paths share one version
segment, that lists the built translation, embeds every document schema, and
matches its checksum.
It also rejects chapter/verse headings duplicated into `titles`, verse text
beginning with a line ending, missing data, malformed token/span ranges,
source-envelope leaks, symlinks, and files larger than 100 MiB. It does not cache,
upload, or publish the result.

## Candidate study extraction validation

[`.github/workflows/native-study-conformance.yml`](../.github/workflows/native-study-conformance.yml)
is a read-only PR/manual job for the native study extraction changes. It checks
out the immutable `getbible/getbiblesword` commit pinned in that workflow, builds its pinned SWORD dependency
and Release CLI, and runs Builder's real-module integration suite with
`GETBIBLESWORD_REQUIRE_NORMALIZED=1`. Candidate validation therefore requires the
new normalized-source projection, alongside the ordinary stream integrity,
semantic output, and schema checks. The native project's own CI owns its unit
and driver-conformance suites.

This test source pin is not a production version override. The central
`conf/GetBibleSwordRelease.json` remains unchanged, and ordinary integration,
smoke, preview and publication workflows continue resolving the latest stable
release. The candidate job has no publication permissions, writes no remote
repositories, uploads no extraction artifacts, and cancels stale runs when a PR
changes. Promoting the extractor still requires its separately reviewed release.

## Production gate

The Builder integration remains under review until these gates are met:

- a redistributable driver-spanning conformance corpus;
- this independent validator/reassembler passing that corpus;
- deterministic repeated extraction on supported architectures;
- maintainer review of classification and output projection;
- successful comparison against the currently published tree for all approved
  Bibles.
