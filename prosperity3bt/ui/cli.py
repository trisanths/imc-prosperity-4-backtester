import os
import subprocess
from pathlib import Path
from typing import Annotated

import typer
from typer import Option, Typer

app = Typer(context_settings={"help_option_names": ["--help", "-h"]})


@app.command()
def launch(
    db: Annotated[
        Path,
        Option(
            "--db",
            help="Path to the SQLite batch database.",
            dir_okay=False,
            resolve_path=False,
        ),
    ] = Path("backtests/runs.db"),
    port: Annotated[int, Option("--port", help="Port for the Streamlit server.")] = 8501,
) -> None:
    script_path = Path(__file__).with_name("app.py")
    env = os.environ.copy()
    env["PROSPERITY4BT_UI_DB"] = str(db)

    try:
        result = subprocess.run(
            ["streamlit", "run", str(script_path), "--server.port", str(port)],
            env=env,
            check=False,
        )
    except FileNotFoundError:
        typer.echo("Error: Streamlit is not installed. Run `uv sync` and try again.", err=True)
        raise typer.Exit(1) from None

    if result.returncode != 0:
        raise typer.Exit(result.returncode)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
