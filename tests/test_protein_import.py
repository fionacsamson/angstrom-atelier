import hashlib
import json

import pytest

from backend import protein_import as imports


def atom(serial, name="CA", residue="ALA", chain="A", rid="1", insertion="", point=(0., 0., 0.), alt="", record="ATOM", element="C"):
    x, y, z = point
    return f"{record:<6}{serial:5d} {name:>4}{alt:1}{residue:>3} {chain}{rid:>4}{insertion:1}   {x:8.3f}{y:8.3f}{z:8.3f}{1.:6.2f}{20.:6.2f}          {element:>2}  "


def upload(text, filename="protein.pdb"):
    return imports.inspect_protein({"kind": "upload", "content": text, "filename": filename})


def test_chain_selection_exact_coordinates_order_insertions_and_hash():
    text = "\n".join(["TITLE     A real chain", atom(1, rid="12", chain="B", point=(42.25, 3.5, -7.25)), atom(2, rid="12", insertion="A", chain="B", point=(45.25, 3.5, -7.25)), atom(3, rid="1", chain="C"), "END"])
    inspected = upload(text)
    assert [chain["id"] for chain in inspected["chains"]] == ["B", "C"]
    target, data, preview = imports.build_target(inspected, "B")
    assert target["builtin"] is False and target["id"].startswith("custom-")
    assert target["chain"] == "B" and target["residueCount"] == 2
    assert target["sourceSha256"] == hashlib.sha256(data).hexdigest()
    assert target["originalSourceSha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert inspected["_sourceText"] == text
    assert [a["residue"] for a in preview["atoms"]] == ["B:12:", "B:12:A"]
    assert preview["frames"][0]["xyz"] == [[42.25, 3.5, -7.25], [45.25, 3.5, -7.25]]
    assert preview["frames"][0]["pockets"] == []
    assert preview["metadata"]["preview"] is True
    assert " C   1" not in data.decode()
    assert any("backbone" in reason for reason in target["suitability"]["reasons"])


def test_first_model_and_one_residue_altloc_are_retained():
    text = "\n".join(["MODEL        1", atom(1, point=(10., 0., 0.), alt="B"), atom(2, point=(20., 0., 0.), alt="A"), atom(3, name="N", point=(21., 0., 0.), element="N"), "ENDMDL", "MODEL        2", atom(4, point=(90., 0., 0.)), "ENDMDL"])
    inspected = upload(text)
    _, _, preview = imports.build_target(inspected, "A")
    assert preview["frames"][0]["xyz"] == [[20., 0., 0.], [21., 0., 0.]]
    assert inspected["provenance"]["alternativeLocations"] == [{"residue": "A:1:", "selected": "A", "available": ["A", "B"]}]


@pytest.mark.parametrize("value", ["     nan", "     inf", "invalid!"])
def test_invalid_atom_coordinates_are_rejected_instead_of_silently_omitted(value):
    line = atom(1)
    with pytest.raises(ValueError, match="coordinates"):
        upload(line[:30] + value + line[38:])


def test_complete_sequence_gap_and_numbering_only_gap_are_blocked():
    seqres = "SEQRES   1 A    3  ALA GLY ALA"
    inspected = upload("\n".join([seqres, atom(1), atom(2, rid="3", point=(4., 0., 0.))]))
    assert inspected["chains"][0]["sequence"] == ["ALA", "GLY", "ALA"]
    assert not inspected["chains"][0]["suitability"]["canPrepare"]
    assert any("missing" in reason for reason in inspected["chains"][0]["suitability"]["reasons"])
    no_seqres = upload("\n".join([atom(1), atom(2, rid="3", point=(4., 0., 0.))]))
    assert not no_seqres["chains"][0]["suitability"]["canPrepare"]
    assert any("numbering" in reason for reason in no_seqres["chains"][0]["suitability"]["reasons"])


def test_nonstandard_residue_and_cofactor_require_review_but_can_be_viewed():
    text = "\n".join(["SEQRES   1 A    2  ALA MSE", atom(1), atom(2, residue="MSE", record="HETATM", rid="2", point=(4., 0., 0.)), atom(3, name="FE", residue="HEM", record="HETATM", rid="8", point=(2., 3., 4.), element="FE")])
    inspected = upload(text)
    target, _, preview = imports.build_target(inspected, "A")
    assert [atom["resName"] for atom in preview["atoms"]] == ["ALA", "MSE"]
    assert not target["suitability"]["canPrepare"]
    assert any("MSE" in reason for reason in target["suitability"]["reasons"])
    assert any("HEM" in reason for reason in target["suitability"]["reasons"])
    assert target["provenance"]["heterogens"] == ["HEM", "MSE"]


def test_bound_water_can_be_removed_without_blocking_md():
    backbone = [atom(1, "N", point=(0., 0., 0.), element="N"), atom(2, "CA", point=(1.4, 0., 0.)), atom(3, "C", point=(2.8, 0., 0.)), atom(4, "N", rid="2", point=(4.1, 0., 0.), element="N"), atom(5, "CA", rid="2", point=(5.5, 0., 0.)), atom(6, "C", rid="2", point=(6.9, 0., 0.))]
    backbone += [atom(7, "N", rid="3", point=(8.2, 0., 0.), element="N"), atom(8, "CA", rid="3", point=(9.6, 0., 0.)), atom(9, "C", rid="3", point=(11., 0., 0.))]
    inspected = upload("\n".join(backbone + [atom(10, name="O", residue="HOH", record="HETATM", rid="8", element="O")]))
    target, _, _ = imports.build_target(inspected, "A")
    assert target["suitability"]["canPrepare"]
    assert "HOH" in target["provenance"]["heterogens"]


def test_crosschain_disulfide_is_not_silently_reduced():
    line = list(" " * 80)
    line[:6] = "SSBOND"
    line[15], line[29] = "A", "B"
    line[17:21], line[31:35] = "   1", "   1"
    inspected = upload("\n".join(["".join(line), atom(1, residue="CYS"), atom(2, residue="CYS", rid="2"), atom(3, residue="CYS", chain="B")]))
    assert any("crosslink" in reason for reason in inspected["chains"][0]["suitability"]["reasons"])


def test_upload_is_bounded_and_user_supplied_url_is_not_fetched(monkeypatch):
    monkeypatch.setattr(imports, "_fetch", lambda *_: pytest.fail("Unexpected network request"))
    with pytest.raises(ValueError, match="four-character"):
        imports.inspect_protein({"kind": "pdb", "identifier": "https://localhost/private"})
    with pytest.raises(ValueError, match="4 MB"):
        upload("A" * (imports.MAX_SOURCE_BYTES + 1))
    with pytest.raises(ValueError, match="text"):
        upload("ATOM\x00")


CIF = """data_test
_struct.title 'A small structure'
loop_
_entity_poly_seq.entity_id
_entity_poly_seq.num
_entity_poly_seq.mon_id
1 1 ALA
1 2 GLY
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.type_symbol
_atom_site.label_atom_id
_atom_site.label_alt_id
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.label_entity_id
_atom_site.label_seq_id
_atom_site.pdbx_PDB_ins_code
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.occupancy
_atom_site.B_iso_or_equiv
_atom_site.auth_seq_id
_atom_site.auth_comp_id
_atom_site.auth_asym_id
_atom_site.auth_atom_id
_atom_site.pdbx_PDB_model_num
ATOM 1 C CA . ALA X 1 1 ? 1.23456 2 3 1 20 52 ALA B CA 1
ATOM 2 C CA . GLY X 1 2 A 5.23456 2 3 1 20 52 GLY B CA 1
#
"""


def test_mmcif_preserves_author_ids_insertion_and_native_precision():
    inspected = upload(CIF, "test.cif")
    target, data, preview = imports.build_target(inspected, "B")
    assert target["sequence"] == ["ALA", "GLY"]
    assert any("backbone" in reason for reason in target["suitability"]["reasons"])
    assert target["provenance"]["parser"] == "gemmi-0.7.5"
    assert [atom["residue"] for atom in preview["atoms"]] == ["B:52:", "B:52:A"]
    assert preview["frames"][0]["xyz"][0][0] == 1.23456
    assert b"   1.235" in data
    assert target["provenance"]["normalizedCoordinatePrecisionAngstrom"] == .001


def test_long_author_chain_can_be_viewed_but_not_silently_renamed_for_md():
    inspected = upload(CIF.replace("ALA B CA", "ALA LONG CA").replace("GLY B CA", "GLY LONG CA"), "test.cif")
    target, data, preview = imports.build_target(inspected, "LONG")
    assert target["chain"] == "LONG" and not data
    assert not target["suitability"]["canPrepare"]
    assert preview["atoms"][0]["residue"] == "LONG:52:"


def test_pdb_fetch_has_fixed_provider_and_source_hash(monkeypatch):
    fetched = []
    def fetch(url, *args):
        fetched.append(url)
        return CIF.encode()
    monkeypatch.setattr(imports, "_fetch", fetch)
    inspected = imports.inspect_protein({"kind": "pdb", "identifier": " 1ubq "})
    assert fetched == ["https://files.rcsb.org/download/1UBQ.cif"]
    assert inspected["source"]["sha256"] == hashlib.sha256(CIF.encode()).hexdigest()


def test_uniprot_uses_exact_prediction_and_rejects_external_model_url(monkeypatch):
    requests = []
    def fetch(url, *args):
        requests.append(url)
        if "/api/" in url:
            return json.dumps([{"uniprotAccession": "P01308", "pdbUrl": "https://alphafold.ebi.ac.uk/files/AF-P01308-F1-model_v6.pdb", "uniprotDescription": "Insulin"}]).encode()
        return (atom(1) + "\n" + atom(2, rid="2", point=(4., 0., 0.))).encode()
    monkeypatch.setattr(imports, "_fetch", fetch)
    inspected = imports.inspect_protein({"kind": "uniprot", "identifier": "P01308"})
    assert len(requests) == 2 and inspected["title"] == "Insulin"
    assert any("predicted" in warning for warning in inspected["chains"][0]["suitability"]["warnings"])
    monkeypatch.setattr(imports, "_fetch", lambda *args: json.dumps([{"uniprotAccession": "P01308", "pdbUrl": "https://localhost/secret"}]).encode())
    with pytest.raises(ValueError, match="unsupported model URL"):
        imports.inspect_protein({"kind": "uniprot", "identifier": "P01308"})


def test_redirect_validator_rejects_credentials_ports_and_non_https():
    assert imports._allowed_url("https://files.rcsb.org/download/1UBQ.cif")
    for url in ["http://files.rcsb.org/download/1UBQ.cif", "https://user:password@files.rcsb.org/private", "https://files.rcsb.org:123/private", "https://evil.example/file.pdb"]:
        assert not imports._allowed_url(url)


def test_annotation_identity_survives_mmcif_and_pdb_normalization():
    annotations = """loop_
_struct_conf.id
_struct_conf.conf_type_id
_struct_conf.beg_auth_asym_id
_struct_conf.beg_auth_seq_id
_struct_conf.pdbx_beg_PDB_ins_code
_struct_conf.end_auth_asym_id
_struct_conf.end_auth_seq_id
_struct_conf.pdbx_end_PDB_ins_code
H1 HELX_P B 52 ? B 52 A
loop_
_struct_conn.id
_struct_conn.conn_type_id
_struct_conn.ptnr1_auth_asym_id
_struct_conn.ptnr1_auth_seq_id
_struct_conn.pdbx_ptnr1_PDB_ins_code
_struct_conn.ptnr2_auth_asym_id
_struct_conn.ptnr2_auth_seq_id
_struct_conn.pdbx_ptnr2_PDB_ins_code
disulf1 disulf B 52 ? B 52 A
"""
    inspected = upload(CIF + annotations, "test.cif")
    target, data, preview = imports.build_target(inspected, "B")
    assert preview["secondary"] == ["helix", "helix"]
    assert target["disulfideResidueKeys"] == [["B:52:", "B:52:A"]]
    normalized = upload(data.decode())
    _, _, restored_preview = imports.build_target(normalized, "B")
    assert restored_preview["secondary"] == ["helix", "helix"]


def test_title_cannot_inject_coordinates_into_normalized_source():
    inspected = upload(atom(1) + "\n" + atom(2, rid="2"))
    _, data, preview = imports.build_target(inspected, "A", "Ångström\n" + atom(999, chain="Z"))
    assert len([line for line in data.decode().splitlines() if line.startswith("ATOM")]) == 2
    assert len(preview["atoms"]) == 2
    assert data.isascii()


def test_mmcif_prefers_entity_name_and_retains_deposition_title():
    inspected = upload(CIF + "loop_\n_entity.id\n_entity.type\n_entity.pdbx_description\n1 polymer 'Small protein'\n", "test.cif")
    assert inspected["title"] == "Small protein"
    assert inspected["chains"][0]["title"] == "Small protein"
    assert inspected["provenance"]["depositionTitle"] == "A small structure"
    target, _, _ = imports.build_target(inspected, "B", "My editable name")
    assert target["title"] == "My editable name"


def test_pdb_compound_names_follow_the_selected_chain():
    text = "\n".join(["TITLE     A long publication title", "COMPND    MOL_ID: 1; MOLECULE: First protein; CHAIN: A;", "COMPND   2 MOL_ID: 2; MOLECULE: Second protein;", "COMPND   3 CHAIN: B, C;", atom(1), atom(2, chain="B"), atom(3, chain="C")])
    inspected = upload(text)
    assert inspected["title"] == "First protein"
    assert [chain["title"] for chain in inspected["chains"]] == ["First protein", "Second protein", "Second protein"]
    target, _, _ = imports.build_target(inspected, "C")
    assert target["title"] == "Second protein"
