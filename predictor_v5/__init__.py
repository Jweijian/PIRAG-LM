"""Predictor V5 package."""

__all__ = [
    "ChemicalSimilaritySearcher",
    "MACESimilaritySearcher",
    "run_one",
]


def __getattr__(name):
    if name == "ChemicalSimilaritySearcher":
        from .chemical_similarity import ChemicalSimilaritySearcher

        return ChemicalSimilaritySearcher
    if name == "MACESimilaritySearcher":
        from .mace_similarity_search import MACESimilaritySearcher

        return MACESimilaritySearcher
    if name == "run_one":
        from .similarity_pipeline import run_one

        return run_one
    raise AttributeError(f"module 'predictor_v5' has no attribute {name!r}")
