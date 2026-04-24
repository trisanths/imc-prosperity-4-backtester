import hashlib
import importlib.util
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from prosperity4bt.batch.db import ensure_schema
from prosperity4bt.batch.discovery import AlgoSpec
from prosperity4bt.batch.runner import BatchSummary, parse_days, resolve_file_reader, run_batch
from prosperity4bt.models import TradeMatchingMode
from prosperity4bt.output import final_total_pnl, pnl_points


@dataclass
class UploadedAlgorithm:
    name: str
    content: bytes


@dataclass
class RunSummary:
    run_id: int
    ok_count: int
    error_count: int


def run_uploaded_algorithms(
    db_path: Path,
    uploads: list[UploadedAlgorithm],
    days_spec: str,
    label: Optional[str],
    match_trades: TradeMatchingMode,
    merge_pnl: bool,
    data_root: Optional[Path] = None,
) -> RunSummary:
    if not uploads:
        raise ValueError("Upload at least one `.py` file.")

    algo_names = [Path(u.name).stem for u in uploads]
    duplicates = sorted({n for n in algo_names if algo_names.count(n) > 1})
    if duplicates:
        raise ValueError(f"Duplicate algorithm name: {duplicates[0]}.")

    file_reader = resolve_file_reader(data_root)
    parsed_days = parse_days(file_reader, days_spec.split())

    staging = Path.cwd() / "backtests" / "uploads" / f"ui_{int(time.time() * 1000)}"
    staging.mkdir(parents=True, exist_ok=True)

    specs: list[AlgoSpec] = []
    for upload in uploads:
        filename = Path(upload.name).name
        if not filename.endswith(".py"):
            raise ValueError(f"{filename} is not a Python file.")
        path = staging / filename
        path.write_bytes(upload.content)
        specs.append(
            AlgoSpec(
                name=path.stem,
                path=path.resolve(),
                content_hash=hashlib.sha1(upload.content).hexdigest(),
            )
        )

    summary: BatchSummary = run_batch(
        db_path=db_path,
        specs=specs,
        days_spec=days_spec,
        parsed_days=parsed_days,
        workers=1,
        label=label,
        match_trades=match_trades,
        data_root=data_root,
        merge_pnl=merge_pnl,
        backtests_dir=Path.cwd() / "backtests",
    )
    return RunSummary(run_id=summary.run_id, ok_count=summary.n_ok, error_count=summary.n_error)


def _load_algorithm_module(algo_path: Path) -> Any:
    module_hash = hashlib.sha1(str(algo_path).encode("utf-8")).hexdigest()[:12]
    module_name = f"_prosperity4bt_ui_{algo_path.stem}_{module_hash}"
    spec = importlib.util.spec_from_file_location(module_name, algo_path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Could not import {algo_path.name}.")

    module = importlib.util.module_from_spec(spec)
    sys.modules.pop(module_name, None)
    sys.modules[module_name] = module
    algo_dir = str(algo_path.parent)
    package_dir = str(Path(__file__).parents[1])
    added_paths = []
    for path in [algo_dir, package_dir]:
        if path not in sys.path:
            sys.path.insert(0, path)
            added_paths.append(path)
    try:
        spec.loader.exec_module(module)
    finally:
        for path in added_paths:
            sys.path.remove(path)
    return module


__all__ = [
    "RunSummary",
    "UploadedAlgorithm",
    "_load_algorithm_module",
    "ensure_schema",
    "final_total_pnl",
    "pnl_points",
    "run_uploaded_algorithms",
]
