import json
import os
import re
from pathlib import Path

import numpy as np
from pymatgen.core import Structure
from pymatgen.io.ase import AseAtomsAdaptor
from scipy.spatial.distance import cdist
from sklearn.preprocessing import RobustScaler

from .chemical_similarity import ChemicalSimilaritySearcher

# ===== 固定路径（不需要每次传）=====
BASE_DIR = Path(__file__).resolve().parents[1]
JSON_DB = BASE_DIR / "model" / "all_merged_slimmed.json"
NPZ_102 = BASE_DIR / "model" / "mp_representation_102.npz"
NPZ_210 = BASE_DIR / "model" / "mp_representation_210.npz"
MACE_MODEL = Path(os.environ.get("MACE_MODEL", r"E:\Model\mace-mpa-0-medium.model"))
DEVICE = "cuda"
OUTPUT_ROOT = BASE_DIR / "batch_similarity_reports"


def resolve_device(preferred: str = DEVICE) -> str:
    if preferred != "cuda":
        return preferred
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    print("CUDA is not available; using CPU.")
    return "cpu"


def validate_required_files(mace_model=MACE_MODEL):
    required = [JSON_DB, NPZ_102, NPZ_210, Path(mace_model)]
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise FileNotFoundError("Missing required file(s):\n" + "\n".join(missing))


def encode_ehull(e):
    e = np.atleast_1d(np.asarray(e, dtype=float))
    encoded = np.column_stack(
        [
            e,
            np.log1p(e * 100),
            np.exp(-e / 0.025),
            (e < 0.001).astype(float),
            (e < 0.050).astype(float),
        ]
    )
    return encoded.reshape(1, -1) if encoded.shape[0] == 1 else encoded


def build_meta_map(json_path: Path):
    with open(json_path, "r", encoding="utf-8") as f:
        records = json.load(f)
    return {r.get("material_id"): r for r in records if r.get("material_id")}


def _fit_weighted_feature_transform(descriptors, ehulls, combined_features):
    mace_scaler = RobustScaler().fit(descriptors)
    ehull_vectors = encode_ehull(ehulls)
    ehull_scaler = RobustScaler().fit(ehull_vectors)

    scaled_db = np.concatenate(
        [
            mace_scaler.transform(descriptors),
            ehull_scaler.transform(ehull_vectors),
        ],
        axis=1,
    )

    feature_weights = np.zeros(scaled_db.shape[1], dtype=float)
    for i in range(scaled_db.shape[1]):
        mask = np.abs(scaled_db[:, i]) > 1e-12
        if np.any(mask):
            feature_weights[i] = np.median(combined_features[mask, i] / scaled_db[mask, i])

    return mace_scaler, ehull_scaler, feature_weights


def search_mace_topn(atoms, ehull, top_n, npz_path: Path, calc):
    data = np.load(npz_path, allow_pickle=True)
    mp_ids = data["mp_ids"]
    combined_db = data["combined_features"]
    mace_scaler, ehull_scaler, feature_weights = _fit_weighted_feature_transform(
        data["descriptors"],
        data["ehulls"],
        combined_db,
    )

    desc = calc.get_descriptors(atoms).mean(axis=0).reshape(1, -1)
    evec = encode_ehull(ehull)
    new_combined = np.concatenate(
        [
            mace_scaler.transform(desc),
            ehull_scaler.transform(evec),
        ],
        axis=1,
    ) * feature_weights

    dists = cdist(new_combined, combined_db, metric="cosine").flatten()
    idxs = np.argsort(dists)[:top_n]

    out = []
    for rank, idx in enumerate(idxs, 1):
        out.append(
            {
                "rank": rank,
                "material_id": str(mp_ids[idx]),
                "distance": float(dists[idx]),
                "similarity": float(1 - dists[idx]),
            }
        )
    return out


def dump_records_to_markdown(output_path: Path, title: str, records: list):
    lines = [f"# {title}", ""]
    for i, rec in enumerate(records, 1):
        lines.append(f"## {i}")
        lines.append("```json")
        lines.append(json.dumps(rec, ensure_ascii=False, indent=2))
        lines.append("```")
        lines.append("")
    output_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote: {output_path}")


def sanitize_folder_name(name: str) -> str:
    # Windows 非法文件名字符替换
    return re.sub(r'[<>:"/\\|?*]+', "_", name).strip(" .")


