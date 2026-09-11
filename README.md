# Ångström Atelier

A local molecular-dynamics workspace: one moving protein, measured cavity observations, and exact-conformation handoffs for downstream design.

## Prototype

- Three vetted targets: human ubiquitin (1UBQ), T4 lysozyme L99A (3DMV), and human IL-2 (1M47).
- React/TypeScript/Three.js interface, local FastAPI + SQLite, private OpenMM and fpocket workers on Modal.
- A $50 pilot cap, including at most $40 in compute reservations.
- Recorded MD is explicitly labeled. Interpolation is presentation only. Geometric cavities are not validated binding sites.
- This phase exports a design brief and target conformation; it does not generate binders or dock compounds.

Implementation, setup, and measured validation are documented in `docs/`. The existing 20 ps ubiquitin recording is an implicit-solvent development fixture using a heuristic void detector, not fpocket evidence.

Cloud execution requires a connected Modal account, a verified workspace spending cap, and a validated target preparation. Secrets and bulk trajectories must remain outside this repository.

Original project source is private. Third-party components retain their own licenses.
