# Shared measured starter library

The built-in panel remains human ubiquitin (1UBQ), T4 lysozyme L99A (3DMV), and human interleukin-2 (1M47). Their deposited structures are available on every installation. Packaged measured replays live in `references/library`; replay availability is listed by its manifest, independently of whether cloud credentials are configured.

Each replay is a contiguous window of up to 400 exact, measured heavy-atom coordinate frames from one trajectory segment. At the pilot's 0.5 ps recording cadence, 400 frames span 199.5 ps. fpocket observations remain attached to their original analyzed frames. They are not recalculated from interpolated display coordinates. Pocket tracking/persistence is inherited from the original analysis history, which can include earlier frames outside the excerpt.

The first curated ubiquitin replay is frames 9600–9999 (4800–4999.5 ps) from completed 5 ns run `9910647f-9f6c-400b-9f66-e95da4a34499`, segment `d8b86d7f-2a82-497c-b0a2-31f3e33a30c1`. It contains 20 successful fpocket analyses. It is recorded explicit-solvent MD, separate from the older implicit-solvent development fixture with heuristic overlays. An excerpt is not evidence of convergence, binding, or affinity.

## Included measured replays

| Protein | Source production run | Replay window | Analyzed frames | Compressed package |
| --- | --- | --- | --- | --- |
| Ubiquitin, 1UBQ | `9910647f-9f6c-400b-9f66-e95da4a34499` | 4800–4999.5 ps of 5 ns | 20 | 2.37 MB |
| T4 lysozyme L99A, 3DMV | `db44c4c1-22c1-4c1a-b8c5-905953fc0dad` | 0–199.5 ps of 0.2 ns | 20 | 5.04 MB |
| Interleukin-2, 1M47 | `9918825c-b711-4022-b91c-490f73faf5f3` | 0–199.5 ps of 0.2 ns | 20 | 4.17 MB |

Each window begins on a successfully analyzed frame, so measured cavities can appear immediately. These short T4 and IL-2 recordings provide shared exploration examples; they do not complete the original multi-replica feasibility campaign or establish cryptic-site discovery. Prepared residues and detector limitations remain visible in each observation.

All three packages were imported into a new empty local store without cloud credentials or compute spend. Every coordinate array and measured analysis matched the original stored frame, and exact-frame ZIP exports verified the original segment provenance. The combined compressed fixture size is about 11.6 MB.

## Reproduce a package

After a production run completes and analysis has been reconciled locally:

```sh
.venv/bin/python scripts/build-starter-library.py \
  --store .atelier \
  --run 9910647f-9f6c-400b-9f66-e95da4a34499 \
  --target 1UBQ \
  --frames 400 \
  --end-seq 9999 \
  --output references/library
```

The command only reads existing measured results and writes curated files. It never launches compute. `--end-seq` selects an earlier contiguous window. Only the three public pilot IDs are accepted; uploaded private targets are excluded from library curation.

The gzip JSON stores exact Float32 little-endian coordinate bits using a reversible temporal XOR and byte-plane encoding, then Base64. This reduces repository size without rounding coordinates. SHA-256 covers the compressed package, the complete decoded coordinate block, every decoded frame, and original segment provenance. The remaining metadata includes atom ordering, full fpocket geometry/analysis, source configuration, and immutable segment provenance. No trajectories are spliced, renumbered, or silently reinterpreted.

## Application integration

- `list_library()` returns available manifest entries.
- `library_trajectory(store, target_id)` verifies and caches the selected package, then returns exactly its replay window with `metadata.starterLibrary=true`, `recorded=true`, and `live=false`.
- `import_library(store, target_id)` returns the source run ID after the same verification.

Use `library_trajectory` for the library endpoint. Calling ordinary `Store.trajectory` on an existing source run can return a different window, since that installation may have the entire trajectory.

A fresh installation receives a zero-cost `fixture` catalog entry. On the original workstation, a matching production run is reused without changing its status, topology, or metadata. Run, segment, and frame identifiers retain their original values, allowing exact-frame design exports to verify the original segment-provenance checksums. The normal export path supplies original coordinates and cavity measurements; it does not export interpolated animation or surface meshes.


## Structure sources and notices

Original public coordinate files and source checksums are retained in `references/sources.json` and in each replay topology. The primary structure records are [ubiquitin 1UBQ](https://www.rcsb.org/structure/1UBQ), [T4 lysozyme 3DMV](https://www.rcsb.org/structure/3DMV), and [interleukin-2 1M47](https://www.rcsb.org/structure/1M47). T4 carries the deposited C54T/C97A/L99A construct. IL-2 preparation/modeling sensitivity remains recorded per residue and per cavity.

Simulation and detector versions, force field/protocol, random seeds, exact preparation hashes, source-code hashes, original hardware, and detector calibration review travel with the replay. Existing dependency and fpocket/Qhull notices remain in the repository; these replay additions do not add an open-source license to the application.
