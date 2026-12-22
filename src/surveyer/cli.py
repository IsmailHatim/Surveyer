"""Command-line interface for Surveyer.

Every survey is driven by a TOML config for reproducibility.
"""

from __future__ import annotations

from pathlib import Path

import typer

from surveyer.config import disable_filters, load_config
from surveyer.pipeline import run_pipeline

app = typer.Typer(add_completion=False, help="Reproducible survey literature search.")


def _load_dotenv() -> None:
    """Load a ``.env`` from the current directory so API keys aren't lost."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(override=False)


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    config: str | None = typer.Option(
        None, "--config", "-c", help="Open this survey.toml in the dashboard."
    ),
) -> None:
    """Launch the interactive dashboard when no subcommand is given."""
    _load_dotenv()
    if ctx.invoked_subcommand is not None:
        return
    try:
        import surveyer.tui as tui
    except ImportError:
        typer.echo(
            "The dashboard needs the 'tui' extra: uv sync --extra tui "
            "(or: pip install 'surveyer[tui]')"
        )
        typer.echo(ctx.get_help())
        raise typer.Exit(0) from None
    tui.run_tui(config)


@app.command()
def run(
    config: str = typer.Option(..., "--config", "-c", help="Path to survey.toml"),
    refresh: bool = typer.Option(
        False,
        "--refresh",
        help="Bypass the HTTP cache and refetch from sources and BibTeX "
        "(does not re-run LLM scoring).",
    ),
) -> None:
    """Run the full pipeline: fetch -> deduplication -> filter -> export -> prisma."""
    cfg = load_config(config)
    result = run_pipeline(cfg, refresh=refresh)
    led = result.ledger
    snow = led.snowball
    if led.previously_included or snow is not None:
        parts = [f"newly included {led.included}"]
        if led.previously_included:
            parts.insert(0, f"carried over {led.previously_included} screened")
        if snow is not None:
            parts.append(f"{snow.included} via citation searching")
        typer.echo(
            f"Done. Identified {led.total_identified()}, "
            f"{', '.join(parts)} (total {led.total_included()}). "
            f"Outputs in {cfg.project.output_dir}/"
        )
    else:
        typer.echo(
            f"Done. Identified {led.total_identified()}, "
            f"included {led.included}. "
            f"Outputs in {cfg.project.output_dir}/"
        )
    n_local = sum(1 for r in result.kept if r.bibtex_source == "local")
    typer.echo(
        f"references.bib written ({len(result.kept)} entries,"
        f" {n_local} local fallbacks)."
    )
    if result.ledger.failed_sources:
        typer.echo(
            "Warning: these sources errored on one or more queries: "
            f"{', '.join(result.ledger.failed_sources)}",
            err=True,
        )


@app.command()
def fetch(
    config: str = typer.Option(..., "--config", "-c"),
    refresh: bool = typer.Option(
        False,
        "--refresh",
        help="Bypass the HTTP cache and refetch from sources.",
    ),
) -> None:
    """Fetch, deduplication and export the raw record set."""
    cfg = load_config(config)
    disable_filters(cfg)
    result = run_pipeline(cfg, resolve_bibtex=False, refresh=refresh)
    typer.echo(
        f"Fetched and deduplicated: {result.ledger.after_dedup()} records "
        f"in {cfg.project.output_dir}/"
    )


@app.command()
def prisma(config: str = typer.Option(..., "--config", "-c")) -> None:
    """Recreates the PRISMA diagram from the existing ledger."""
    import msgspec

    from surveyer.ledger import load_ledger
    from surveyer.prisma import render_prisma

    cfg = load_config(config)
    out = Path(cfg.project.output_dir)
    try:
        ledger = load_ledger(out / "ledger.json")
    except FileNotFoundError:
        typer.echo(
            f"Error: no ledger.json found in {out}. Run surveyer run first.",
            err=True,
        )
        raise typer.Exit(1) from None
    except msgspec.DecodeError as exc:
        typer.echo(
            f"Error: ledger.json in {out} is corrupt or incomplete ({exc}). "
            "Re-run surveyer run to regenerate it.",
            err=True,
        )
        raise typer.Exit(1) from None
    render_prisma(
        ledger,
        cfg.search,
        out,
        llm_model=cfg.filter.llm.model if cfg.filter.llm.enabled else None,
    )
    typer.echo(f"PRISMA written to {out}/prisma.{{svg,pdf,png,mmd}}")


@app.command()
def extend(
    config: str = typer.Option(..., "--config", "-c", help="Path to survey.toml"),
    refresh: bool = typer.Option(
        False,
        "--refresh",
        help="Bypass the HTTP cache and refetch from sources and BibTeX "
        "(does not re-run LLM scoring).",
    ),
) -> None:
    """Extend a screened survey: new queries on top of a screened xlsx."""
    cfg = load_config(config)
    if cfg.extend is None:
        typer.echo(
            "Error: config has no [extend] section. "
            'Add [extend]\\nxlsx = "runs/v1/survey.xlsx" to extend a run.',
            err=True,
        )
        raise typer.Exit(1)
    result = run_pipeline(cfg, refresh=refresh)
    led = result.ledger
    typer.echo(
        f"Done. Carried over {led.previously_included} screened papers, "
        f"skipped {led.already_screened} already screened, "
        f"newly included {led.included} "
        f"(total {led.total_included()}). "
        f"Outputs in {cfg.project.output_dir}/"
    )
    if led.failed_sources:
        typer.echo(
            "Warning: these sources errored on one or more queries: "
            f"{', '.join(led.failed_sources)}",
            err=True,
        )


@app.command()
def snowball(
    config: str = typer.Option(..., "--config", "-c", help="Path to survey.toml"),
    papers: str = typer.Option(
        ..., "--papers", "-p", help="Screened survey.xlsx to snowball from."
    ),
    refresh: bool = typer.Option(
        False, "--refresh", help="Bypass the HTTP cache and refetch from OpenAlex."
    ),
) -> None:
    """Chase references and citations of a screened workbook's included papers."""
    from surveyer.snowball import run_snowball

    cfg = load_config(config)
    if cfg.snowball is None or not cfg.snowball.enabled:
        typer.echo(
            "Error: config has no enabled [snowball] section. "
            "Add [snowball]\nenabled = true to chase citations.",
            err=True,
        )
        raise typer.Exit(1)
    result = run_snowball(cfg, papers, refresh=refresh)
    snow = result.ledger.snowball
    typer.echo(
        f"Done. Seeded from {result.ledger.previously_included} papers, "
        f"identified {snow.identified} via citation searching, "
        f"newly included {snow.included} "
        f"(total {result.ledger.total_included()}). "
        f"Outputs in {cfg.project.output_dir}/"
    )


