"""Annotate residue overlap with measured ligand neighborhoods, without geometry claims.

Reference sets were measured from checksum-pinned deposited heavy atoms at <=5 Å
in references/reference-sites.json. Author chain/residue/insertion IDs match the
vetted apo targets at every listed residue. This is a display heuristic, separate
from fpocket calibration and from the tracker's temporal opening classification.
"""
from __future__ import annotations

from copy import deepcopy


_REFERENCES = {
    "3DMV": {
        "id": "t4-benzene-reference",
        "description": "overlaps known T4 cavity",
        "sourcePdbId": "3DMX",
        "sourceSha256": "54a55df24a534122d0c80a99eb622c441648a5c02ee92559e9116e536474dcd2",
        "ligand": {"name": "BNZ", "chain": "A", "resId": "900", "insertionCode": "", "heavyAtomCount": 6},
        "residueNumbers": (78, 84, 87, 88, 91, 99, 102, 103, 111, 118, 121, 153),
    },
    "1M47": {
        "id": "il2-frh-reference",
        "description": "overlaps IL-2 reference groove",
        "sourcePdbId": "1PY2",
        "sourceSha256": "e7cac936fc8a3d96055e3ad0a14c035f22cc9cb8fd4b24b9119645397ceab255",
        "ligand": {"name": "FRH", "chain": "A", "resId": "201", "insertionCode": "", "heavyAtomCount": 45},
        "residueNumbers": (34, 35, 38, 39, 41, 42, 43, 44, 45, 62, 65, 69, 72, 73, 111),
    },
}


def annotate_reference_sites(pockets: list[dict], targetId: str) -> list[dict]:
    """Return independent copies with a referenceSite only when both gates pass.

    Residue IDs must use the pipeline's exact chain:authorResidue:insertionCode
    form. Deduplication prevents repeated lining atoms from inflating overlap.
    Unmatched pockets have no referenceSite; this does not imply a novel site.
    Recompute this annotation per frame, preserving all temporal labels/flags.
    """
    result = deepcopy(pockets)
    reference = _REFERENCES.get(targetId)
    for pocket in result:
        pocket.pop("referenceSite", None)
        if reference is None:
            continue
        expected_order = [f"A:{number}:" for number in reference["residueNumbers"]]
        expected = set(expected_order)
        detected = set(pocket.get("residues", []))
        shared = expected & detected
        union = expected | detected
        # Integer comparisons make the inclusive 0.5 / 0.3 boundaries exact.
        if 2 * len(shared) < len(expected) or 10 * len(shared) < 3 * len(union):
            continue
        pocket["referenceSite"] = {
            **{key: deepcopy(value) for key, value in reference.items() if key != "residueNumbers"},
            "targetId": targetId,
            "method": "residue-overlap",
            "sourceUrl": f"https://www.rcsb.org/structure/{reference['sourcePdbId']}",
            "proteinChain": "A",
            "referenceCutoffAngstrom": 5.0,
            "contactDefinition": "Deposited protein heavy atom within 5 Å of a deposited ligand heavy atom; chain A only.",
            "referenceResidues": expected_order,
            "matchedResidues": [residue for residue in expected_order if residue in shared],
            "matchedResidueCount": len(shared),
            "referenceResidueCount": len(expected),
            "pocketResidueCount": len(detected),
            "referenceResidueRecall": len(shared) / len(expected),
            "residueJaccard": len(shared) / len(union),
            "thresholds": {"minimumReferenceResidueRecall": 0.5, "minimumResidueJaccard": 0.3},
            "interpretation": "Residue overlap with a static ligand neighborhood only; no geometry match, binding, affinity, or pocket novelty is established.",
        }
    return result
