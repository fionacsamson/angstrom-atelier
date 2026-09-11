# Approved implementation plan

Build a local research interface for selecting a protein, viewing fresh MD, following measured cavities, and exporting an exact target conformation. Deliver a private fionacsamson/angstrom-atelier repository and a reproducible feasibility report; defer hosted deployment, arbitrary uploads, docking, binder generation, and enhanced sampling.

## Scientific panel

Use 1UBQ chain A as the streaming/stability control, 3DMV chain A as a known buried-cavity control (3DMX reference), and human IL-2 1M47 chain A as the immunology challenge (1PY2 reference). Reconstruct IL-2's full mature chain, record modeled atoms/residues and removed sulfate, and retain its disulfide. Retain T4's deposited mutations. Never call an already-existing cavity a new discovery.

Use ff14SB/TIP3P, PME with 1 nm cutoff and solvent padding, 150 mM NaCl, assumed pH 7.4, 300 K, constrained hydrogen bonds, and a 2 fs LangevinMiddle integrator. Minimize, equilibrate through 100 ps restrained NVT, 500 ps tapered NPT, and 1 ns unrestrained NPT. Validate preparations before production. Record source hashes, topology mappings, software versions, random seeds and protocol.

## Architecture and interface

Preserve the Vinext/React/TypeScript foundation and refactor the Three.js viewer. Run FastAPI on loopback, with SQLite jobs and local cached artifacts. Use one private Modal L4 worker and one independent CPU fpocket worker, two private Volumes, and ephemeral Queue notifications. Commit immutable chunks about every five wall seconds, capture heavy-atom positions every 0.5 ps, and analyze every 10 ps. Preserve recovery checkpoints every 60 seconds. Every frame and pocket retains immutable run/segment/frame/topology identity.

The working surface contains target selection, one 3D protein, pocket inspector and timeline. Separate pause playback from stop compute. Use reusable geometry, bounded buffers, and 30–60 FPS presentation. Interpolation never changes measurements. Pocket selection freezes an exact analyzed frame. Export a ZIP containing target coordinates, pocket geometry, residue mapping, provenance and a design brief.

## Experiment and acceptance

Set the Modal workspace usage cap to $50, with a cumulative local ledger allowing $40 compute, $5 other services and $5 margin. Reserve before dispatch and bound each invocation to 30 minutes with a fixed deadline. Calibration receives at most $5 of compute. Target three 5 ns production runs for each protein; extend round-robin in 5 ns increments, up to 50 ns per replica while the budget allows.

Measure startup, ns/day, cost/ns, reporting overhead, analysis lag, rendering performance, structural diagnostics, and pocket observations. Provisional goals: first frame within 15 s warm / 60 s cold for prepared targets, >=30 molecular updates/s, <=15% reporting overhead and <=10 s cancellation acknowledgement. Test coordinate integrity, periodic imaging/alignment, tracking, disconnect recovery, budget exhaustion and exact exports. Report software success separately from scientific pocket discovery; missing results and incomplete repeats remain explicit.
