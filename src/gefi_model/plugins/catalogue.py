"""Public catalogue evidence, on one exact GeFi product commit."""

from __future__ import annotations

import argparse
from pathlib import Path

from gefi_model.adapters.repo.catalogue import TASKS, Catalogue
from gefi_model.adapters.repo.charts import ChartRepository
from gefi_model.adapters.repo.financial_impact import EvidenceImpact
from gefi_model.cli import emit
from gefi_model.config import Settings
from gefi_model.plugins import Command, Plugin
from gefi_model.plugins.repository import product


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", type=Path, help="local GeFi reference clone, read only")
    parser.add_argument("--sha", required=True, help="full product commit SHA")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("coverage", help="show coverage and blockers across all definitions")
    actions.add_parser("gaps", help="reconcile chart coverage with declaration ownership and evidence")
    impact = actions.add_parser("impact", help="find the models, versions and charts linked to exact product paths")
    impact.add_argument("--path", action="append", default=[], help="exact product-relative path, repeat for more")
    impact.add_argument("--previous", help="full product SHA for a two-snapshot comparison")
    model = actions.add_parser("model", help="show an exact model dossier")
    model.add_argument("selector")
    search = actions.add_parser("search", help="rank public model evidence")
    search.add_argument("question", nargs="?", default="")
    search.add_argument("--domain", help="words in the public family and wing")
    search.add_argument("--task", choices=TASKS)
    search.add_argument("--input-field", help="exact input field path")
    search.add_argument("--output-field", help="exact output field path")
    search.add_argument("--dependency", help="exact product-relative dependency path")
    search.add_argument("--limit", type=int, default=10)
    compare = actions.add_parser("compare", help="compare two dossiers and exact version contracts")
    compare.add_argument("left")
    compare.add_argument("right")
    compare.add_argument("--left-version", help="exact declaration key")
    compare.add_argument("--right-version", help="exact declaration key")


def _run(args: argparse.Namespace, settings: Settings) -> int:
    git = product(args, settings)
    if args.action in ("impact", "gaps"):
        repository = ChartRepository(git)
        previous = EvidenceImpact.open(repository, args.previous) if args.action == "impact" and args.previous else None
        impact = EvidenceImpact.open(repository, args.sha)
        if args.action == "gaps":
            emit(impact.gaps())
        elif previous is None:
            emit(impact.lookup(args.path))
        else:
            emit(impact.compare(previous, args.path))
        return 0
    index = Catalogue(git, args.sha)
    if args.action == "coverage":
        emit(index.report())
    elif args.action == "model":
        emit({"commit": index.commit, "model": index.model(args.selector)})
    elif args.action == "search":
        emit(
            {
                "commit": index.commit,
                "matches": index.search(
                    args.question,
                    domain=args.domain,
                    task=args.task,
                    input_field=args.input_field,
                    output_field=args.output_field,
                    dependency=args.dependency,
                    limit=args.limit,
                ),
            }
        )
    else:
        emit(index.compare(args.left, args.right, left_version=args.left_version, right_version=args.right_version))
    return 0


PLUGIN = Plugin(
    name="model-catalogue",
    owner="repository",
    commands=(Command("model-catalogue", "public model evidence, selection and comparison", _arguments, _run),),
)
