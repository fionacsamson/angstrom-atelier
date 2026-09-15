"""Imported coordinate identity and scientific gates survive the worker boundary."""
import copy
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from backend.targets import resolve_target, source_record, target_by_id, target_definition_hash
from backend.simulation import preparation_identity, verify_preparation_target, PROTOCOL
from backend.pockets import pdb_for_frame


def custom_source():
    atoms = [{"name": "CA", "resId": rid, "insertionCode": ins, "chain": "B", "resName": "ALA", "element": "C"}
             for rid, ins in [("101", ""), ("102", "A"), ("107", "")]]
    pdb = pdb_for_frame(atoms, [[0, 0, 0], [1.45, 0, 0], [2.90, 0, 0]])
    digest = hashlib.sha256(pdb.encode()).hexdigest()
    definition = {"id": "custom-" + digest[:16], "pdbId": "Imported", "title": "Imported author numbering",
                  "chain": "B", "residueCount": 3, "sourceSha256": digest, "builtin": False,
                  "suitability": {"canPrepare": True}, "sequence": ["ALA"] * 3, "mutations": [], "disulfides": None}
    return definition, pdb, atoms


def test_custom_target_worker_rejects_wrong_source_unsupported_target_and_builtin_override():
    definition, pdb, _ = custom_source()
    assert resolve_target(definition["id"], definition, pdb, require_source=True) == definition
    with pytest.raises(ValueError, match="checksum"):
        resolve_target(definition["id"], definition, pdb + "\n")
    with pytest.raises(ValueError, match="source bytes"):
        resolve_target(definition["id"], definition, require_source=True)
    rejected = copy.deepcopy(definition); rejected["suitability"]["canPrepare"] = False
    with pytest.raises(ValueError, match="suitability"):
        resolve_target(rejected["id"], rejected, pdb)
    builtin = target_by_id("1UBQ"); builtin["chain"] = "B"
    with pytest.raises(ValueError, match="pinned construct"):
        resolve_target("1UBQ", builtin)


def test_custom_source_preserves_author_numbering_insertion_and_sequence_order():
    definition, pdb, _ = custom_source()
    record = json.loads(json.dumps(source_record(pdb, definition), sort_keys=True))
    assert record["residueOrder"] == ["B:101:", "B:102:A", "B:107:"]
    assert record["sequence"] == ["ALA"] * 3
    assert "full biological sequence is not asserted" in record["sequenceSource"]
    with pytest.raises(ValueError, match="complete construct"):
        source_record(pdb, target_by_id("1UBQ"))


def test_custom_preparation_review_preserves_mapping_and_binds_definition(tmp_path):
    from backend.cli import preparation_checks
    definition, pdb, atoms = custom_source()
    xyz = np.array([[0., 0., 0.], [1.45, 0., 0.], [2.90, 0., 0.]])
    np.save(tmp_path / "initial-positions.npy", xyz)
    np.save(tmp_path / "reference.npy", xyz)
    (tmp_path / "source.pdb").write_text(pdb)
    topology = {"atoms": [{**a, "residue": f"{a['chain']}:{a['resId']}:{a['insertionCode']}"} for a in atoms],
                "caIndices": [0, 1, 2], "bonds": [[0, 1], [1, 2]]}
    (tmp_path / "topology.json").write_text(json.dumps(topology))
    samples, time_ps = [], 0.
    for stage in PROTOCOL["stages"]:
        count = 100 if stage["name"] == "unrestrained-npt" else 1
        for _ in range(count):
            time_ps += stage["durationPs"] / count
            samples.append({"stage": stage["name"], "timePs": time_ps, "potentialEnergyKjMol": -100.,
                            "temperatureK": 300., "volumeNm3": 200., "minProteinBondAngstrom": 1.2, "maxProteinBondAngstrom": 2.1})
    manifest = {"targetId": definition["id"], "targetDefinition": definition,
                "targetDefinitionHash": target_definition_hash(definition), "sourceSha256": definition["sourceSha256"],
                "protocol": PROTOCOL, "seed": 42, "software": {"test": True}, "proteinSystemIndices": [0, 1, 2],
                "initialPositionsSha256": hashlib.sha256((tmp_path / "initial-positions.npy").read_bytes()).hexdigest(),
                "complete": True, "minimizationComplete": True, "stageIndex": len(PROTOCOL["stages"]), "stageSteps": 0,
                "diagnostics": samples, "sourceRecord": source_record(pdb, definition), "missingResidues": [], "disulfideResidueKeys": []}
    manifest["preparationHash"] = preparation_identity(manifest)
    path = tmp_path / "preparation.json"; path.write_text(json.dumps(manifest, sort_keys=True))
    assert preparation_checks(path)["decision"] == "approved"
    verify_preparation_target(manifest, definition)
    changed = {**definition, "title": "Changed construct description"}
    with pytest.raises(ValueError, match="definition"):
        verify_preparation_target(manifest, changed)
    topology["atoms"][1]["insertionCode"] = ""
    (tmp_path / "topology.json").write_text(json.dumps(topology))
    assert any("identity/order" in failure for failure in preparation_checks(path)["failures"])


def test_openmm_custom_preparation_preserves_non_a_chain_offset_numbering_and_insertions(tmp_path):
    pytest.importorskip("openmm"); pytest.importorskip("pdbfixer")
    from backend.simulation import prepare_structure
    source = Path(__file__).resolve().parents[1] / "references" / "1UBQ.pdb"
    # Use the real deposited geometry and complete heavy atoms, while author
    # identity deliberately exercises all prior hard-coded panel assumptions.
    lines = []
    for line in source.read_text().splitlines():
        if line.startswith("ATOM  ") and line[21:22] == "A":
            old = int(line[22:26]); insertion = "A" if old == 2 else " "
            lines.append(line[:21] + "B" + f"{old+100:4d}" + insertion + line[27:])
    pdb = "\n".join(lines + ["TER", "END", ""])
    digest = hashlib.sha256(pdb.encode()).hexdigest()
    definition = {"id": "custom-" + digest[:16], "pdbId": "1UBQ-test", "title": "Offset-numbered test construct",
                  "chain": "B", "residueCount": 76, "sourceSha256": digest, "builtin": False,
                  "suitability": {"canPrepare": True}, "mutations": [], "disulfides": None}
    result = prepare_structure(definition["id"], tmp_path, platform_name="CPU", target_definition=definition, source_pdb=pdb)
    topology = json.loads((result["path"] / "topology.json").read_text())
    ca = [topology["atoms"][index] for index in topology["caIndices"]]
    assert len(ca) == 76 and {atom["chain"] for atom in topology["atoms"]} == {"B"}
    assert [atom["residue"] for atom in ca[:3]] == ["B:101:", "B:102:A", "B:103:"]
    assert max(int(atom["resId"]) for atom in ca) == 176
    assert len(topology["atoms"]) == len(lines)
    assert result["manifest"]["sourceSha256"] == digest
    assert (result["path"] / "source.pdb").read_text() == pdb
    verify_preparation_target(result["manifest"], resolve_target(definition["id"], definition))
