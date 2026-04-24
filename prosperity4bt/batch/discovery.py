import hashlib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AlgoSpec:
    name: str
    path: Path
    content_hash: str


def _spec_for(path: Path) -> AlgoSpec:
    content = path.read_bytes()
    return AlgoSpec(
        name=path.stem,
        path=path.resolve(),
        content_hash=hashlib.sha1(content).hexdigest(),
    )


def discover_algos(paths: list[Path]) -> list[AlgoSpec]:
    if not paths:
        raise ValueError("Provide at least one algorithm file or directory.")

    specs: list[AlgoSpec] = []
    by_name: dict[str, AlgoSpec] = {}

    for entry in paths:
        if entry.is_dir():
            py_files = sorted(entry.glob("*.py"))
            if not py_files:
                raise ValueError(f"No .py files found in {entry}.")
            iter_paths = py_files
        elif entry.is_file():
            if entry.suffix != ".py":
                raise ValueError(f"{entry} is not a Python file.")
            iter_paths = [entry]
        else:
            raise ValueError(f"{entry} is not a file or directory.")

        for p in iter_paths:
            spec = _spec_for(p)
            existing = by_name.get(spec.name)
            if existing is not None:
                raise ValueError(
                    f"duplicate algo name '{spec.name}' \u2014 {existing.path} and {spec.path}"
                )
            by_name[spec.name] = spec
            specs.append(spec)

    return specs
