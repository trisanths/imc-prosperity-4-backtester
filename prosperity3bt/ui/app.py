import os
from pathlib import Path
from typing import Any, Optional

import pandas as pd
import streamlit as st

from prosperity3bt.models import TradeMatchingMode
from prosperity3bt.ui.data import load_algo_runs, load_log_text, load_pnl_series, load_runs
from prosperity3bt.ui.run import UploadedAlgorithm, run_uploaded_algorithms


def _selection_rows(event: Any) -> list[int]:
    if event is None:
        return []

    try:
        return list(event.selection.rows)
    except AttributeError:
        pass

    if isinstance(event, dict):
        return list(event.get("selection", {}).get("rows", []))

    return []


def _valid_selected_run_id(runs_df: pd.DataFrame) -> Optional[int]:
    selected_run_id = st.session_state.get("selected_run_id")
    if selected_run_id is None or runs_df.empty:
        return None

    run_ids = set(runs_df["id"].astype(int).tolist())
    if int(selected_run_id) not in run_ids:
        st.session_state.pop("selected_run_id", None)
        return None

    return int(selected_run_id)


def _render_run_form(db_path: Path) -> None:
    st.header("Run backtest")

    with st.form("run_backtest"):
        uploaded_files = st.file_uploader("Algorithms", type=["py"], accept_multiple_files=True)
        days_spec = st.text_input("Rounds / days", value="1")
        label = st.text_input("Label")
        match_trades_value = st.selectbox(
            "Trade matching",
            options=[mode.value for mode in TradeMatchingMode],
            index=0,
        )
        merge_pnl = st.checkbox("Merge PnL across days", value=True)
        data_root_text = st.text_input("Data directory")
        submitted = st.form_submit_button("Run")

    if not submitted:
        return

    uploads = [UploadedAlgorithm(file.name, file.getvalue()) for file in uploaded_files]
    data_root = Path(data_root_text) if data_root_text.strip() else None

    try:
        with st.spinner("Running backtest..."):
            summary = run_uploaded_algorithms(
                db_path=db_path,
                uploads=uploads,
                days_spec=days_spec,
                label=label.strip() or None,
                match_trades=TradeMatchingMode(match_trades_value),
                merge_pnl=merge_pnl,
                data_root=data_root,
            )
    except Exception as exc:
        st.error(str(exc))
        return

    st.session_state["selected_run_id"] = summary.run_id
    st.success(f"Batch {summary.run_id} complete: {summary.ok_count} ok, {summary.error_count} error.")


def main() -> None:
    st.set_page_config(page_title="prosperity4bt", layout="wide")

    if "db_path" not in st.session_state:
        st.session_state["db_path"] = os.environ.get("PROSPERITY4BT_UI_DB", "backtests/runs.db")

    db_path = Path(st.session_state["db_path"])
    _render_run_form(db_path)
    runs_df = load_runs(db_path)

    with st.sidebar:
        st.title("prosperity4bt")
        if st.button("Refresh"):
            st.rerun()
        st.caption(f"DB: {db_path}")
        st.caption(f"{len(runs_df)} runs")

    st.header("Batch history")
    selection = st.dataframe(
        runs_df,
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
        use_container_width=True,
    )

    selected_rows = _selection_rows(selection)
    if selected_rows:
        selected_index = selected_rows[0]
        st.session_state["selected_run_id"] = int(runs_df.iloc[selected_index]["id"])

    run_id = _valid_selected_run_id(runs_df)
    if run_id is None:
        st.info("Select a batch above to see details.")
        return

    st.header(f"Batch {run_id}")
    summary_tab, pnl_tab, logs_tab = st.tabs(["Summary", "PnL chart", "Logs"])
    algo_runs_df = load_algo_runs(db_path, run_id)

    with summary_tab:
        visible_cols = ["algo_name", "final_pnl", "duration_s", "exit_status"]
        st.dataframe(algo_runs_df[visible_cols], hide_index=True, use_container_width=True)

        errored_algos = algo_runs_df[algo_runs_df["exit_status"] == "error"]
        for _, row in errored_algos.iterrows():
            with st.expander(f"Error: {row['algo_name']}"):
                st.code(row["error"] or "", language="text")

    with pnl_tab:
        pnl_series_df = load_pnl_series(db_path, run_id)
        if pnl_series_df.empty:
            st.info("No successful algos in this batch.")
        else:
            st.line_chart(pnl_series_df)

    with logs_tab:
        loggable_algos = algo_runs_df[(algo_runs_df["exit_status"] == "ok") & algo_runs_df["log_path"].notna()]
        if loggable_algos.empty:
            st.info("No logs available for this batch.")
        else:
            algo_names = loggable_algos["algo_name"].tolist()
            algo_name = st.selectbox("Algo", options=algo_names)
            log_path = loggable_algos.loc[loggable_algos["algo_name"] == algo_name, "log_path"].iloc[0]
            st.code(load_log_text(log_path), language="text")


if __name__ == "__main__":
    main()
