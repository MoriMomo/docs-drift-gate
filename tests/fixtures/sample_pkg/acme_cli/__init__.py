"""Sample package fixture with intentional docs drift."""

__all__ = ["parse_config", "export_report"]


def parse_config(path: str) -> dict:
    return {"path": path}


def export_report(data: dict) -> str:
    return str(data)


def _internal_helper() -> None:
    return None
