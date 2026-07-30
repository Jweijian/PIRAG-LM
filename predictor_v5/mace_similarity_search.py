import joblib
import os
import numpy as np
import pandas as pd
from pathlib import Path
from ase.io import read
from mace.calculators import MACECalculator
from sklearn.metrics.pairwise import cosine_similarity


BASE_DIR = Path(__file__).resolve().parents[1]
MODEL_DIR = BASE_DIR / "model"
DEFAULT_MACE_MODEL = Path(os.environ.get("MACE_MODEL", r"E:\Model\mace-mpa-0-medium.model"))


def resolve_device(preferred: str = "cuda") -> str:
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


class MACESimilaritySearcher:
    """
    加载已保存的 MACE 特征提取器、标准化器、UMAP 降维模型，
    对新输入的结构 (CIF) + E_hull 进行处理，并在数据库中搜索最相似的结构。
    """
    def __init__(self, 
                 model_path=DEFAULT_MACE_MODEL,
                 transformers_path=MODEL_DIR / "mp_transformers_210.joblib",
                 database_npz_path=MODEL_DIR / "mp_representation_210.npz",
                 csv_metadata_path=MODEL_DIR / "mp_with_representation_210.csv",
                 device: str = "cuda"):
        """
        初始化搜索器，加载所需的所有模型和数据。
        """
        self.device = resolve_device(device)
        self.model_path = Path(model_path)
        
        # 1. 加载 MACE 模型
        if not self.model_path.exists():
            raise FileNotFoundError(f"MACE model file not found: {self.model_path}")
        print(f"Loading MACE model from {self.model_path} on {self.device}...")
        self.calc = MACECalculator(
            model_paths=str(self.model_path),
            device=self.device,
            default_dtype="float64",
        )
        
        # 2. 加载变换器 (Scalers, UMAP reducer, weights)
        transformers_path = Path(transformers_path)
        print(f"Loading transformers from {transformers_path}...")
        if not transformers_path.exists():
            raise FileNotFoundError(f"Transformers file not found: {transformers_path}")
        
        transformers = joblib.load(transformers_path)
        self.scaler_mace = transformers["scaler_mace"]
        self.scaler_ehull = transformers["scaler_ehull"]
        self.umap_reducer = transformers["umap_reducer"]
        self.w_mace, self.w_ehull = transformers["weights"]
        
        # 3. 加载数据库特征 (供检索比对)
        database_npz_path = Path(database_npz_path)
        print(f"Loading database from {database_npz_path}...")
        if not database_npz_path.exists():
            raise FileNotFoundError(f"Database file not found: {database_npz_path}")
            
        db_data = np.load(database_npz_path, allow_pickle=True)
        self.db_mp_ids = db_data["mp_ids"]
        self.db_umap_embeddings = db_data["umap_embedding"]
        self.db_combined_features = db_data["combined_features"]
        
        # 4. 加载 CSV 元数据以获取材料名称 (Precursors (前驱体) / Description) 和 E_hull
        csv_metadata_path = Path(csv_metadata_path)
        print(f"Loading metadata from {csv_metadata_path}...")
        if not csv_metadata_path.exists():
            raise FileNotFoundError(f"CSV Metadata file not found: {csv_metadata_path}")
            
        self.df_meta = pd.read_csv(csv_metadata_path)
        # 创建一个快速查找字典 mp_id -> metadata
        self.meta_dict = self.df_meta.set_index('mp_id').to_dict('index')
        
        print(f"Initialization complete. Database contains {len(self.db_mp_ids)} structures.")

    def _encode_ehull(self, ehull_value: float) -> np.ndarray:
        """
        将 E_hull 值编码为与训练时一致的向量
        """
        return np.array([
            ehull_value,
            np.log1p(ehull_value * 100),
            np.exp(-ehull_value / 0.025),
            1.0 if ehull_value < 0.001 else 0.0,
            1.0 if ehull_value < 0.050 else 0.0,
        ])

    def extract_features(self, cif_path: str, ehull_value: float):
        """
        对单个结构提取 MACE 特征并与 E_hull 融合，最后进行 UMAP 降维投影。
        返回：
            combined_feature: (1, D) 融合后的高维特征
            umap_embedding: (1, 2) 降维后的 2D 特征
        """
        # 1. 提取 MACE 描述符
        atoms = read(str(cif_path))
        desc = self.calc.get_descriptors(atoms)  # (n_atoms, feat_dim)
        mace_feat = desc.mean(axis=0).reshape(1, -1)  # mean pooling -> (1, 256)
        
        # 2. 提取并编码 E_hull 特征
        ehull_feat = self._encode_ehull(ehull_value).reshape(1, -1)  # (1, 5)
        
        # 3. 标准化
        mace_scaled = self.scaler_mace.transform(mace_feat)
        ehull_scaled = self.scaler_ehull.transform(ehull_feat)
        
        # 4. 融合 (乘以权重)
        combined = np.concatenate([
            mace_scaled * self.w_mace,
            ehull_scaled * self.w_ehull,
        ], axis=1)  # (1, 261)
        
        # 5. UMAP 投影
        umap_emb = self.umap_reducer.transform(combined)  # (1, 2)
        
        return combined, umap_emb

    def search_similar(self, cif_path: str, ehull_value: float, top_n: int = 10, use_umap: bool = True):
        """
        搜索与目标结构最相似的 Top N 个材料。
        
        Args:
            cif_path: 新结构的 CIF 文件路径
            ehull_value: 该结构的 E_hull 值
            top_n: 返回的最相似结构数量
            use_umap: 是否在 2D UMAP 空间中计算距离。默认 False（在高维 combined 特征空间中计算余弦相似度，通常更准确）。
        """
        # 提取新结构的特征
        query_combined, query_umap = self.extract_features(cif_path, ehull_value)
        
        if use_umap:
            # 在 2D UMAP 空间中计算欧氏距离
            # (通常用于在可视化图中寻找邻居)
            diff = self.db_umap_embeddings - query_umap
            distances = np.linalg.norm(diff, axis=1)
            # 距离越小越相似，取前 N 个
            top_indices = np.argsort(distances)[:top_n]
            scores = distances[top_indices]
            score_name = "UMAP L2 Distance (lower is better)"
        else:
            # 在融合后的高维空间计算余弦相似度
            # (更贴近真实的物理特征距离)
            sims = cosine_similarity(query_combined, self.db_combined_features)[0]
            # 相似度越大越相似，取前 N 个（降序）
            top_indices = np.argsort(sims)[::-1][:top_n]
            scores = sims[top_indices]
            score_name = "Cosine Similarity (higher is better)"
            
        results = []
        for rank, idx in enumerate(top_indices):
            mp_id = self.db_mp_ids[idx]
            
            # 从 metadata 字典中获取额外信息，处理可能不在 CSV 中的情况
            meta = self.meta_dict.get(mp_id, {})
            
            # 获取材料名字，优先尝试 "Description (描述)"，如果为空则尝试获取前驱体或给一个默认值
            material_name = meta.get("Description (描述)", "Unknown")
            if pd.isna(material_name):
                material_name = meta.get("Precursors (前驱体)", "Unknown")
            
            db_ehull = meta.get("ehull", "Unknown")
            
            results.append({
                "rank": rank + 1,
                "mp_id": mp_id,
                "material_name": material_name,
                "ehull": db_ehull,
                "score": scores[rank],
                "score_type": score_name,
                "umap_coord": self.db_umap_embeddings[idx]
            })
            
        return results, query_umap[0]
