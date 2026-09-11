# Ångström Atelier

A local molecular-dynamics workspace: one moving protein, measured cavity observations, and exact-conformation handoffs for downstream design.

Choose **human interleukin-2**, **ubiquitin**, or **T4 lysozyme L99A**. Explore the deposited structure, replay recorded OpenMM coordinates, inspect a cavity on its exact analyzed frame, and export a design package. Private cloud workers provide the fresh explicit-solvent simulation and fpocket analysis path.

## Start locally

Requirements: macOS or Linux, Node.js 22.13+ and Python 3.13. From the repository:

```sh
npm run atelier
```

The launcher creates `.venv`, installs the pinned Python dependencies and missing Node dependencies, and starts both processes. Open **http://127.0.0.1:5173**. The API listens only on **127.0.0.1:8765**. The first start needs internet access for dependencies; recorded playback then works locally without Modal.

Click **Load recorded MD** to explore the included 20 ps ubiquitin fixture. **Pause playback** freezes the display; **Stop simulation** stops a cloud job. Selecting a cavity freezes its measured frame. **Export design package** downloads a ZIP with a PDB, exact Float32 coordinates, pocket geometry, residue mapping, provenance, and a design brief.

The fixture uses implicit solvent and a heuristic cavity detector. It is labeled throughout the interface and excluded from feasibility measurements. A static deposited structure is never animated as invented MD. Binder generation and docking are outside this version.

## Run fresh MD

Authenticate the local Modal SDK, configure a workspace usage limit **no greater than $50** (this pilot uses **$40**), and follow [the cloud setup guide](docs/setup.md). The CLI reserves budget before dispatch and requires a completed preparation that passes the recorded protocol checks. It never automatically replaces a run whose launch outcome is uncertain.

```sh
.venv/bin/python -m backend.cli setup
.venv/bin/python -m backend.cli --help
```

The default campaign starts three seeded 5 ns replicas per target, then extends them in 5 ns rounds to at most 50 ns each while the ledger permits. Every invocation is limited to 30 minutes. The local ledger allows at most $40 compute, including $5 preparation/calibration, with $5 reserved for other services and $5 margin. See [budget and recovery behavior](docs/setup.md#budget-and-recovery).

## Scientific scope

| Target | Starting chain | Experiment |
| --- | --- | --- |
| Human ubiquitin | 1UBQ A, 76 residues | Streaming and structural-stability control |
| T4 lysozyme C54T/C97A/L99A | 3DMV A, 164 residues | Existing buried-cavity control; compare benzene-bound 3DMX |
| Human IL-2 | 1M47 A, repaired to 133 residues | Immunology challenge; compare small-molecule-bound 1PY2 |

Fresh runs use ff14SB/TIP3P explicit solvent, PME, 1 nm padding, 150 mM NaCl, assumed pH 7.4, 300 K, hydrogen-bond constraints, and a 2 fs LangevinMiddle timestep. Preparation includes minimization and 1.6 ns staged equilibration. IL-2's repaired residues are flagged; its Cys58–Cys105 disulfide is preserved. See [the scientific protocol and worker contract](docs/scientific-engine.md) and [versioned source references](references/README.md).

The renderer interpolates for presentation only. Pocket measurements and exports use stored simulation coordinates in angstroms. fpocket runs on 10 ps samples independently of the GPU. Pocket persistence describes observations in analyzed samples, not binding probability. Neither a detected cavity nor a reference comparison establishes affinity. Short unbiased MD may expose no convincing IL-2 opening.

## Verification and results

```sh
npm run typecheck
npm run test:frontend
npm run build
.venv/bin/python -m pytest tests -q
```

Optional CPU scientific runtime: `.venv/bin/python -m pip install '.[science]'`. CI runs builds, local contracts, and a CPU checkpoint smoke; it has no Modal credentials or paid GPU benchmarks.

Measured calibration results are recorded in [the feasibility report](docs/feasibility-report.md), with a downloadable [fresh-MD design package](docs/validation/ubiquitin-500ps-design-package.zip). [The campaign report](docs/validation/campaign-report.md) records completed and incomplete production work. The long-running `scripts/run-pilot.py --publish-report` command saves local progress and publishes its measured final or partial report when the bounded campaign stops; see [the setup guide](docs/setup.md#full-bounded-campaign-and-final-report). The [approved implementation plan](docs/implementation-plan.md) distinguishes engineering success from pocket-discovery success.

## Repository map

- `app/`, `components/`, `lib/`: preserved React/TypeScript/Vinext foundation and Three.js workspace.
- `backend/api.py`, `store.py`, `bridge.py`: loopback API, durable SQLite ledger/artifacts, private SDK transport.
- `backend/simulation.py`, `pockets.py`, `modal_app.py`: explicit MD, measured cavity tracking, pinned cloud images.
- `backend/cli.py`: account status, budget, preparation review, calibration, bounded campaign and reporting.
- `references/`, `docs/validation/`, `tests/`: source provenance and compact reproducibility evidence.

Credentials, databases, checkpoints, environments and bulk trajectories are ignored. Keep `.atelier/` durable to preserve the cumulative pilot ledger. This is a private research application; no open-source license is granted for original code. [Third-party notices](third_party/README.md) remain applicable.
