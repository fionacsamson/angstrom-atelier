"""Versioned browser/worker contract. Coordinates are always measured Ångströms."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    targetId: str
    seed: int = Field(default=42, ge=1, le=2147483646)
    durationNs: float = Field(default=5, gt=0, le=50)
    phase: Literal["calibration", "production"] = "production"
    wallSeconds: int = Field(default=1800, ge=10, le=1800)


class ProteinImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["pdb", "uniprot", "upload"]
    identifier: str | None = Field(default=None, max_length=32)
    filename: str | None = Field(default=None, max_length=200)
    content: str | None = Field(default=None, max_length=4_000_000)


class TargetImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inspectionId: str = Field(pattern=r"^[a-f0-9]{32}$")
    chain: str = Field(min_length=1, max_length=16)
    title: str | None = Field(default=None, max_length=120)


class PreparationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seed: int = Field(default=42, ge=1, le=2147483646)
    wallSeconds: int = Field(default=1800, ge=10, le=1800)


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    frameSeq: int = Field(ge=0)
    pocketId: int | None = None
    modality: Literal["small-molecule", "fragment", "protein-binder"] = "fragment"


class DesignOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seed: int = Field(default=42, ge=1, le=2_000_000_000)
    candidateCount: int = Field(default=12, ge=1, le=24)
    wallSeconds: int = Field(default=600, ge=30, le=1800)
    binderLength: int = Field(default=60, ge=40, le=100)
    surfaceAcknowledged: bool = False


class DesignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sourceRunId: str = Field(min_length=1, max_length=160)
    frameSeq: int = Field(ge=0)
    pocketId: int = Field(ge=0)
    workflow: Literal["small-molecule", "protein-binder"] = "small-molecule"
    options: DesignOptions = Field(default_factory=DesignOptions)


class DesignExportRequest(BaseModel):
    candidateId: str | None = Field(default=None, max_length=160)


class Atom(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str
    element: str
    residue: str
    resName: str
    resId: str
    chain: str
    insertionCode: str = ""
    modeled: bool = False


class Pocket(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: int
    center: list[float]
    volume: float
    residues: list[str]
    points: list[list[float]]
    radii: list[float]
    label: str
    detector: str
    frameSeq: int | None = None
    persistence: float | None = None
    deltaVolume: float | None = None
    preparationSensitive: bool = False
    events: list[Any] = Field(default_factory=list)


def validate_coordinates(xyz: Any, atom_count: int) -> None:
    """Reject wrong atom order shape, units ambiguity, NaN and truncated chunks."""
    import numpy as np

    values = np.asarray(xyz, dtype=np.float32)
    if values.shape != (atom_count, 3) or not np.isfinite(values).all():
        raise ValueError("Coordinates must be finite [atomCount, 3] Ångströms")


def frame_identity(run_id: str, segment_id: str, seq: int) -> str:
    return f"{run_id}:{segment_id}:{seq}"
