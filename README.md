# Ångström Atelier

A local molecular workspace for exploring protein motion, measured cavities, and designing predicted binders against exact measured conformations.

**Bring your own protein:** import a PDB accession, a UniProt accession with an available AlphaFold model, or a PDB/mmCIF structure file. Choose a chain, review preparation findings, and add it to your private library. Suitable structures can be prepared and simulated on an on-demand GPU directly from the interface.

**Start exploring immediately:** every installation includes measured, explicit-solvent MD replays for human ubiquitin, T4 lysozyme L99A, and human interleukin-2. Each starter contains 400 consecutive frames and 20 fpocket analyses. These replays require no cloud account or paid computation. [Starter provenance](docs/starter-library.md).

## Start locally

Requirements: macOS or Linux, Node.js 22.13+ and Python 3.13.

```sh
npm run atelier
```

The launcher installs pinned dependencies, updates the Python environment when its lockfile changes, and starts the interface at **http://127.0.0.1:5173** and the loopback API at **127.0.0.1:8765**. First-time dependency installation needs internet; installed starter replays work offline.

1. Select a starter and click **Explore starter**, or click **Add a protein**.
2. For an import, inspect its source, select a chain, and save it to **My proteins**.
3. Click **Prepare for simulation**. The service minimizes and equilibrates the protein, checks its diagnostics, and records an approval tied to its exact preparation. Incomplete preparations can be continued.
4. Click **Start live simulation**. Measured cavities appear as independent analyses finish.
5. Choose ribbon, sticks, surface atoms, or molecular surface. See-through and cutaway modes reveal cavities inside the protein.
6. Select a cavity to pause at its exact analyzed frame. Choose **Small molecule / fragment** or **Protein binder** under **Binder design**, then **Design candidates**. Protein design targets accessible surface residues.
7. Open a candidate on its exact target frame, inspect docking or structural checks, and download its structures, sequence where applicable, and source provenance. Site-only exports remain available.

**Pause playback** affects the display; **Stop simulation** stops compute. Active jobs remain accessible in workspace settings while you explore other proteins. Browser reloads and service restarts retain imports, trajectories, reservations, and preparation results.

## Connect fresh MD

Fresh simulations require an authenticated Modal account, private worker deployment, and a confirmed spending cap. See [setup and budget controls](docs/setup.md).

```sh
.venv/bin/python -m modal setup
.venv/bin/python -m backend.cli setup
```

Enable both private design engines after account/budget setup with `.venv/bin/python -m backend.cli deploy-design`. See [binder design](docs/binder-design.md) for resource limits and exports.

The existing $50 pilot envelope remains in force: at most $40 compute, $5 other services, and $5 margin. This installation currently has a stricter $40 Modal usage cap. Every invocation reserves its full allowance before launch and lasts at most 30 minutes. A failed or uncertain launch is never silently retried or refunded. Opening the app, importing structures, and playing starter recordings launch no compute.

## Supported structures and scientific limits

Viewing supports PDB/mmCIF protein structures up to 4 MB and 50,000 atoms. Automatic MD currently supports a single soluble protein chain of 3–600 residues and at most 10,000 input atoms, with standard amino acids and a complete connected backbone. Missing side-chain atoms may be repaired. Gaps, cofactors/ligands, nonstandard residues, cross-chain covalent links, membrane annotations, and incompatible PDB identities require a specialized preparation and remain viewable. A protein without a known structure needs structure prediction upstream; arbitrary amino-acid sequence prediction is not included.

UniProt import retrieves the available AlphaFold model. It preserves the prediction source and flags low-confidence regions; a predicted model is not experimental evidence of a stable cavity. The soluble-chain protocol is an assumption, and absence of a membrane annotation does not establish suitability for water-only MD. Inspect assembly contacts, protonation, and biological context before interpreting results.

Fresh MD uses ff14SB/TIP3P, PME, 1 nm solvent padding, 150 mM NaCl, assumed pH 7.4, 300 K, hydrogen-bond constraints, and a 2 fs LangevinMiddle timestep. Preparation includes minimization and 1.6 ns staged equilibration. Source hashes, repairs, author chain/residue/insertion identities, disulfides, software, and preparation hashes are retained. [Scientific protocol](docs/scientific-engine.md).

The viewer interpolates only for presentation. fpocket examines exact frames every 10 ps, with explicit site tracking and persistence filters. Measured pocket geometry is held at its labeled analysis time until the next result. Neither cavity geometry nor persistence establishes binding affinity. Short unbiased MD may reveal no cryptic opening. Fragment generation plus Vina docking and BoltzGen protein-binder trials are available as separate, bounded design jobs. Predicted candidates, docking scores and computational filters do not establish experimental binding. [Design methods and limits](docs/binder-design.md).

The original 20 ps implicit-solvent, heuristic-detector recording remains in workspace settings as a labeled development fixture. It is separate from the measured starter library.

## Verification

```sh
npm run typecheck
npm run test:frontend
npm run build
.venv/bin/python -m pytest tests -q
```

Optional scientific runtime: `.venv/bin/python -m pip install '.[science]'`. CI verifies frontend builds, local contracts, import/recovery/export behavior, and CPU scientific smoke checks without paid GPU credentials.

See [the product release notes](docs/product-release.md), [feasibility report](docs/feasibility-report.md), and [pilot campaign record](docs/validation/campaign-report.md). Infrastructure success and pocket-discovery success are reported separately.

## Data and deployment

This release runs locally. It does not introduce public hosting, accounts, or shared private uploads. The built-in library is distributed with the repository; each installation owns its imported structures, private Modal account, and artifacts. Keep `.atelier/` durable: deleting it also deletes the local cumulative spending ledger. Hosted multi-user deployment requires account isolation, per-user authorization and quotas, durable remote storage, and a server-side compute coordinator.

Credentials, databases, checkpoints, imported structures, and bulk trajectories stay out of Git. Compact starter fixtures contain only the public pilot targets. Original application code remains private without an open-source license; [third-party notices](third_party/README.md) apply.
