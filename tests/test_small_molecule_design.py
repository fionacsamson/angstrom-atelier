from pathlib import Path
import os

import pytest

from backend.small_molecule_design import (
    docking_box, generate_candidates, pocket_fit, prepare_ligand,
    prepare_receptor, restore_terminal_oxygen_names, validate_receptor_coordinates, validate_source,
)

REPO = Path(os.environ.get("ATELIER_REPO_ROOT", Path(__file__).resolve().parents[1]))


def receptor_fixture():
    lines = [line for line in (REPO / "public/data/1UBQ.pdb").read_text().splitlines()
             if line.startswith("ATOM  ") and line[21] == "A"]
    atoms, xyz = [], []
    for line in lines:
        atoms.append({"name": line[12:16].strip(), "element": line[76:78].strip(),
                      "chain": "A", "resId": line[22:26].strip(), "resName": line[17:20].strip(),
                      "insertionCode": line[26].strip(), "residue": f"A:{int(line[22:26])}:{line[26].strip()}"})
        xyz.append([float(line[30:38]), float(line[38:46]), float(line[46:54])])
    return atoms, xyz, "\n".join(lines + ["TER", "END", ""])


def test_source_rejects_ambiguous_identity_and_nonfinite_coordinates():
    atom = {"name": "CA", "element": "C", "chain": "A", "resId": "1", "residue": "A:1:", "resName": "ALA"}
    source = {"topology": {"atoms": [atom]}, "coordinates": [[0, 0, 0]], "proteinPdb": "ATOM",
              "pocket": {"points": [[0, 0, 0]], "radii": [2.0]}}
    assert validate_source(source)[0] == [atom]
    source["coordinates"] = [[float("nan"), 0, 0]]
    with pytest.raises(ValueError, match="finite"):
        validate_source(source)
    source["coordinates"] = [[0, 0, 0], [0, 0, 0]]
    source["topology"]["atoms"] = [atom, atom]
    with pytest.raises(ValueError, match="duplicate"):
        validate_source(source)


def test_box_contains_measured_spheres_and_rejects_huge_site():
    box = docking_box({"points": [[0, 0, 0], [4, 0, 0]], "radii": [2, 3]})
    assert box["center"] == [2.5, 0, 0]
    assert box["size"] == [17, 14, 14]
    with pytest.raises(ValueError, match="32 Å"):
        docking_box({"points": [[0, 0, 0], [40, 0, 0]], "radii": [2, 2]})


def test_generated_chemistry_is_distinct_bounded_and_reproducible():
    pytest.importorskip("rdkit")
    from rdkit import Chem
    candidates = generate_candidates(24)
    smiles = [row["smiles"] for row in candidates]
    assert len(smiles) == len(set(smiles)) == 24
    assert smiles == [row["smiles"] for row in generate_candidates(24)]
    assert {row["generation"] for row in candidates} == {"seed-fragment", "brics-enumeration"}
    for row in candidates:
        mol = row["mol"]
        assert Chem.GetFormalCharge(mol) == 0
        assert not any(a.GetAtomicNum() == 0 for a in mol.GetAtoms())
        assert row["molecularWeight"] <= 330
    with pytest.raises(ValueError):
        generate_candidates(100)


def test_ligand_preparation_retains_identity_and_generates_finite_3d():
    pytest.importorskip("meeko")
    import numpy as np
    from rdkit import Chem
    candidate = generate_candidates(2)[0]
    first, pdbqt, preparation = prepare_ligand(candidate, 42)
    second, _, _ = prepare_ligand(candidate, 42)
    assert Chem.MolToSmiles(Chem.RemoveHs(first)) == candidate["smiles"]
    assert np.isfinite(first.GetConformer().GetPositions()).all()
    assert np.allclose(first.GetConformer().GetPositions(), second.GetConformer().GetPositions())
    assert "REMARK SMILES " in pdbqt and "REMARK SMILES IDX" in pdbqt
    assert preparation["embedding"] == "ETKDGv3"


