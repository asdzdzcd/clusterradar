"""Apply the schema: `python -m app.migrate`."""

from .db import apply_schema, connect


def main() -> None:
    with connect() as connection:
        apply_schema(connection)
    print("Schema applied.")


if __name__ == "__main__":
    main()
