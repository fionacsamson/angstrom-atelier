# Ångström Atelier — interim feasibility measurements

Measured September 11, 2026. **The local application and first fresh GPU stream work. The nine-replica scientific campaign is not yet complete.** Results below separate engineering calibration from pocket discovery. The 20 ps historical implicit-solvent fixture is excluded from cloud measurements.

## Working path

The private Modal deployment runs OpenMM 8.6.0 on an observed NVIDIA L4 with driver 580.95.05, mixed precision and deterministic force evaluation. The CPU image runs checksum-pinned fpocket 4.2.3. GPU simulation, durable chunk commits, local SDK download, binary browser delivery, measured pocket analysis and exact-frame export are implemented. No hosted public application or binder-design service has been deployed.

Ubiquitin completed the full explicit-solvent preparation in **314.3 worker seconds**, including minimization and the 1.6 ns equilibration schedule. Its final 500 ps mean temperature was **299.88 K**; mean volume drift across the unrestrained stage was **0.0105%**. The recorded engineering review passed. This is not evidence of ensemble convergence. See [preparation diagnostics](validation/ubiquitin-preparation.json) and [review](validation/ubiquitin-preparation-review.json).

## Reference detector measurements

The known ligand was removed before pocket detection. Coverage is the fraction of deposited ligand heavy atoms contained in measured alpha spheres; residue recall uses protein residues within 5 Å of the deposited ligand.

| Holo reference | Best pocket volume | Ligand heavy-atom coverage | Reference residue recall | Detector time |
| --- | ---: | ---: | ---: | ---: |
| 3DMX, benzene A900 | 217.212 Å³ | 100% | 12/12 | 0.624 s |
| 1PY2, FRH A201 | 389.354 Å³ | 51.1% | 8/15 | 0.302 s |

The detector recovers the benzene reference location and part of IL-2's bound groove under these settings. This tests geometric detection on static references. It does not establish that unbiased IL-2 dynamics will open the groove or that a candidate will bind. Full measured geometry and provenance: [3DMX](validation/fpocket-3DMX.json), [1PY2](validation/fpocket-1PY2.json).

## Initial reporting benchmark

Both runs used the same prepared ubiquitin system and seed 42 for 100 ps of fresh MD. Streaming captured 201 heavy-atom frames at 0.5 ps intervals. The runs are engineering calibration, not two independent scientific replicas.

| Measurement | MD-only baseline | Initial synchronous streaming |
| --- | ---: | ---: |
| Production wall interval | 18.921 s | 31.887 s |
| Integrator time | 16.216 s | 15.635 s |
| Effective throughput | 456.6 ns/day | 271.0 ns/day |
| Full worker invocation | 28.923 s | 44.997 s |

The initial implementation has **68.5% production-wall overhead** relative to this short baseline, exceeding the provisional 15% goal. This measurement includes reporting and final checkpoint costs; it is not inferred from instrumentation alone. Background artifact commits and coordinate-processing optimizations are being evaluated before the main campaign. A longer matched benchmark is needed to reduce fixed-cost sensitivity.

The first streaming frame reached the local cache **27.9 s after the request**. Worker warmth was not independently classified, so this is not a warm-start acceptance result. The provisional warm/cold goals and nine-launch median/range remain to be assessed.

## Browser and contract validation

Recorded playback reached **120 rendering and molecular updates per second** in a sampled one-second interval on an Apple M3 Pro MacBook Pro, 18 GiB RAM, macOS 14.4, using the Codex in-app browser at 1281 × 823 CSS pixels. Molecular updates include display interpolation. Desktop and 390 × 844 mobile layouts had no horizontal overflow. This is a short engineering smoke, not a sustained fresh-stream performance claim. See [browser observations](validation/browser-smoke.json).

Automated checks cover little-endian coordinate units and ordering, periodic reconstruction/alignment, pocket persistence/split/merge tracking, delayed and duplicate events, reconnect recovery, cancellation, budget exhaustion, same-run continuation, historical segment provenance, tampering detection and byte-exact exports. CI runs these checks and builds without cloud credentials. Actual cancellation timing, long-duration memory, network stalls and the complete launch distribution remain unmeasured.

## Campaign and budget status

The account has a verified **$40 total-usage cap** and **$20 cash-spend guard**, with $30 included credits. These external controls are stricter than the approved $50 total pilot maximum. The local ledger retains its $40 compute ceiling, $5 calibration sublimit, $5 services reserve and $5 margin. It conservatively keeps reservations when authoritative all-resource billing is unavailable.

The three seeded 5 ns starts per target and subsequent 5 ns extensions are implemented as a durable, budgeted schedule. **No completed nine-replica result or IL-2 pocket-discovery conclusion is claimed in this interim report.** Current raw observations are in [pilot observations](validation/pilot-observations.json); local CPU preparation smoke for all three targets is in [scientific smoke](validation/scientific-smoke.json). Re-run the CLI report against the preserved `.atelier` ledger to inspect the latest completed and incomplete work.