def test_meeko_preserves_real_protein_heavy_atoms():
    pytest.importorskip("meeko")
    from meeko import Polymer, PDBQTWriterLegacy
    atoms, xyz, pdb = receptor_fixture()
    receptor, flexible = PDBQTWriterLegacy.write_string_from_polymer(Polymer.from_pdb_string(pdb))
    assert not flexible
    receptor, renames = restore_terminal_oxygen_names(atoms, xyz, receptor)
    assert all(item["coordinatesChanged"] is False for item in renames)
    validation = validate_receptor_coordinates(atoms, xyz, receptor)
    assert validation["heavyAtomCount"] == len(atoms)
    assert validation["maxCoordinateRoundingErrorAngstrom"] <= 0.000501
    with pytest.raises(ValueError, match="identities"):
        validate_receptor_coordinates(atoms, xyz, "\n".join(receptor.splitlines()[1:]))
    shifted = [p[:] for p in xyz]
    shifted[0][0] += 0.01
    with pytest.raises(ValueError, match="moved"):
        validate_receptor_coordinates(atoms, shifted, receptor)


def test_pocket_filter_rejects_far_pose_and_clashing_pose():
    pytest.importorskip("scipy")
    pocket = {"points": [[0, 0, 0]], "radii": [2.0]}
    atoms = [{"element": "C", "residue": "B:3:A"}]
    assert pocket_fit([[0, 0, 0]], pocket, atoms, [[3, 0, 0]])["accepted"]
    assert pocket_fit([[0, 0, 0]], pocket, atoms, [[3, 0, 0]])["contactResidues"] == ["B:3:A"]
    assert not pocket_fit([[30, 0, 0]], pocket, atoms, [[3, 0, 0]])["accepted"]
    assert not pocket_fit([[0, 0, 0]], pocket, atoms, [[1, 0, 0]])["accepted"]


@pytest.mark.parametrize("target", ["1UBQ", "3DMV", "1M47"])
def test_measured_pilot_receptors_preserve_topology_and_exact_conformation(target):
    pytest.importorskip("meeko")
    from backend.library import _package
    from backend.export import pdb_text
    package, _ = _package(target, REPO / "references/library")
    frame = next(f for f in package["frames"] if f.get("analysis", {}).get("pockets"))
    topology = package["topology"]
    source = {"topology": topology, "coordinates": frame["xyz"], "pocket": frame["analysis"]["pockets"][0],
              "proteinPdb": pdb_text(topology["atoms"], frame["xyz"], target)}
    receptor, validation = prepare_receptor(source)
    assert validation["heavyAtomCount"] == len(topology["atoms"])
    assert validation["maxCoordinateRoundingErrorAngstrom"] <= 0.000501
    assert validation["connectivitySource"] == "simulation-topology"
    if target == "1M47":
        # Formerly failed because Meeko MCS swapped modeled SER C/O and CB/OG.
        assert validation["residueTemplates"]["A:4"] == "SER"
        assert validation["residueTemplates"]["A:58"] == "CYX"
        assert validation["residueTemplates"]["A:105"] == "CYX"
    bad_source = {**source, "topology": {**topology, "bonds": topology["bonds"][1:]}}
    with pytest.raises(ValueError, match="connectivity"):
        prepare_receptor(bad_source)


def test_vina_docks_real_fragment_and_exports_matching_chemistry(tmp_path):
    """Small real CPU docking check; no network, cloud SDK, or GPU required."""
    pytest.importorskip("vina")
    from rdkit import Chem
    import numpy as np
    from backend.library import _package
    from backend.export import pdb_text
    from backend.small_molecule_design import run_small_molecule_design
    package, _ = _package('3DMV', REPO / 'references/library')
    frame = next(f for f in package['frames'] if f['seq'] == 380)
    pocket = next(p for p in frame['analysis']['pockets'] if p['id'] == 2)
    topology = package['topology']
    source = {'topology': topology, 'coordinates': frame['xyz'], 'pocket': pocket,
              'proteinPdb': pdb_text(topology['atoms'], frame['xyz'], 'T4 test')}
    result = run_small_molecule_design(source, tmp_path / 'design', {'seed': 42, 'candidateLimit': 1, 'exhaustiveness': 2})
    assert result['status'] == 'completed' and len(result['candidates']) == 1
    candidate = result['candidates'][0]
    assert candidate['smiles'] == 'c1ccccc1'
    sdf = list(Chem.SDMolSupplier(str(tmp_path / 'design' / candidate['sdfPath']), removeHs=False))
    by_name = {mol.GetProp('_Name'): mol for mol in sdf}
    for pose in candidate['poses']:
        mol = by_name[pose['id']]
        assert Chem.MolToSmiles(mol) == candidate['smiles']
        np.testing.assert_allclose(mol.GetConformer().GetPositions(), pose['xyz'], atol=0.0001)
        assert float(mol.GetProp('docking_score_kcal_mol')) == pose['score']
        assert pose['fit']['accepted']
