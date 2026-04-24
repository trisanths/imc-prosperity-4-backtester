import importlib
import sys
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from prosperity4bt.batch.discovery import AlgoSpec
from prosperity4bt.file_reader import FileSystemReader, PackageResourcesReader
from prosperity4bt.models import BacktestResult, TradeMatchingMode
from prosperity4bt.runner import run_backtest


@dataclass
class Task:
    algo_spec: AlgoSpec
    round_num: int
    day_num: int
    match_trades: TradeMatchingMode
    data_root: Optional[Path]


@dataclass
class WorkerResult:
    algo_spec: AlgoSpec
    round_num: int
    day_num: int
    result: Optional[BacktestResult]
    error: Optional[str]
    duration_s: float


def run_one(task: Task) -> WorkerResult:
    start = time.monotonic()
    try:
        import prosperity4bt
        package_dir = str(Path(prosperity4bt.__file__).parent)
        algo_dir = str(task.algo_spec.path.parent)
        for p in (algo_dir, package_dir):
            if p not in sys.path:
                sys.path.insert(0, p)

        module = importlib.import_module(task.algo_spec.path.stem)
        if not hasattr(module, "Trader"):
            raise AttributeError(f"{task.algo_spec.path.name} does not expose a Trader class.")

        file_reader = FileSystemReader(task.data_root) if task.data_root is not None else PackageResourcesReader()
        result = run_backtest(
            module.Trader(),
            file_reader,
            task.round_num,
            task.day_num,
            False,
            task.match_trades,
            True,
            False,
        )
        return WorkerResult(
            algo_spec=task.algo_spec,
            round_num=task.round_num,
            day_num=task.day_num,
            result=result,
            error=None,
            duration_s=time.monotonic() - start,
        )
    except Exception:
        return WorkerResult(
            algo_spec=task.algo_spec,
            round_num=task.round_num,
            day_num=task.day_num,
            result=None,
            error=traceback.format_exc(),
            duration_s=time.monotonic() - start,
        )
