import json
import warnings
from pathlib import Path
import numpy as np
from pymatgen.core import Structure, Composition, Element
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler
from sklearn.metrics.pairwise import cosine_similarity

warnings.filterwarnings('ignore')

# ---------- 元素特征 ----------
# 布尔特征的索引，后续计算 std 时排除
_BOOL_FEAT_INDICES = [11, 12, 13]

def _safe(x):
    """None → NaN，便于后续 impute。"""
    return np.nan if x is None else float(x)

def element_physical_features(elem: Element) -> np.ndarray:
    """单个元素 → 14 维物理特征向量。"""
    common_ox = elem.common_oxidation_states or ()
    if len(common_ox) == 0:
        common_ox = (0.0,)

    # 优先用 atomic_radius_calculated，兼容新版 pymatgen
    radius = getattr(elem, 'atomic_radius_calculated', None) or elem.atomic_radius

    is_metal = float(elem.is_metal)
    is_metalloid = float(elem.is_metalloid)
    is_nonmetal = float(not elem.is_metal and not elem.is_metalloid)

    feats = np.array([
        _safe(elem.Z),                                      # 0  原子序数
        _safe(elem.X),                                      # 1  电负性
        _safe(elem.atomic_mass),                            # 2  原子质量
        _safe(elem.row),                                    # 3  周期
        _safe(elem.group),                                  # 4  族 (f-区可能 None)
        _safe(radius),                                      # 5  原子半径
        _safe(elem.average_ionic_radius),                   # 6  平均离子半径
        _safe(elem.mendeleev_no),                           # 7  门捷列夫序数
        float(len(common_ox)),                              # 8  常见氧化态个数
        float(np.mean(np.abs(common_ox))),                  # 9  氧化态绝对值均值
        float(np.max(np.abs(common_ox))),                   # 10 氧化态绝对值最大值
        is_metal,                                            # 11 是否金属
        is_metalloid,                                        # 12 是否类金属
        is_nonmetal,                                         # 13 是否非金属
    ], dtype=float)
    return feats

# ---------- 组分编码器 ----------
class ChemicalSimilarityEncoder:
    """
    将化学式编码为物理化学向量，计算 cosine similarity。
    fit() 时缓存语料库向量以便后续最近邻查询。
    """
    def __init__(self):
        self.imputer = SimpleImputer(strategy='median')
        self.scaler = StandardScaler()
        self.is_fitted = False
        self.feature_dim = None
        # 缓存
        self.corpus_formulas = None
        self.corpus_vectors = None

    # ----- 内部 -----
    def _composition_raw_vector(self, formula: str) -> np.ndarray:
        comp = Composition(formula)
        el_amt = comp.get_el_amt_dict()
        elems = list(el_amt.keys())
        fracs = np.array(list(el_amt.values()), dtype=float)
        fracs /= fracs.sum()

        # 一次性构建 Element 对象并取特征
        elem_objs = {el: Element(el) for el in elems}
        elem_feats = np.array(
            [element_physical_features(elem_objs[el]) for el in elems], dtype=float
        )

        # 计量加权均值
        mean_feat = np.sum(elem_feats * fracs[:, None], axis=0)

        # 计量加权标准差 —— 排除布尔特征列
        continuous_mask = np.ones(elem_feats.shape[1], dtype=bool)
        continuous_mask[_BOOL_FEAT_INDICES] = False
        elem_cont = elem_feats[:, continuous_mask]
        mean_cont = mean_feat[continuous_mask]
        var_cont = np.sum(((elem_cont - mean_cont) ** 2) * fracs[:, None], axis=0)
        std_cont = np.sqrt(var_cont)

        # 组成统计量
        n_elements = len(elems)
        entropy = -np.sum(fracs * np.log(fracs + 1e-12))
        max_frac = np.max(fracs)
        min_frac = np.min(fracs)
        frac_range = max_frac - min_frac
        frac_l2 = np.sum(fracs ** 2)

        raw_vec = np.concatenate([
            mean_feat,          # 14 维
            std_cont,           # 11 维 (排除了 3 个布尔列)
            np.array([
                n_elements,
                entropy,
                max_frac,
                min_frac,
                frac_range,
                frac_l2,
            ], dtype=float),    # 6 维
        ])
        return raw_vec          # 共 31 维

    # ----- 公开 API -----
    def fit(self, formulas):
        """用化学式集合 fit imputer & scaler，并缓存编码矩阵。"""
        formulas = list(formulas)
        X = np.array([self._composition_raw_vector(f) for f in formulas], dtype=float)
        X = self.imputer.fit_transform(X)
        X = self.scaler.fit_transform(X)
        self.feature_dim = X.shape[1]
        self.is_fitted = True
        self.corpus_formulas = formulas
        self.corpus_vectors = X
        return self

    def encode(self, formula: str) -> np.ndarray:
        """单个化学式 → 标准化向量。"""
        if not self.is_fitted:
            raise RuntimeError('Encoder not fitted.')
        x = self._composition_raw_vector(formula).reshape(1, -1)
        x = self.imputer.transform(x)
        x = self.scaler.transform(x)
        return x.flatten()

    def top_k_similar(self, formula: str, k: int = 10):
        """在语料库中找 top-k 化学相似材料。返回 (indices, similarities)。"""
        z = self.encode(formula).reshape(1, -1)
        sims = cosine_similarity(z, self.corpus_vectors).flatten()
        top_idx = np.argsort(-sims)[:k]
        return top_idx, sims[top_idx]


