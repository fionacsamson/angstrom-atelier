# Binder-design integration validation

Validated September 16, 2026 using private Modal workers and the existing cumulative compute ledger. Both workflows generated real outputs from measured starter frames. Computational execution and successful binder discovery are separate outcomes.

| Workflow | Source | Measured execution | Outcome |
|---|---|---|---|
| Fragment generation + Vina | T4 lysozyme L99A, frame 380, P2, 190 ps | 15.193 worker seconds; 12 molecules; 31 retained poses | Six library fragments and six BRICS products; zero preparation/docking failures. Poses passed the documented geometric screens. |
| BoltzGen protein trial | IL-2, frame 380, P42, 190 ps | 260.819 worker seconds; one 60-residue candidate | Pipeline completed, but candidate failed filters, missed the selected site and clashed with the exact source. No successful binder was established. |

The preceding IL-2 integration attempt stopped at its first design step because optional cuEquivariance kernels were incompatible with Torch 2.7.1. It returned no candidates. The completed run uses BoltzGen's supported `--use_kernels false` execution and isolated, seeded pipeline stages. That failed attempt remains in local history and the ledger; it was not silently retried or refunded. The two GPU reservations and one CPU reservation total **$3.145834** conservatively committed for this validation. These are maximum ledger commitments, not Modal invoices. Current cumulative workspace compute commitments after these jobs are $9.541671 of $40.

## Exact-source and chemistry audits

The fragment audit verified all 12 SDF chemical identities, atom ordering, aromatic bond orders, score properties and all 31 pose coordinates. Maximum JSON/SDF coordinate rounding difference was 4.73 × 10⁻⁷ Å. Rankings and geometric screens were independently recomputed. All 1,306 receptor heavy atoms remained within PDB rounding tolerance. Source float32 bytes and hashes matched the original measured frame. The selected toluene download contained the correct SDF and an unchanged original source ZIP. [Audit JSON](fragment-design-audit.json).

The protein audit passed **54 of 54 checks** after correcting an export-path mapping bug. The 1,081 source atoms and source pocket, topology, provenance and float32 bytes matched the stored IL-2 frame. The 60-residue sequence matched JSON, upstream CSV, FASTA and mmCIF. All 491 binder heavy atoms preserved order, and JSON/mmCIF/aligned-complex coordinates agreed; PDB differences were limited to its three-decimal formatting. Every candidate path in the exported JSON resolves inside the ZIP. [Audit JSON](protein-design-audit.json).

Independently recomputed IL-2 checks:

- Target Cα RMSD after alignment: **2.0056 Å** over 133 residues.
- Closest binder heavy atom to a selected lining residue: **16.2764 Å**. The trial missed this site.
- Heavy-atom pairs within 1.8 Å of the exact original receptor: **6**.
- Upstream design-to-target ipTM: **0.09278**; `pass_filters=false`.

The UI exposes the missed site, failed filters, source clashes, target RMSD, sequence and actual candidate position. It does not describe the trial as an accepted binder. Compact positive docking and negative protein examples are stored in [references/designs](../../references/designs/README.md).

## Engineering checks

Final local checks passed: **170 Python tests**, with 11 optional scientific/chemistry tests skipped in the lightweight gateway environment; **13 frontend tests**, TypeScript checking and the production build passed. CI installs the separate chemistry runtime to execute its additional checks.

Local Python tests cover exact snapshots and exports, source/hash/path tampering, finite coordinates and bond indices, budget exhaustion, admission before dispatch, uncertain dispatch without automatic retries, manifest recovery, cancellation, GPU exclusion with MD, and CPU design alongside MD. Receptor tests cover all three actual pilot structures, including IL-2 modeled serines and its disulfide. Protein parser tests cover author numbering/insertion mapping, target alignment, missing results and failed-filter reporting.

Frontend tests reject candidate overlays on another frame, segment, run, topology or an interpolated position. Browser checks opened both real result sets, showed a fragment pose and the off-site protein candidate on their exact frames, and downloaded a candidate ZIP. On narrower screens, selecting a candidate scrolls back to the molecular stage. The Apple-inspired workspace styling and all existing protein representations remain available.

CI includes a Linux Python 3.12 chemistry job with real single-fragment Vina docking, plus structural mapping/export tests; it receives no Modal credentials and launches no paid work. The separate existing MD CPU smoke job remains in place.

## Limits

These trials validate execution, measurement identity and honest presentation. They do not establish molecular affinity, selectivity, synthesis feasibility, pocket accessibility to a ligand, or an experimentally useful protein binder. Seeds and pinned versions preserve settings but do not promise bitwise identical GPU outputs across hardware or library platforms. The fixed 30-minute protein limit can end before large targets complete, and such runs must remain visibly incomplete.
