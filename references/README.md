# Ångström Atelier reference assets

The five original PDB files were downloaded from RCSB on 2026-09-11 UTC. `sources.json` pins their exact bytes and source URLs. `build_reference_assets.py` regenerates the metadata, protein-only static calibration inputs, and measured ligand neighborhoods using only Python's standard library; it verifies the raw checksums first.

| Structure | Deposited/observed protein residues | Use and preparation facts |
| --- | --- | --- |
| 1UBQ A | 76/76 | Ubiquitin control; no missing ATOM residues or SSBOND records. |
| 3DMV A | 164/164 | Unoccupied T4 cavity starting reference; construct is **C54T/C97A/L99A**, not L99A alone. No missing ATOM residues. Alternate conformers exist. |
| 3DMX A | 164/164 | Benzene-bound T4 static calibration reference; same three mutations. BNZ A900 has six heavy atoms. Alternate conformers exist. |
| 1M47 A | 133/122 | IL-2 starting structure requires preparation review: A1–5, A75–76 and A99–102 are absent; ARG81 lacks six side-chain atoms. Preserve CYS58–CYS105 disulfide. |
| 1PY2 A | 132/117 | IL-2 holo static calibration only. FRH A201 has 45 heavy atoms. Missing A1–5, A32–33, A74–77, A79–80 and A98–99; ARG81 is partial. Preserve CYS58–CYS105. B/C/D are separate deposited protein copies excluded from calibration. |

`reference-manifest.json` contains all deposited chains, sequences, exact missing-residue/atom and disulfide records, assembly records, and chosen alternate conformers. Absence of a missing-residue record is cross-checked against observed ATOM residue numbering and SEQRES count. These checks do not replace a full experimental structure-validation review.

## Measured reference neighborhoods

`reference-sites.json` measures chain-A protein heavy atoms within **5.0 Å or less** of any corresponding ligand heavy atom. It excludes waters, other protein chains, symmetry mates, hydrogens and absent/unmodeled atoms. Each contact includes minimum distance and the original source atom serial.

- **3DMX / BNZ A900:** A78, A84, A87, A88, A91, A99, A102, A103, A111, A118, A121, A153.
- **1PY2 / FRH A201:** A34, A35, A38, A39, A41, A42, A43, A44, A45, A62, A65, A69, A72, A73, A111.

The two derived files `3DMX_A-protein.pdb` and `1PY2_A-protein.pdb` retain the selected deposited heavy-atom coordinates and relevant disulfide records, remove ligands and other chains, and clear the selected alternate-location labels. They are **static calibration inputs, not simulation-prepared structures**.

No fpocket results are included. Run pinned fpocket on the derived protein inputs, then report actual pocket-lining-residue overlap and alpha-sphere proximity to the measured ligand site. Choosing a detection acceptance threshold and interpreting its result requires scientific review. A five-angstrom ligand neighborhood is not itself a pocket prediction or a ground truth for cryptic-site emergence.

## fpocket pin

The official release is 4.2.3, resolving to commit `4bb0d8447f62fee77e2c3c29f54b5fcaf5e2c066`. The archive at `https://github.com/Discngine/fpocket/archive/refs/tags/4.2.3.tar.gz` has SHA256 `62b3da6490eeab0db488f0182150d340de2be0be23f4fd1def9d5846ce724ede`. Source inspection confirms the main MIT license and two distinct bundled Qhull notices. `fpocket-source-pin.json` and `fpocket-license-notices/` retain verification data and notices.

**Do not commit `fpocket-4.2.3.tar.gz`** (106,217,381 bytes) to the application repository. It is a temporary verification download. The integration assets are the PDBs, generator, JSON files, this README and notices.