class ChemicalSimilaritySearcher:
    """
    提供一个开箱即用的相似材料检索工具类。
    
    使用方法:
        searcher = ChemicalSimilaritySearcher(db_json_path)
        top_k_results = searcher.search_similar_by_formula("BaF2", top_n=5)
        top_k_results_from_cif = searcher.search_similar_by_cif("path/to/file.cif", top_n=5)
    """
    
    def __init__(self, db_json_path: str):
        """
        初始化搜索器并加载数据库建立特征空间
        
        Args:
            db_json_path: JSON 数据库文件的路径
        """
        self.db_path = Path(db_json_path)
        self.db_records = []
        self.encoder = ChemicalSimilarityEncoder()
        
        self._load_database_and_fit()
        
    def _load_database_and_fit(self):
        """内部方法：加载数据库并训练编码器"""
        if not self.db_path.exists():
            raise FileNotFoundError(f"Database file not found: {self.db_path}")
            
        with open(self.db_path, 'r', encoding='utf-8') as f:
            raw_records = json.load(f)
            
        # 过滤出有实际合成方法的记录
        self.db_records = [
            r for r in raw_records 
            if r.get('synthesis_method') and r.get('synthesis_method') != 'Other'
        ]
        
        db_formulas = [rec['formula'] for rec in self.db_records]
        
        # 训练编码器
        self.encoder.fit(db_formulas)
        
    def search_similar_by_formula(self, formula: str, top_n: int = 10) -> list:
        """
        给定一个化学式，返回最相似的 N 个材料记录。
        
        Args:
            formula: 目标化学式 (例如 "BaF2")
            top_n: 返回结果数量，默认 10
            
        Returns:
            list: 包含相似度分数及原数据库记录的字典列表
        """
        # 使用 pymatgen 规范化化学式
        try:
            comp = Composition(formula)
            reduced_formula = comp.reduced_formula
        except Exception as e:
            raise ValueError(f"Invalid chemical formula '{formula}': {e}")
            
        idx, sims = self.encoder.top_k_similar(reduced_formula, k=top_n)
        
        results = []
        for rank, (i, s) in enumerate(zip(idx, sims), start=1):
            rec = self.db_records[i]
            # 复制原记录，并加上排名和相似度
            result_item = rec.copy()
            result_item['_rank'] = rank
            result_item['_cosine_sim'] = float(s)
            results.append(result_item)
            
        return results

    def search_similar_by_cif(self, cif_path: str, top_n: int = 10) -> list:
        """
        给定一个 CIF 文件，提取其化学式并返回最相似的 N 个材料记录。
        
        Args:
            cif_path: CIF 文件路径
            top_n: 返回结果数量，默认 10
            
        Returns:
            list: 包含相似度分数及原数据库记录的字典列表
        """
        struct = Structure.from_file(cif_path)
        formula = struct.composition.reduced_formula
        return self.search_similar_by_formula(formula, top_n)

if __name__ == "__main__":
    # 简单的测试代码
    db_path = Path(__file__).resolve().parent / "model" / "all_merged_with_mp_data_and_features_filtered.json"
    
    print("正在初始化搜索器...")
    searcher = ChemicalSimilaritySearcher(db_path)
    
    target = "BaF2"
    print(f"\n搜索与 {target} 最相似的 3 个材料:")
    results = searcher.search_similar_by_formula(target, top_n=3)
    
    for res in results:
        print(f"[{res['_rank']}] ID: {res['material_id']}, Formula: {res['formula']}, Sim: {res['_cosine_sim']:.4f}, Method: {res.get('synthesis_method', 'N/A')}")
