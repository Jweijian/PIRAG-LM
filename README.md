# Predictor V5

Predictor V5 is a PIRAG-style retrieval package for materials synthesis prediction.
It generates three groups of evidence for a target CIF:

- `CS_topN.md`: chemical/composition similarity
- `SS_topN.md`: MACE structural similarity
- `TS_topN.md`: thermodynamic/fused-space similarity
- `target.md`: robocrys target-structure description

These files are intended to be used as RAG context for the synthesis assessment prompts and notebooks.

## Layout

```text
predictor_v5/
  chemical_similarity.py      # composition encoder and chemical top-N search
  mace_similarity_search.py   # reusable MACE fused-feature searcher
  similarity_pipeline.py      # main CS/SS/TS report pipeline
  plot_data.py                # paper heatmap data export
  cli.py                      # command-line entrypoint
model/
  all_merged_slimmed.json
  all_merged_with_mp_data_and_features_filtered.json
  mp_representation_102.npz
  mp_representation_210.npz
  mp_transformers_102.joblib
  mp_transformers_210.joblib
```

Root-level `chemical_similarity.py`, `mace_similarity_search.py`, `run_similarity_topn.py`, and
`export_similarity_plot_data.py` are compatibility wrappers for older notebooks.

## Usage

Set the MACE model path if it is not at `E:\Model\mace-mpa-0-medium.model`:

```powershell
$env:MACE_MODEL = "E:\Model\mace-mpa-0-medium.model"
```

Run one target:

```powershell
python -m predictor_v5 similarity --cif "path\to\target.cif" --ehull 0.05 --top-n 5
```

Or use the compatibility script:

```powershell
python run_similarity_topn.py --cif "path\to\target.cif" --ehull 0.05 --top-n 5
```

The default output directory is:

```text
batch_similarity_reports/<target-cif-stem>/
```

## Installable Mode

From this folder:

```powershell
python -m pip install -r requirements.txt
pip install -e .
predictor-v5 similarity --cif "path\to\target.cif" --ehull 0.05 --top-n 5
```

## Runnable notebooks

The included examples use `examples/similarity_input/TiO2.cif`:

```powershell
conda activate base
python -m nbconvert --to notebook --execute --inplace run_predictor_v5.ipynb --ExecutePreprocessor.timeout=600
python -m nbconvert --to notebook --execute --inplace batch_run_similarity_from_csv.ipynb --ExecutePreprocessor.timeout=600
```

Before running the synthesis-prediction notebook, provide the API key through
an environment variable rather than storing it in the notebook:

```powershell
$env:DEEPSEEK_API_KEY = "your-key"
python -m nbconvert --to notebook --execute --inplace batch_synthesis_prediction.ipynb --ExecutePreprocessor.timeout=600
```

Set `OVERWRITE_EXISTING = True` in the synthesis notebook to regenerate an
existing `synthesis_assessment_1st.md`.

## Notes

- CUDA is used when available; otherwise the pipeline falls back to CPU.
- The package expects the `model/` directory to stay at the project root.
- The example notebooks use `model/mace-mpa-0-medium.model`.
- `mace-torch==0.3.16` requires `e3nn==0.4.4`; the requirement is pinned for
  compatibility with the bundled MACE model.