def run_one(query_cif: str, query_ehull: float, top_n: int, output_root=None, mace_model=None, device=None):
    mace_model = Path(mace_model) if mace_model is not None else MACE_MODEL
    device = device or DEVICE
    validate_required_files(mace_model)
    query_cif_path = Path(query_cif)
    if not query_cif_path.exists():
        raise FileNotFoundError(f"CIF 不存在: {query_cif_path}")

    struct = Structure.from_file(str(query_cif_path))
    struct.merge_sites(tol=0.1, mode="average")
    if not struct.is_ordered:
        raise ValueError(f"无序结构，已跳过: {query_cif_path.name}")

    # Parse CIF with pymatgen first, then convert to ASE Atoms.
    # This avoids ASE CIF reader failures on some non-standard space-group labels.
    atoms = AseAtomsAdaptor.get_atoms(struct)
    formula = struct.composition.reduced_formula
    base_output_root = Path(output_root) if output_root is not None else OUTPUT_ROOT
    material_folder = base_output_root / sanitize_folder_name(query_cif_path.stem)
    material_folder.mkdir(parents=True, exist_ok=True)

    meta_map = build_meta_map(JSON_DB)

    # 1) 化学相似性
    chem_searcher = ChemicalSimilaritySearcher(str(JSON_DB))
    chem_results = chem_searcher.search_similar_by_cif(str(query_cif_path), top_n=top_n)
    chem_records = []
    for r in chem_results:
        mpid = r.get("material_id")
        rec = dict(meta_map.get(mpid, {}))
        rec["_rank"] = int(r.get("_rank", 0))
        rec["_chemical_similarity"] = float(r.get("_cosine_sim", 0.0))
        chem_records.append(rec)

    # 2) 结构相似性（102）
    from mace.calculators import MACECalculator

    calc = MACECalculator(model_paths=str(mace_model), device=resolve_device(device), default_dtype="float64")
    struct_102_results = search_mace_topn(atoms, query_ehull, top_n, NPZ_102, calc)
    struct_records = []
    for r in struct_102_results:
        mpid = r["material_id"]
        rec = dict(meta_map.get(mpid, {}))
        rec["_rank"] = int(r["rank"])
        rec["_structural_similarity_102"] = float(r["similarity"])
        rec["_structural_distance_102"] = float(r["distance"])
        struct_records.append(rec)

    # 3) 热力学相似性（210）
    thermo_210_results = search_mace_topn(atoms, query_ehull, top_n, NPZ_210, calc)
    thermo_records = []
    for r in thermo_210_results:
        mpid = r["material_id"]
        rec = dict(meta_map.get(mpid, {}))
        rec["_rank"] = int(r["rank"])
        rec["_thermo_similarity_210"] = float(r["similarity"])
        rec["_thermo_distance_210"] = float(r["distance"])
        thermo_records.append(rec)

    # 输出到"材料名文件夹"
    dump_records_to_markdown(material_folder / "CS_topN.md", "Chemical similarity", chem_records)
    dump_records_to_markdown(material_folder / "SS_topN.md", "MACE similarity (102)", struct_records)
    dump_records_to_markdown(material_folder / "TS_topN.md", "Thermodynamic similarity (210)", thermo_records)

    # target.md
    struct = Structure.from_file(str(query_cif_path), primitive=False)
    struct.merge_sites(tol=0.1, mode="average")
    try:
        from robocrys import StructureCondenser, StructureDescriber

        condenser = StructureCondenser(symprec=0.1)
        describer = StructureDescriber()
        condensed = condenser.condense_structure(struct)
        description = describer.describe(condensed)
    except Exception as e:
        description = f"(robocrys failed: {e})"
    target_md_lines = [
        "# Target Structure",
        description,
        f"The Energy above hull of this materials is {query_ehull:.4f} eV/atom",
        ""
    ]
    target_md_path = material_folder / "target.md"
    target_md_path.write_text("\n".join(target_md_lines), encoding="utf-8")
    print(f"Wrote: {target_md_path}")

    return material_folder


if __name__ == "__main__":
    # 只改这3个参数
    QUERY_CIF = r"C:\Users\Administrator\Desktop\MgIrH-1-Mg2IrH6-Fm-3m.cif"
    QUERY_EHULL = 0.05
    TOP_N = 5

    out_dir = run_one(QUERY_CIF, QUERY_EHULL, TOP_N)
    print(f"完成，输出目录: {out_dir}")
