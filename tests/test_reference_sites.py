from copy import deepcopy

from backend.reference_sites import annotate_reference_sites


T4 = [f"A:{number}:" for number in (78, 84, 87, 88, 91, 99, 102, 103, 111, 118, 121, 153)]
IL2 = [f"A:{number}:" for number in (34, 35, 38, 39, 41, 42, 43, 44, 45, 62, 65, 69, 72, 73, 111)]


def test_t4_inclusive_overlap_boundaries_preserve_temporal_meaning():
    original = [{"residues": T4[:6] + [f"A:{number}:" for number in range(200, 208)],
                 "label": "candidate opening", "persistent": True, "persistence": 2/3,
                 "deltaVolume": None, "points": [[1.0, 2.0, 3.0]]}]
    before = deepcopy(original)
    output = annotate_reference_sites(original, "3DMV")
    site = output[0]["referenceSite"]
    assert site["referenceResidueRecall"] == 0.5
    assert site["residueJaccard"] == 0.3
    assert site["description"] == "overlaps known T4 cavity"
    assert site["sourcePdbId"] == "3DMX"
    assert site["ligand"] == {"name": "BNZ", "chain": "A", "resId": "900", "insertionCode": "", "heavyAtomCount": 6}
    assert site["referenceResidueCount"] == 12 and site["matchedResidueCount"] == 6
    assert site["referenceCutoffAngstrom"] == 5.0
    assert {key: value for key, value in output[0].items() if key != "referenceSite"} == before[0]
    output[0]["points"][0][0] = 99
    assert original == before


def test_recall_and_jaccard_each_required():
    low_recall = {"residues": T4[:5]}
    low_jaccard = {"residues": T4[:6] + [f"A:{number}:" for number in range(200, 209)]}
    assert all("referenceSite" not in pocket for pocket in annotate_reference_sites([low_recall, low_jaccard], "3DMV"))


def test_il2_known_author_numbering_and_provenance():
    output = annotate_reference_sites([{"residues": IL2, "label": "baseline cavity", "persistent": False}], "1M47")
    site = output[0]["referenceSite"]
    assert output[0]["label"] == "baseline cavity" and not output[0]["persistent"]
    assert site["description"] == "overlaps IL-2 reference groove"
    assert site["sourcePdbId"] == "1PY2"
    assert site["sourceSha256"] == "e7cac936fc8a3d96055e3ad0a14c035f22cc9cb8fd4b24b9119645397ceab255"
    assert site["ligand"] == {"name": "FRH", "chain": "A", "resId": "201", "insertionCode": "", "heavyAtomCount": 45}
    assert site["referenceResidues"] == IL2
    assert site["referenceResidueRecall"] == site["residueJaccard"] == 1
    assert site["referenceResidueCount"] == 15
    assert site["method"] == "residue-overlap"
    assert "no geometry match" in site["interpretation"]
    assert not {"points", "center", "coordinates", "affinity"} & site.keys()


def test_chain_and_insertion_code_are_significant():
    wrong_chain = {"residues": [residue.replace("A:", "B:", 1) for residue in T4]}
    wrong_insertion = {"residues": [residue+"A" for residue in T4]}
    assert all("referenceSite" not in pocket for pocket in annotate_reference_sites([wrong_chain, wrong_insertion], "3DMV"))


def test_unique_residues_and_unmatched_targets_do_not_create_reference_claims():
    assert "referenceSite" not in annotate_reference_sites([{"residues": [T4[0]] * 30}], "3DMV")[0]
    assert "referenceSite" not in annotate_reference_sites([{"residues": T4}], "1UBQ")[0]
    assert "referenceSite" not in annotate_reference_sites([{"residues": []}], "3DMV")[0]
    assert annotate_reference_sites([], "1M47") == []


def test_annotation_is_deterministic_and_stale_claims_are_removed():
    first = annotate_reference_sites([{"residues": T4}], "3DMV")
    assert annotate_reference_sites(first, "3DMV") == first
    first[0]["residues"] = []
    second = annotate_reference_sites(first, "3DMV")
    assert "referenceSite" not in second[0]
    assert "referenceSite" in first[0]
