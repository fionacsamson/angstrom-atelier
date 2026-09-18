# Site-directed candidate design

Select a measured cavity to browse its saved 3D candidates. Clicking a candidate opens its exact source conformation in a focused surface cutaway. For a site without results, choose **Small molecule / fragment** or **Protein binder**, and click **Design candidates**. Starter trajectories and imported-protein MD use the same workflow. A design job takes an immutable snapshot of the selected analyzed frame before dispatch. Changing the viewer or starting another trajectory cannot change that input.

The candidate cards distinguish library fragments from generated fragments, show screening results, and open a pose on its exact source frame. Protein candidates are aligned to the original frame; the predicted target may have moved during refolding. The inspector reports that displacement and warns about clashes. Candidate overlays disappear when the displayed frame, segment, topology or trajectory changes. Predictions never animate as though they were an MD trajectory.

## Enable the private workers

Complete the existing Modal account and budget setup, then run:

```sh
.venv/bin/python -m backend.cli deploy-design
```

This creates the private `angstrom-atelier-design` app with CPU and L40S functions, an `angstrom-designs` result Volume and an `angstrom-design-models` model cache. It records successful deployment locally. No public endpoint or hosted application is created. No design starts on deployment or page load.

Both workflows use the existing cumulative $40 compute ledger. CPU jobs reserve at a conservative $0.25/hour; protein jobs reserve at $3/hour, including 60 seconds of startup allowance. A 10-minute fragment job reserves $0.045834; a 30-minute protein job reserves $1.55. Full reservations remain committed when authoritative all-resource billing is unavailable. These ceilings cover the configured fixed CPU, memory and GPU limits at the [Modal rates checked September 16, 2026](https://modal.com/pricing); review them before changing resources or prices. Model storage uses the separately reserved services allowance. Workers scale to zero; model weights persist privately.

The API serializes GPU admission with MD launch and preparation. Stop or finish the active GPU job before protein design. CPU fragment jobs can run alongside MD. **Stop design** signals the private queue; **Force stop** cancels a known invocation. Both preserve the original reservation and completed committed artifacts. A lost launch response produces a saved `needs_attention` job; it never automatically launches a replacement. Local service restarts recover results from checksummed Volume manifests.

## Small molecules and fragments

The CPU worker uses Python 3.12, RDKit 2026.3.6, Meeko 0.8.0 and AutoDock Vina 1.2.7. `requirements-design.lock.txt` pins the chemistry environment; `backend/design_modal.py` pins the container base and deployment dependencies.

1. A versioned library provides neutral seed fragments. Bounded, deterministic BRICS recombination generates additional candidates. Canonical SMILES deduplicate candidates; limits restrict heavy atoms, molecular weight, charge and rotatable bonds. A 12-candidate run contains both seed fragments and generated combinations. This is a small fragment-design and screening workflow, not unrestricted molecular generation.
2. ETKDGv3 embeds each ligand; MMFF94, or UFF when needed, minimizes the ligand only. Unconverged ligands are recorded as failures.
3. Meeko prepares a **rigid receptor** from the stored MD heavy-atom topology. Name-indexed residue templates must match every heavy atom and intramolecular bond, including disulfides. Every output receptor identity and coordinate is audited against the source, allowing only PDB rounding of 0.000501 Å per coordinate. No receptor minimization or silent residue omission is allowed.
4. The box encloses the measured alpha spheres with 4 Å padding, with dimensions between 12 and 32 Å. Oversized sites are rejected rather than silently clipped. Vina uses two CPUs, a recorded seed, exhaustiveness 8, bounded evaluations, and at most five poses per candidate.
5. A pose must place at least 25% of its heavy-atom centers in measured alpha spheres expanded by 1 Å and keep every ligand heavy atom at least 1.5 Å from the protein. These are permissive geometric screens. Neither establishes affinity, access through a buried-cavity entrance, or solvent displacement.
6. Meeko reconstructs SDF bond orders and atom identities from its SMILES/index metadata. Retained poses are ranked by Vina docking score in kcal/mol. Failed candidates and reasons remain in the result.

Only protein **heavy atoms** are retained from MD. Meeko assigns template hydrogens/protonation; histidine uses HIE. Ligands use explicit neutral library forms without pH-dependent microstate enumeration. These assumptions, residue templates, ligand preparation, source hashes, software versions and receptor PDBQT hash are recorded. Scores are screening metrics, not measured or calibrated binding affinities. Synthesizability, selectivity and biological activity remain untested.

Primary references: [Vina Python API](https://autodock-vina.readthedocs.io/en/stable/docking_python.html), [Meeko preparation/export](https://meeko.readthedocs.io/en/develop/export_usage.html), [RDKit BRICS](https://www.rdkit.org/docs/source/rdkit.Chem.BRICS.html).

## Protein binders

The separate Python 3.12 GPU worker runs **BoltzGen 0.3.2** using its `protein-anything` protocol: structure generation, inverse folding, complex refolding, binder refolding, structural analysis and filtering. The interface requests one to four trial candidates, 40–100 residues long. The source target and binder together must contain at most 700 residues. A small trial is not a statistically reliable binder-discovery campaign.

- The selected pocket's lining residues become binding-site conditioning. A separate canonical PDB maps chain IDs, author residue numbers and insertion codes to explicit positional indices. Its heavy coordinates remain unchanged within PDB rounding. The original float32 conformation is preserved separately.
- The user explicitly selects surface-site intent. A conservative geometric screen checks whether a 2 Å probe has a straight exit from sampled cavity points. A negative result rejects this automated surface workflow. A positive result does **not** establish that a folded binder can reach the site.
- The design checkpoint is `boltzgen1_adherence.ckpt`. Inverse folding uses `boltzgen1_ifold.ckpt`, with `boltz2_conf_final.ckpt` for refolding. Model revision `c1be29e1f82ffcc72264f64b993c43fb4e0d17f0` and molecule-data revision `c3d36fd276e9caf098c75d4113c6d5eb320b1a4c` are immutable, and downloaded files receive SHA256 hashes.
- Full default design/refolding diffusion schedules remain in use, with one refolding sample per trial. Each stage runs in a separate seeded process. `--use_kernels false` selects the supported PyTorch path; the first integration trial identified an incompatibility between optional cuEquivariance kernels and the pinned Torch 2.7.1 environment.
- The model conditions on the measured structure but can move the target in its predicted complex. Output target chains must map unambiguously to the source sequences. A Cα Kabsch alignment maps the predicted complex back to the original coordinate system. Each candidate reports target Cα RMSD, closest distance to the original lining residues, and heavy-atom pairs closer than 1.8 Å to the original receptor.
- A failed computational filter remains visibly failed. A candidate with clashes against the original conformation carries a warning. Complete aligned predicted complexes, binder PDB/mmCIF, sequence FASTA, metrics and alignment provenance are exported. A good confidence or filter score does not establish binding.

The [BoltzGen source](https://github.com/HannesStark/boltzgen/tree/v0.3.2) and [published weights](https://huggingface.co/boltzgen/boltzgen-1) use MIT licenses. This workflow does not require PyRosetta or BindCraft licensing.

## Exact-source exports and API

**Export site and exact conformation** retains the original site-only package. **Download candidate** and **Download all results** add design structures and results. A result ZIP includes the original `source.zip` byte-for-byte, `source.json`, `design-results.json`, `job-provenance.json`, and verified candidate files. The original `coordinates.f32` remains authoritative; PDB uses three decimal places. No export claims affinity.

All routes require the existing local session token:

- `GET /api/designs/health`, `GET /api/designs`
- `POST /api/designs/estimate`, `POST /api/designs`
- `GET /api/designs/{id}`, `GET /api/designs/{id}/source`
- `POST /api/designs/{id}/cancel?force=false`
- `POST /api/designs/{id}/exports` with optional `candidateId`

Creation accepts `sourceRunId`, `frameSeq`, `pocketId`, `workflow`, and bounded `options` (`seed`, `candidateCount`, `wallSeconds`, `binderLength`, `surfaceAcknowledged`). The server retrieves coordinates itself; client-supplied receptor coordinates, paths, commands or arbitrary engine options are not accepted. Source run/segment/frame/topology/coordinate/pocket/provenance identities are immutable. Artifact paths, sizes, hashes, candidate coordinates and bond indices are validated before the UI receives a result.

See [design validation](validation/design-validation.md) for measured integration results and limitations.
