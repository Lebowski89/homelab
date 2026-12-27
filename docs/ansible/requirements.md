## Requirements

- `ansible/requirements.yml` is the source of truth for direct, pinned **Ansible Galaxy collection** versions.
- `ansible/collection-sources.yml` maps those collections to their official upstream source repositories for explicit refreshing.
- `ansible/requirements.lock.yml` records the locked direct/transitive collection set, source commits, artifact and bundle SHA-256 integrity, and build metadata.
- Some modules also need **Python libraries on the Ansible control node** (for example `community.postgresql` needs `psycopg2`).
- Controller-side Python dependencies are listed in `ansible/requirements.txt`.

Install the pinned controller Python dependencies into the same Ansible
environment that runs the installer/playbooks (the installer imports PyYAML):

```bash
python -m pip install -r ansible/requirements.txt
# Optional Molecule controller tooling, which includes the above pins:
# python -m pip install -r molecule/requirements.txt
```

Routine CI, Forgejo, workstation provisioning and day-to-day playbook runs use
the verified offline collection bundle with that environment's Python and
`ansible-galaxy`, and do not contact Galaxy:

```bash
python scripts/ansible_collections.py install \
  --requirements ansible/requirements.yml \
  --lock ansible/requirements.lock.yml \
  --bundle-dir /path/to/retained-collection-bundles \
  --destination ansible/collections \
  --ansible-galaxy "$(command -v ansible-galaxy)"
```

The explicit dependency refresh operation, Renovate collection update
procedure, GitHub Actions caching, Forgejo/Blacktop local bundle retention and
exact-recovery versus refresh guidance are documented in
[offline collection bundles](collection-bundles.md).

The existing workstation role owns workstation dependency installation through
`workstation_ansible` (venv plus pinned Python dependencies) and
`workstation_collections` (verified offline collection bundle installation in
the configured path). See [workstation setup](../cheat_sheets/workstation-setup.md).

Python needed on a delegated managed host remains a separate requirement. In
particular, PostgreSQL reconciliation still executes on mgt and retains its
host-local interpreter and dependencies; workstation installation does not
replace them.
