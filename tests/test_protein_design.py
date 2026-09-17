"""Contract fixtures only: these synthetic structures are never product results."""
from copy import deepcopy
import csv
import json
from pathlib import Path

import numpy as np
import pytest

from backend.protein_design import (assess_surface_accessibility, build_command,
                                   parse_protein_results, prepare_protein_input)


def source_fixture():
    atoms, xyz = [], []
    for rid, insertion, resname, point in [(41, "", "ALA", [0., 0., 0.]),
                                         (41, "A", "GLY", [4., 1., 0.]),
                                         (45, "", "SER", [7., 0., 2.]),
                                         (48, "", "VAL", [10., 2., 1.])]:
        atoms.append({"chain": "X", "resId": str(rid), "insertionCode": insertion,
                      "resName": resname, "residue": f"X:{rid}:{insertion}", "name": "CA", "element": "C"})
        xyz.append(point)
    return {"proteinPdb": "REMARK synthetic parser fixture\nEND\n", "topology": {"atoms": atoms}, "coordinates": xyz,
            "pocket": {"residues": ["X:41:A", "X:45:"], "center": [4., 6., 0.], "points": [[4., 6., 0.]]},
            "provenance": {"runId": "synthetic", "segmentId": "segment", "frameSeq": 7}}


def test_canonical_hotspots_preserve_author_insertions_and_coordinates(tmp_path):
    source = source_fixture()
    before = deepcopy(source)
    spec, mapping = prepare_protein_input(source, tmp_path, 60)
    assert spec["entities"][0]["file"]["binding_types"] == [{"chain": {"id": "A", "binding": "2,3"}}]
    assert mapping["residues"][1]["sourceResId"] == "41"
    assert mapping["residues"][1]["sourceInsertionCode"] == "A"
    assert mapping["targetSequences"] == {"A": "AGSV"}
    assert spec["entities"][1] == {"protein": {"id": "B", "sequence": "60"}}
    assert source == before
    np.testing.assert_array_equal(np.fromfile(tmp_path / "source-coordinates.f32", dtype="<f4").reshape(-1, 3), source["coordinates"])
    pdb = (tmp_path / "target-canonical.pdb").read_text()
    assert [line[22:26].strip() for line in pdb.splitlines() if line.startswith("ATOM")] == ["1", "2", "3", "4"]


def test_missing_hotspot_fails_instead_of_silently_retargeting(tmp_path):
    source = source_fixture()
    source["pocket"]["residues"] = ["X:41:B"]
    with pytest.raises(ValueError, match="absent"):
        prepare_protein_input(source, tmp_path)


def test_surface_screen_distinguishes_open_route_and_enclosed_cavity():
    source = source_fixture()
    assert assess_surface_accessibility(source)["eligible"]
    # Dense spherical shell of carbon atoms, synthetic geometric gate fixture.
    xyz = []
    for i in range(192):
        z = 1 - 2 * (i + .5) / 192
        theta = i * np.pi * (3 - np.sqrt(5))
        xyz.append((5*np.array([np.sqrt(1-z*z)*np.cos(theta), np.sqrt(1-z*z)*np.sin(theta), z])).tolist())
    source["coordinates"] = xyz
    source["topology"]["atoms"] = [dict(source["topology"]["atoms"][0]) for _ in xyz]
    source["pocket"].update(center=[0., 0., 0.], points=[[0., 0., 0.]])
    assert not assess_surface_accessibility(source)["eligible"]


def write_predicted_fixture(tmp_path, mapping, source, fail_filters=True):
    import gemmi
    # Known rigid motion lets us verify pose alignment independently.
    rotation = np.array([[0., -1., 0.], [1., 0., 0.], [0., 0., 1.]])
    shift = np.array([15., -6., 9.])
    structure = gemmi.Structure()
    model = gemmi.Model("1")
    for chain_name, residue_names, coordinates in [
        ("A", ["ALA", "GLY", "SER", "VAL"], source["coordinates"]),
        ("B", ["LEU"] * 40, [[i * 1.5, 6., 0.] for i in range(40)])]:
        chain = gemmi.Chain(chain_name)
        for index, (name, point) in enumerate(zip(residue_names, coordinates), 1):
            residue = gemmi.Residue()
            residue.name, residue.seqid = name, gemmi.SeqId(index, " ")
            atom = gemmi.Atom()
            atom.name, atom.element = "CA", gemmi.Element("C")
            atom.pos = gemmi.Position(*(np.asarray(point) @ rotation + shift))
            residue.add_atom(atom)
            chain.add_residue(residue)
        model.add_chain(chain)
    structure.add_model(model)
    ranked = tmp_path / "pipeline" / "final_ranked_designs"
    folder = ranked / "final_1_designs"
    folder.mkdir(parents=True)
    structure.make_mmcif_document().write_file(str(folder / "rank1_example.cif"))
    with (ranked / "final_designs_metrics_1.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["file_name", "designed_sequence", "pass_filters", "design_to_target_iptm", "min_design_to_target_pae"])
        writer.writeheader()
        writer.writerow({"file_name": "example.cif", "designed_sequence": "L" * 40, "pass_filters": not fail_filters,
                         "design_to_target_iptm": .64, "min_design_to_target_pae": 3.2})


def test_parser_aligns_binder_to_exact_source_and_preserves_failed_filters(tmp_path):
    source = source_fixture()
    _, mapping = prepare_protein_input(source, tmp_path)
    write_predicted_fixture(tmp_path, mapping, source)
    candidates, warnings = parse_protein_results(source, tmp_path, mapping)
    assert len(candidates) == 1 and warnings == []
    result = candidates[0]
    assert result["sequence"] == "L" * 40
    assert result["passedFilters"] is False
    assert result["metrics"]["receptorRmsdAngstrom"] < 1e-5
    assert result["metrics"]["design_to_target_iptm"] == .64
    assert any("did not pass" in w for w in result["warnings"])
    np.testing.assert_allclose(result["poses"][0]["xyz"][0], [0., 6., 0.], atol=1e-5)
    assert (tmp_path / result["pdbPath"]).exists()
    assert (tmp_path / result["complexPath"]).exists()


def test_parser_never_fabricates_missing_results(tmp_path):
    source = source_fixture()
    _, mapping = prepare_protein_input(source, tmp_path)
    candidates, warnings = parse_protein_results(source, tmp_path, mapping)
    assert candidates == [] and warnings


def test_parser_rejects_sequence_receptor_mismatch(tmp_path):
    source = source_fixture()
    _, mapping = prepare_protein_input(source, tmp_path)
    write_predicted_fixture(tmp_path, mapping, source)
    mapping["targetSequences"]["A"] = "GGGG"
    with pytest.raises(ValueError, match="unambiguously map"):
        parse_protein_results(source, tmp_path, mapping)


def test_command_bounds_generation_and_keeps_full_refolding_pipeline(tmp_path):
    command = build_command(tmp_path, {"candidateLimit": 1, "seed": 97},
                            {"design": "/cache/design.ckpt", "inverse": "/cache/inverse.ckpt", "folding": "/cache/fold.ckpt", "moldir": "/cache/mols.zip"})
    assert command[command.index("--num_designs")+1] == "1"
    assert "--steps" not in command
    assert "--no_subprocess" not in command and "filter_bindingsite=true" in command
    assert command[command.index("--use_kernels")+1] == "false"
    assert "--protocol" in command and "protein-anything" in command
    with pytest.raises(ValueError, match="one and four"):
        build_command(tmp_path, {"candidateLimit": 5}, {})
