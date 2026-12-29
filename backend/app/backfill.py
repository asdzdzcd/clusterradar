"""Add Form 4 footnotes to cluster filings stored before they were kept: `python -m app.backfill`."""

from .handlers import run_backfill


def main() -> None:
    print(run_backfill())


if __name__ == "__main__":
    main()
