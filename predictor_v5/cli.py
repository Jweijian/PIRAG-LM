import argparse
import os
from pathlib import Path


def build_parser():
    parser = argparse.ArgumentParser(
        prog="predictor-v5",
        description="Generate PIRAG similarity evidence for synthesis prediction.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    similarity = subparsers.add_parser(
        "similarity",
        help="Generate target.md, CS_topN.md, SS_topN.md, and TS_topN.md for one CIF.",
    )
    similarity.add_argument("--cif", required=True, help="Path to the query CIF file.")
    similarity.add_argument("--ehull", required=True, type=float, help="Query E_hull in eV/atom.")
    similarity.add_argument("--top-n", type=int, default=5, help="Number of neighbors per space.")
    similarity.add_argument(
        "--output-root",
        default=None,
        help="Output root directory. Defaults to batch_similarity_reports under the project.",
    )
    similarity.add_argument(
        "--mace-model",
        default=None,
        help="Path to mace-mpa-0-medium.model. Overrides the MACE_MODEL environment variable.",
    )

    subparsers.add_parser(
        "plot-data",
        help="Export saved data for the three-space heatmap figure using plot_data.py settings.",
    )

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if getattr(args, "mace_model", None):
        os.environ["MACE_MODEL"] = str(Path(args.mace_model))

    if args.command == "similarity":
        from .similarity_pipeline import run_one

        out_dir = run_one(
            args.cif,
            args.ehull,
            args.top_n,
            output_root=args.output_root,
            mace_model=args.mace_model,
        )
        print(f"Done. Output directory: {out_dir}")
        return 0

    if args.command == "plot-data":
        from . import plot_data

        plot_data.main()
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
