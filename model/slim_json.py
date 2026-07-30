import json

KEEP = {"material_id", "formula", "synthesis_method", "confidence", "precursors",
        "conditions", "equipment", "evidence_snippet",
        "E_hull", "Band_Gap", "E_above_ground_state"}

with open("all_merged_with_mp_data_and_features_filtered.json", encoding="utf-8") as f:
    data = json.load(f)

slimmed = [{k: v for k, v in entry.items() if k in KEEP} for entry in data]

with open("all_merged_slimmed.json", "w", encoding="utf-8") as f:
    json.dump(slimmed, f, ensure_ascii=False, indent=2)

print(f"Done: {len(slimmed)} entries -> all_merged_slimmed.json")