def _describe(m) -> str:
    """One line of metrics for the evaluate command."""
    lo, hi = m.recall_interval()
    return (
        f"recall {m.recall:.0%} (95% CI {lo:.0%}-{hi:.0%}), "
        f"precision {m.precision:.0%}, workload saved {m.workload_saved:.0%}"
    )


@app.command()
def sample(
    config: str = typer.Option(..., "--config", "-c", help="Path to survey.toml"),
    n: int = typer.Option(200, "--n", "-n", min=1, help="How many papers to label."),
    seed: int = typer.Option(0, "--seed", help="Random seed."),
    out: str | None = typer.Option(
        None, "--out", "-o", help="Default: <output_dir>/labels.xlsx"
    ),
) -> None:
    """Draw a random sample of LLM-screened papers to label by hand."""
    from surveyer.evaluate import load_screened, write_sample

    cfg = load_config(config)
    out_dir = Path(cfg.project.output_dir)
    path = Path(out) if out else out_dir / "labels.xlsx"
    try:
        size = write_sample(load_screened(out_dir), path, n=n, seed=seed)
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(
        f"Wrote {size} papers to {path}. Fill the label column with 1 (relevant) "
        "or 0, then run surveyer evaluate."
    )


@app.command()
def evaluate(
    config: str = typer.Option(..., "--config", "-c", help="Path to survey.toml"),
    labels: str | None = typer.Option(
        None, "--labels", "-l", help="Default: <output_dir>/labels.xlsx"
    ),
    target_recall: float = typer.Option(
        0.95, "--target-recall", min=0.0, max=1.0, help="Recall to aim for."
    ),
) -> None:
    """Measure the LLM filter on your labels and suggest a threshold."""
    from surveyer import evaluate as ev

    cfg = load_config(config)
    out_dir = Path(cfg.project.output_dir)
    try:
        result = ev.evaluate(
            ev.load_screened(out_dir),
            ev.load_labels(labels or out_dir / "labels.xlsx"),
            target_recall=target_recall,
        )
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"{result.n_labeled} labeled papers, {result.n_relevant} relevant.")
    if result.n_unmatched:
        typer.echo(f"Ignored {result.n_unmatched} labels not found in this run.")
    typer.echo(f"This run: {_describe(result.current)}")
    if result.suggested is not None:
        typer.echo(
            f"Suggested threshold {result.threshold:g}: {_describe(result.suggested)}"
        )
        typer.echo("(chosen on these same labels, so slightly optimistic)")
    elif result.n_relevant:
        typer.echo(f"No threshold reaches {target_recall:.0%} recall.")
    if result.n_relevant < ev.MIN_POSITIVES:
        typer.echo(
            f"Warning: only {result.n_relevant} relevant papers labeled; aim for "
            f"{ev.MIN_POSITIVES}+ before trusting these numbers.",
            err=True,
        )


if __name__ == "__main__":
    app()
