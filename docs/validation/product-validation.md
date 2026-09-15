# Imported-protein product validation — 15 September 2026

The new import workflow was exercised against **crambin, PDB 1CRN chain A**, outside the built-in pilot panel. The input was fetched as mmCIF, selected and saved through the application, prepared through the application's compute action, and passed the automated engineering review. Production was started from the interface and deliberately stopped after a short validation sample.

| Observation | Measured result |
| --- | --- |
| Imported protein | 46 residues, 327 heavy atoms |
| Custom target | `custom-1d9e70c3616947fe` |
| Preparation run | `678640f4-8e42-4949-9f05-cbf51ca0f659` |
| Preparation worker time | 225.03 s |
| Preparation protocol | Minimization + 1.6 ns explicit-v1 equilibration |
| Final 500 ps mean temperature | 300.061 K |
| Unrestrained mean-volume drift | 0.1775% |
| Preparation review | Approved; no failed engineering gates |
| Production run | `b8b78af0-2f1e-4724-9328-78da5f237def` |
| Production status | Cancelled deliberately through **Stop simulation** |
| Production duration retained | 799 ps; 1,599 exact frames |
| Request to first locally cached frame | 28.59 s |
| Production throughput | 656.39 ns/day, including reporting; one short run |
| Pocket analysis | 80 completed samples; zero detector failures |
| Persistent pocket observations | 33 across successful analyzed samples; not 33 unique sites |
| Inspected/exported site | P24, frame 1580, 790 ps, 261.26 Å³ |
| Export verification | `coordinates.f32` byte-for-byte equal to stored frame; pocket JSON equal to the selected stored observation |
| Viewer | 60 fps observed on the development Mac with the paused molecular-surface cutaway |

The fresh run exposed an existing UI ordering bug: an empty queued-run topology could prevent the later real topology from being installed. The viewer now installs the incoming atom layout and retains only compatible coordinate frames. A regression test covers the empty placeholder, changed run/topology, and incompatible frame shape. Saved playback, measured cavity selection, molecular-surface cutaway, and exact-frame download were then verified in the browser.

The preparation hash was `03336f1fa34a46c7dd58658b7bcd73073d51585698348336743f08c52b0e89ca`. The experiment retained its source hashes, author identities, disulfide annotations, and cloud/software provenance. Its full trajectory remains in the private local/cloud artifact store and is not added to the shared starter collection.

## Shared starter verification

All three bundled proteins have 400 consecutive measured frames and 20 completed fpocket analyses. T4 lysozyme and IL-2 were generated from their previously approved preparations as 200 ps runs; ubiquitin is a contiguous sample of its existing 5 ns production run. All 1,200 coordinate arrays and 60 analyses matched their stored sources. Fresh-store imports and exact-frame exports were verified without cloud computation. See [the starter manifest](../../references/library/manifest.json).

The two new starter runs each reserved $0.104167. The crambin preparation and production each reserved $0.625. Total additional commitment for this release was $1.458334; cumulative local commitment reached **$4.520837 of the $40 compute allowance**. These are conservative ledger commitments, not authoritative Modal invoices; no refund was inferred from early cancellation.

## Interpretation

This validates an imported protein traversing the application's preparation, simulation, cavity, replay, and export paths. It does not establish that all proteins fit this solvent/force-field protocol, that any observed cavity binds a molecule, or that a short run reliably reveals rare cryptic openings. The crambin sample does not count as a completed planned 5 ns scientific replica.

The deployment remains a local application. The built-in samples are distributed to every installation; imported structures are private to its workspace. Hosted multi-user access and account isolation remain unimplemented.
