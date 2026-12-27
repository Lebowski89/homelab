# Offline Ansible collection bundles

Routine CI, local development, Forgejo acceptance and Blacktop provisioning do
not contact Ansible Galaxy. They verify and install a locked, source-built
collection bundle instead.

## Source of truth and provenance

- `ansible/requirements.yml` remains the direct dependency source of truth.
- `ansible/collection-sources.yml` maps every official collection to its
  upstream repository and release tag pattern. It is read from trusted `main`
  by the explicit refresh workflow.
- `ansible/requirements.lock.yml` records every direct and transitive
  collection's locked version, official repository, release tag and exact
  commit, `upstream-source-build` origin, build tool version, artifact SHA-256,
  dependencies, licence metadata and bundle asset SHA-256.
- `ansible/collection-license-texts/` holds the canonical fallback notice used
  when an upstream source declares an SPDX licence but ships no licence file
  (currently `infisical.vault`'s `GPL-2.0-or-later` metadata).

Current artifacts are built from official upstream release tags and commits;
they are not original Galaxy tarballs and are not claimed to be byte-identical
to Galaxy-published artifacts. Each build:

1. resolves the release tag from the official repository and records its exact
   dereferenced commit;
2. clones cleanly at that tag/commit and checks the commit identity;
3. verifies `galaxy.yml` namespace, name, version and repository metadata;
4. applies `galaxy.yml` version injection only where the upstream release
   workflow itself does so (`infisical.vault`'s tag workflow injects the tag
   version; its tagged source still contains `1.0.0`);
5. builds with `ansible-galaxy collection build` from a clean `git archive`
   staging tree, normalises artifact timestamps/ownership deterministically and
   records the artifact SHA-256;
6. validates transitive dependencies against the locked set;
7. preserves upstream licence files (plus the canonical fallback when needed)
   in the bundle's `licenses/` tree and excludes private configuration names
   such as `vault.yml`, `netbox.yml`, `hosts.ini`, private keys and credential
   dumps.

A bundle contains `manifest.json`, `collections/*.tar.gz` and `licenses/**`.
The release asset is versioned by its SHA-256 prefix:
`homelab-ansible-collections-<digest16>.tar.gz`, published under release tag
`ansible-collections-<digest16>`.

Release preparation notes verified during the initial source build:

- `ansible.posix`, `community.docker`, `community.general`,
  `community.library_inventory_filtering_v1`, `community.postgresql`,
  `community.proxmox`, `containers.podman` and `netbox.netbox` release commits
  carry matching `galaxy.yml` versions and build directly with
  `ansible-galaxy collection build`.
- `infisical.vault` tag `1.2.3` still has `version: 1.0.0` in its checked-in
  `galaxy.yml`; its official tag workflow injects `github.ref_name` before
  building. The builder reproduces only that documented version injection,
  records `preparation: galaxy-yml-version-from-tag`, and does not alter other
  source metadata.
- `containers.podman`'s current upstream `build_ignore` excludes
  `galaxy.yml.in`; the source build honours it, so it is not claimed to be
  byte-identical to the older Galaxy-published artifact.

## Explicit dependency refresh (including Renovate updates)

Renovate updates only the direct version pins in `ansible/requirements.yml`.
Routine CI then fails closed because the requirements hash no longer matches
`ansible/requirements.lock.yml`; it never contacts Galaxy.

To obtain the corresponding locked bundle:

1. Review the version update in the Renovate or maintenance branch and open a
   pull request for that branch.
2. Run the trusted GitHub Actions workflow **Refresh Ansible collection bundle**
   (`.github/workflows/ansible-collections-refresh.yml`) using
   `workflow_dispatch` from `main`, with `dependency_ref` set to the open PR
   branch containing the approved `ansible/requirements.yml` pins.
3. The workflow executes only trusted scripts/source mappings from `main`, reads
   only the candidate's requirements data, resolves official upstream tags and
   transitive dependencies, builds and verifies the bundle, and publishes the
   content-addressed release asset. It reuses an existing published asset only
   when its SHA-256 matches, publishes a matching draft only after verifying
   its asset, and fails closed without committing the lock if a matching draft
   cannot be safely published. GitHub Release immutability is not assumed or
   claimed; integrity comes from content-addressed naming and strict checksum
   verification against the lock.
4. The workflow refuses `dependency_ref: main` and commits the updated
   `ansible/requirements.lock.yml` only to the reviewed non-main branch.
   Because the push uses `GITHUB_TOKEN`, GitHub suppresses automatic workflow
   events from that push. Before reviewing and merging, verify the PR head is
   the new lock commit, use **Approve and run workflows** / approve any workflow
   run waiting for maintainer approval in Actions, and ensure checks run on that
   exact head commit (for example with `gh workflow run lint.yml --ref <branch>`
   after opening a PR); wait for `quality`, `tests` and the required `lint` gate
   to pass on the updated head. Do not merge using checks from the pre-push
   commit or bypass the required gate through a bot push.
5. Review and merge the branch. The updated lock and release asset are then the
   repository-tracked integrity reference and artifact used by every consumer.

Equivalent local explicit refresh (requires network access to official upstream
Git repositories, never Galaxy):

```bash
python -m pip install --constraint ansible/requirements.txt ansible-core
python scripts/ansible_collections.py refresh \
  --requirements ansible/requirements.yml \
  --sources ansible/collection-sources.yml \
  --lock ansible/requirements.lock.yml \
  --output-dir /tmp/homelab-collection-bundles
```

The refresh operation is the only path that resolves upstream source versions;
routine lint, pytest, Molecule, Forgejo and workstation installation never run
it. Do not hand-edit the lock or substitute older extracted trees.

## GitHub Actions CI

`.github/actions/install-ansible-collections/action.yml` is shared by `quality`
and `tests` in `.github/workflows/lint.yml` and by the controlled `vm-tests`
workflow:

- restores the verified collection **bundle** cache (`.ansible/collection-bundles`,
  about 13.82 MB) keyed by `runner.os`, the lock SHA-256 and bundle SHA-256;
- on a cache miss, downloads the exact release asset from the lock's release
  tag into that cache directory;
- always verifies the bundle's lock SHA-256/size, manifest, artifact and licence
  integrity before installing with `ansible-galaxy --offline`; installed
  metadata and contents are checked against trusted file metadata from the
  verified artifacts, not against untrusted files in the installed tree;
- saves cache entries only from trusted `main` push runs; PR and manual runs
  restore but never write the cache;
- fails closed with the expected asset, tag and digest when the bundle is
  missing, corrupt or only present as an unpublished draft.

`ansible-lint` runs with `--offline`. The Renovate container-image tag-only fast
path keeps its existing skips and the required `lint` check names remain
unchanged. PR workflows have read-only `contents` permission and cannot publish
release assets.

## Forgejo controller

`scripts/testing/forgejo.py` installs the lock/bundle through the same
`scripts/ansible_collections.py install` command before running the live
harness. Its profile may set `collection_bundles`; otherwise the bundle
directory defaults to the sibling `collection-bundles` directory beside the
configured `collections` path. Retain the verified asset there:

```text
<bundle-dir>/<bundle.asset from ansible/requirements.lock.yml>
```

Missing or corrupted local bundles stop before provisioning credentials are
used. The controller does not fetch collections from Galaxy.

## Blacktop workstation

Workstation provisioning installs the same verified bundle into its managed
collection path. Defaults are:

- bundle copies: `workstation_ansible_collection_bundles_path` =
  `~/.local/share/homelab/collection-bundles`
- installed collections: `workstation_ansible_collections_path` =
  `~/.local/share/homelab/collections`

Before running `workstation_collections`, retain the locked release asset in the
bundle directory (an independent local copy is sufficient):

```bash
mkdir -p "$HOME/.local/share/homelab/collection-bundles"
cp /path/to/homelab-ansible-collections-<digest16>.tar.gz \
  "$HOME/.local/share/homelab/collection-bundles/"
python scripts/ansible_collections.py install \
  --requirements ansible/requirements.yml \
  --lock ansible/requirements.lock.yml \
  --bundle-dir "$HOME/.local/share/homelab/collection-bundles" \
  --destination "$HOME/.local/share/homelab/collections" \
  --ansible-galaxy "$HOME/.local/share/homelab/ansible-venv/bin/ansible-galaxy"
```

The role invokes the same command with its venv Python and reports the expected
asset path and refresh/recovery guidance if the local bundle is absent or
fails verification. It never falls back to Galaxy. Installation stages and
verifies a complete replacement tree before swapping it in; recoverable swap
failures restore the previous tree automatically, and an interrupted swap keeps
the previous tree at
`<destination-parent>/.<destination-name>.ansible-collections-rollback` for
manual restoration before retrying. Do not deploy newly built dependencies to
production without separate approval.

## Offline recovery versus dependency refresh

**Exact locked-bundle recovery** restores the original asset named by
`ansible/requirements.lock.yml` without changing the lock or resolving new
versions:

1. Reuse any independently retained copy of the exact asset from
   `ansible/requirements.lock.yml`; verify it directly:
   ```bash
   python scripts/ansible_collections.py verify-bundle \
     --requirements ansible/requirements.yml \
     --lock ansible/requirements.lock.yml \
     --bundle /path/to/homelab-ansible-collections-<digest16>.tar.gz
   ```
2. If the asset is missing but GitHub Releases is available and the release is
   published (not a draft), download that exact release asset (CI does this
   automatically on a cache miss).
3. If the asset is neither retained nor available from GitHub, restore a trusted
   copy from an independent backup, or reproduce it with the **original build
   inputs** (same source commits, source preparation, the lock's recorded
   `build_tool` version, and deterministic normalization) so the recorded
   artifact and bundle SHA-256 match (the current lock uses `ansible-core
   2.22.1`). Do not invent a bundle from locally extracted
   collections, do not change the lock digest manually, and do not substitute
   older or newer versions.
4. A missing or invalid bundle must fail closed with the expected asset name,
   release tag and SHA-256; fix the retained copy before retrying.

A **new dependency refresh** is a separate, explicitly approved operation. The
refresh workflow reads current build tooling, the trusted source mapping, and
resolved upstream release tags, then creates a replacement lock and bundle
digest (which may differ from the old one even with unchanged pins if build
inputs changed). It is not guaranteed exact recovery of a previously published
asset and must not be used as a silent substitute during routine CI or offline
recovery.
