# Ångström Atelier — interim feasibility measurements

Measured September 11, 2026. **The local application, fresh GPU streaming, measured pockets and exact-frame export work. All three preparations passed engineering checks. The nine-replica scientific campaign is not yet complete.** Results below separate engineering calibration from pocket discovery. The 20 ps historical implicit-solvent fixture is excluded from cloud measurements.

## Working path

The private Modal deployment runs OpenMM 8.6.0 on an observed NVIDIA L4 with driver 580.95.05, mixed precision and deterministic force evaluation. The CPU image runs checksum-pinned fpocket 4.2.3. GPU simulation, durable chunk commits, local SDK download, binary browser delivery, measured pocket analysis and exact-frame export are implemented. No hosted public application or binder-design service has been deployed.

All three targets completed minimization and the full 1.6 ns explicit-solvent equilibration schedule. Recorded checks passed; this is not evidence of ensemble convergence.

| Target | Worker duration | Final 500 ps mean temperature | Unrestrained mean-volume drift |
| --- | ---: | ---: | ---: |
| Ubiquitin | 314.3 s | 299.88 K | 0.0105% |
| T4 lysozyme | 577.3 s | 300.48 K | 0.0531% |
| IL-2 | 742.3 s | 300.30 K | 0.00886% |

T4 lysozyme retains C54T/C97A/L99A; preparation added terminal OXT at A164. IL-2 was reconstructed to 133 residues with Cys58–Cys105 preserved. Its 13 flagged residues include missing backbone regions and repaired side-chain/terminal atoms. Pockets touching these residues remain preparation-sensitive. See [ubiquitin diagnostics](validation/ubiquitin-preparation.json), [T4 audit](validation/t4-lysozyme-preparation-audit.json), and [IL-2 diagnostics](validation/il2-preparation.json).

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

The initial synchronous implementation had **68.5% production-wall overhead**, exceeding the provisional 15% goal. Background artifact commits and vectorized periodic-boundary reconstruction reduced that overhead in the matched 500 ps comparison below.

| Optimized 500 ps measurement | MD-only baseline | Streaming |
| --- | ---: | ---: |
| Production wall interval | 92.188 s | 99.748 s |
| Effective throughput | 468.6 ns/day | 433.1 ns/day |
| Stored frames | 1 | 1,001 |

The optimized paired overhead was **8.20%**, within the provisional 15% goal for this single sequential pair. Both runs used the same preparation, seed, observed GPU, software and precision settings. This does not establish a performance distribution across targets. Reported final checkpoint and portable-state hashes match; only initial coordinate bytes were independently compared locally.

The first streaming frame reached the local cache in **15.57 s**. This calibration did not record worker reuse, so it cannot establish the warm-start acceptance result. The initial 100 ps launch took 27.89 s. The nine-start median/range and observed worker-reuse classification remain to be assessed.

All **51 expected fpocket samples** from 0–500 ps completed successfully. The audit verified 92 cached artifacts and reproduced all 51 detector input hashes from exact frames. Pocket counts ranged from zero to seven per sample, with median four. Tracking assigned 57 site IDs; this turnover warrants inspecting detector/tracker stability before interpreting individual sites biologically. A candidate-opening label describes a geometric observation relative to the first frame, not a functional or druggable site.

Median fpocket subprocess time was **0.234 s**. Local receipt timestamps from this calibration include a coordinator restart and timestamp-schema migration, so they are not a clean end-to-end lag measurement. Future runs record coordinate and analysis arrival separately. Cloud analysis-start timestamps also precede detection completion.

Aligned Cα RMSD ended at **1.359 Å**, with maximum **1.852 Å**; mean values in successive 125 ps windows were 0.963, 1.419, 1.165 and 1.082 Å. Measured protein heavy-atom bonds remained between 1.131 and 1.938 Å. These short-run checks do not establish convergence. Full measurements and limitations: [500 ps benchmark evidence](validation/ubiquitin-500ps-benchmark.json).

## Browser and contract validation

Recorded playback reached **120 rendering and molecular updates per second** in a sampled one-second interval on an Apple M3 Pro MacBook Pro, 18 GiB RAM, macOS 14.4, using the Codex in-app browser at 1281 × 823 CSS pixels. Molecular updates include display interpolation. Desktop and 390 × 844 mobile layouts had no horizontal overflow. A subsequent sample during replay of the fresh explicit-solvent trajectory also reached 120 molecular updates/s. Graphics allocations remained at four geometries and two textures after reaching its final frame. These are sampled engineering checks, not continuous frame-time traces or live network-stall measurements. See [browser observations](validation/browser-smoke.json).

Automated checks cover little-endian coordinate units and ordering, periodic reconstruction/alignment, pocket persistence/split/merge tracking, delayed and duplicate events, reconnect recovery, cancellation, budget exhaustion, same-run continuation, historical segment provenance, tampering detection and byte-exact exports. CI runs these checks and builds without cloud credentials. Long-duration memory, network stalls, verified all-resource cost/ns, clean end-to-end analysis lag and the complete launch distribution remain unmeasured. CLI reports distinguish scheduled-commit-to-analysis-start from local coordinate-to-analysis availability. Missing historical arrival times remain null.

A separate seeded fresh-MD cancellation test acknowledged the API request in **0.126 s**. The cloud worker stopped gracefully and saved binary and portable checkpoints; no force stop was needed. Completion was verified locally within **11.55 s**, including polling and retrieval of the cloud result. Its first cached frame took **33.04 s**; worker entry took **6.34 s**, classified as the first invocation in that worker process. This is one test, not a latency distribution. See [cancellation evidence](validation/cancellation-smoke.json).

The fresh design-package path was exercised in the browser on frame 1000 at 500 ps, selecting pocket 47. Its 7,224 coordinate bytes match the stored frame exactly; pocket geometry and segment-provenance checksums also verify. Download the [example design package](validation/ubiquitin-500ps-design-package.zip) and [verification record](validation/fresh-export-check.json).

## Campaign and budget status

The account has a verified **$40 total-usage cap** and **$20 cash-spend guard**, with $30 included credits. These external controls are stricter than the approved $50 total pilot maximum. The local ledger retains its $40 compute ceiling, $5 calibration sublimit, $5 services reserve and $5 margin. It conservatively keeps reservations when authoritative all-resource billing is unavailable.

The three seeded 5 ns starts per target and subsequent 5 ns extensions are implemented as a durable, budgeted schedule. **No completed nine-replica result or IL-2 pocket-discovery conclusion is claimed in this interim report.** The [campaign snapshot](validation/campaign-report.md) records production execution separately. Current raw calibration observations are in [pilot observations](validation/pilot-observations.json); local CPU preparation smoke for all three targets is in [scientific smoke](validation/scientific-smoke.json). Re-run the CLI report against the preserved `.atelier` ledger to inspect the latest completed and incomplete work.
