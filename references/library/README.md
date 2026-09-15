# Measured starter replays

This directory contains a compact, verified replay for each public pilot target: ubiquitin, T4 lysozyme L99A, and interleukin-2. These are recorded explicit-solvent OpenMM trajectories with measured fpocket observations. Playback needs no cloud credentials or paid computation.

`manifest.json` records each package checksum, exact replay window, source trajectory, preparation and topology hashes, and original RCSB structure source. Coordinate compression is lossless; original run, segment, frame, atom, and residue identities are retained.

See [the starter-library protocol](../../docs/starter-library.md) for provenance, curation commands, compression details, and exact-frame export guarantees. Existing third-party notices remain applicable. No application license is added by these fixtures.
