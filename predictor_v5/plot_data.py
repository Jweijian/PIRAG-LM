import json
import os
import warnings
from pathlib import Path

import joblib
import numpy as np
from mace.calculators import MACECalculator
from pymatgen.core import Composition, Structure
from pymatgen.io.ase import AseAtomsAdaptor
from scipy.spatial.distance import cdist
from sklearn.decomposition import PCA
from sklearn.metrics.pairwise import cosine_similarity

from .chemical_similarity import ChemicalSimilaritySearcher


warnings.filterwarnings("ignore")


BASE_DIR = Path(__file__).resolve().parents[1]
MODEL_DIR = BASE_DIR / "model"
QUERY_CIF = Path(r"C:\Users\Administrator\Desktop\MgIrH-1-Mg2IrH6-Fm-3m.cif")
QUERY_EHULL = 0.05
TOP_K = 8
DEVICE = "cuda"
CHEM_PROJECTION = "umap"  # "umap" / "pca"
JSON_DB = MODEL_DIR / "all_merged_slimmed.json"
NPZ_102 = MODEL_DIR / "mp_representation_102.npz"
NPZ_210 = MODEL_DIR / "mp_representation_210.npz"
JOBLIB_102 = MODEL_DIR / "mp_transformers_102.joblib"
JOBLIB_210 = MODEL_DIR / "mp_transformers_210.joblib"
MACE_MODEL = Path(os.environ.get("MACE_MODEL", r"E:\Model\mace-mpa-0-medium.model"))
OUTPUT_DIR = BASE_DIR / "paper_similarity_figures_data"
OUTPUT_NPZ = OUTPUT_DIR / "three_space_heatmaps_data.npz"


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


def validate_required_files():
    required = [JSON_DB, NPZ_102, NPZ_210, JOBLIB_102, JOBLIB_210, MACE_MODEL, QUERY_CIF]
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise FileNotFoundError("Missing required file(s):\n" + "\n".join(missing))


def encode_ehull(e):
    return np.array(
        [[e, np.log1p(e * 100), np.exp(-e / 0.025), 1.0 if e < 0.001 else 0.0, 1.0 if e < 0.050 else 0.0]],
        dtype=float,
    )


def transform_similarity_for_heatmap(values, eps=1e-6):
    values = np.asarray(values, dtype=float)
    transformed = -np.log10(np.clip(1.0 - values, eps, None))
    vmin = float(np.nanpercentile(transformed, 5))
    vmax = float(np.nanpercentile(transformed, 99.5))
    return transformed, vmin, vmax


def project_chemical_space(X, method="umap", random_state=42):
    method = method.lower()
    if method == "umap":
        try:
            import umap

            reducer = umap.UMAP(n_components=2, random_state=random_state)
        except Exception:
            print("umap-learn not available, fallback to PCA.")
            reducer = PCA(n_components=2, random_state=random_state)
    else:
        reducer = PCA(n_components=2, random_state=random_state)
    emb = reducer.fit_transform(X)
    return reducer, emb


def extract_query_structure(cif_path: Path):
    struct = Structure.from_file(str(cif_path))
    struct.merge_sites(tol=0.1, mode="average")
    if not struct.is_ordered:
        raise ValueError(f"Disordered structure is not supported: {cif_path.name}")
    atoms = AseAtomsAdaptor.get_atoms(struct)
    formula = struct.composition.reduced_formula
    return struct, atoms, formula


def build_query_combined(calc, atoms, ehull, scaler_mace, scaler_ehull, weights):
    desc = calc.get_descriptors(atoms).mean(axis=0).reshape(1, -1)
    ehull_vec = encode_ehull(ehull)
    combined = np.concatenate(
        [
            scaler_mace.transform(desc) * weights[0],
            scaler_ehull.transform(ehull_vec) * weights[1],
        ],
        axis=1,
    )
    return combined


def get_coords_for_ids(target_ids, universe_ids, emb):
    index_map = {str(mid): idx for idx, mid in enumerate(universe_ids)}
    coords = []
    kept_ids = []
    for mid in map(str, target_ids):
        idx = index_map.get(mid)
        if idx is not None:
            coords.append(emb[idx])
            kept_ids.append(mid)
    if coords:
        return np.vstack(coords), np.array(kept_ids, dtype=str)
    return np.empty((0, 2), dtype=float), np.array([], dtype=str)


def collect_focus_points(query_xy, panel_group_dict):
    pts = [np.asarray(query_xy, dtype=float).reshape(1, 2)]
    for coords, _ids in panel_group_dict.values():
        if len(coords):
            pts.append(coords)
    return np.vstack(pts)


