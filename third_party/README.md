# Third-party materials

Original application code is private and is not released under an open-source license. Dependency notices continue to apply independently.

- The React/Vinext/Sites starter and its package notices are preserved. JavaScript dependencies and exact resolved versions are in `package-lock.json`; Python dependencies are in `requirements-local.lock.txt` and `pyproject.toml`. Installed distributions carry their respective licenses.
- Gemmi (MPL-2.0), OpenMM, PDBFixer, NumPy, SciPy, FastAPI, Modal's SDK and their dependencies retain their upstream licenses. The cloud images install pinned upstream releases. Source-image identities and checked archive hashes are in `backend/modal_app.py`.
- fpocket 4.2.3 and its bundled Qhull/VMD-related notices are preserved in `third_party/fpocket/`. The full source is downloaded, checksum verified, and retained in the CPU image. The source archive itself is not committed.
- Deposited structures are from the RCSB Protein Data Bank. `references/sources.json` records URLs and SHA256 hashes; `references/README.md` explains the selected constructs and reference ligands. Please cite the original structure publications when presenting scientific results.
- `public/data/1UBQ.json` and other preserved early recordings are development artifacts from the original scaffold. The legacy recording remains available separately in workspace settings. The three starter trajectories in `references/library/` are measured explicit-solvent MD with fpocket analyses; source citations and checksums are in the library manifest.