def main():
    validate_required_files()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    chem_searcher = ChemicalSimilaritySearcher(str(JSON_DB))
    chem_ids = np.array([r["material_id"] for r in chem_searcher.db_records], dtype=str)
    chem_X = chem_searcher.encoder.corpus_vectors
    chem_reducer, chem_emb = project_chemical_space(chem_X, method=CHEM_PROJECTION, random_state=42)

    npz_102 = np.load(NPZ_102, allow_pickle=True)
    npz_210 = np.load(NPZ_210, allow_pickle=True)
    tr_102 = joblib.load(JOBLIB_102)
    tr_210 = joblib.load(JOBLIB_210)

    ss_ids = npz_102["mp_ids"].astype(str)
    ss_X = npz_102["combined_features"]
    ss_emb = npz_102["umap_embedding"]

    ts_ids = npz_210["mp_ids"].astype(str)
    ts_X = npz_210["combined_features"]
    ts_emb = npz_210["umap_embedding"]
    ts_ehulls = np.asarray(npz_210["ehulls"], dtype=float)

    _query_struct, query_atoms, query_formula = extract_query_structure(QUERY_CIF)
    query_formula = Composition(query_formula).reduced_formula

    calc = MACECalculator(model_paths=str(MACE_MODEL), device=resolve_device(), default_dtype="float64")

    query_chem_vec = chem_searcher.encoder.encode(query_formula).reshape(1, -1)
    query_chem_emb = chem_reducer.transform(query_chem_vec)[0]
    chem_sims = cosine_similarity(query_chem_vec, chem_X).flatten()
    chem_top_idx = np.argsort(-chem_sims)[:TOP_K]
    chem_top_ids = chem_ids[chem_top_idx]
    chem_heat_values, chem_heat_vmin, chem_heat_vmax = transform_similarity_for_heatmap(chem_sims)

    query_ss = build_query_combined(
        calc, query_atoms, QUERY_EHULL, tr_102["scaler_mace"], tr_102["scaler_ehull"], tr_102["weights"]
    )
    query_ss_emb = tr_102["umap_reducer"].transform(query_ss)[0]
    ss_dists = cdist(query_ss, ss_X, metric="cosine").flatten()
    ss_sims = 1.0 - ss_dists
    ss_top_idx = np.argsort(ss_dists)[:TOP_K]
    ss_top_ids = ss_ids[ss_top_idx]

    query_ts = build_query_combined(
        calc, query_atoms, QUERY_EHULL, tr_210["scaler_mace"], tr_210["scaler_ehull"], tr_210["weights"]
    )
    query_ts_emb = tr_210["umap_reducer"].transform(query_ts)[0]
    ts_dists = cdist(query_ts, ts_X, metric="cosine").flatten()
    ts_sims = 1.0 - ts_dists
    ts_top_idx = np.argsort(ts_dists)[:TOP_K]
    ts_top_ids = ts_ids[ts_top_idx]

    panel_groups = {
        "chem": {
            "CS": get_coords_for_ids(chem_top_ids, chem_ids, chem_emb),
            "SS": get_coords_for_ids(ss_top_ids, chem_ids, chem_emb),
            "TS": get_coords_for_ids(ts_top_ids, chem_ids, chem_emb),
        },
        "ss": {
            "CS": get_coords_for_ids(chem_top_ids, ss_ids, ss_emb),
            "SS": get_coords_for_ids(ss_top_ids, ss_ids, ss_emb),
            "TS": get_coords_for_ids(ts_top_ids, ss_ids, ss_emb),
        },
        "ts": {
            "CS": get_coords_for_ids(chem_top_ids, ts_ids, ts_emb),
            "SS": get_coords_for_ids(ss_top_ids, ts_ids, ts_emb),
            "TS": get_coords_for_ids(ts_top_ids, ts_ids, ts_emb),
        },
    }

    chem_focus_points = collect_focus_points(query_chem_emb, panel_groups["chem"])
    ss_focus_points = collect_focus_points(query_ss_emb, panel_groups["ss"])
    ts_focus_points = collect_focus_points(query_ts_emb, panel_groups["ts"])

    group_colors = {
        "CS": "#32CD32",
        "SS": "#00BFFF",
        "TS": "#FF4D4F",
    }

    payload = {
        "query_formula": np.array(query_formula),
        "query_cif": np.array(str(QUERY_CIF)),
        "query_ehull": np.array(float(QUERY_EHULL)),
        "top_k": np.array(int(TOP_K)),
        "chem_emb": np.asarray(chem_emb, dtype=float),
        "chem_color_values": np.asarray(chem_heat_values, dtype=float),
        "chem_query_xy": np.asarray(query_chem_emb, dtype=float),
        "chem_focus_points": np.asarray(chem_focus_points, dtype=float),
        "chem_vmin": np.array(chem_heat_vmin),
        "chem_vmax": np.array(chem_heat_vmax),
        "ss_emb": np.asarray(ss_emb, dtype=float),
        "ss_color_values": np.asarray(ss_sims, dtype=float),
        "ss_query_xy": np.asarray(query_ss_emb, dtype=float),
        "ss_focus_points": np.asarray(ss_focus_points, dtype=float),
        "ss_vmin": np.array(float(np.nanpercentile(ss_sims, 2))),
        "ss_vmax": np.array(float(np.nanpercentile(ss_sims, 98))),
        "ts_emb": np.asarray(ts_emb, dtype=float),
        "ts_color_values": np.asarray(ts_ehulls, dtype=float),
        "ts_query_xy": np.asarray(query_ts_emb, dtype=float),
        "ts_focus_points": np.asarray(ts_focus_points, dtype=float),
        "ts_vmin": np.array(float(np.nanpercentile(ts_ehulls, 2))),
        "ts_vmax": np.array(float(np.nanpercentile(ts_ehulls, 98))),
        "group_names": np.array(["CS", "SS", "TS"], dtype=str),
        "group_colors": np.array([group_colors["CS"], group_colors["SS"], group_colors["TS"]], dtype=str),
    }

    for panel_name, panel_group_dict in panel_groups.items():
        for group_name, (coords, ids_arr) in panel_group_dict.items():
            payload[f"{panel_name}_{group_name}_coords"] = np.asarray(coords, dtype=float)
            payload[f"{panel_name}_{group_name}_ids"] = np.asarray(ids_arr, dtype=str)

    np.savez_compressed(OUTPUT_NPZ, **payload)
    print(f"Saved plot data to: {OUTPUT_NPZ}")


if __name__ == "__main__":
    main()
