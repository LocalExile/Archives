"""Compare the published contract examples with a local Waypoint checkout."""
import argparse
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("waypoint", type=Path, help="Waypoint repository root")
    args = parser.parse_args(argv)
    examples = Path(__file__).parent / "examples"
    fixtures = args.waypoint / "tests" / "Waypoint.Tests" / "Catalogue"
    for name in ("catalogue.json", "lece.json", "rejections.json"):
        copy = fixtures / name
        try:
            same = copy.is_file() and copy.read_text("utf-8") == (examples / name).read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            same = False
        if not same:
            parser.error(f"Missing or stale fixture: {copy}")
    print("Waypoint fixtures match Archives.")


if __name__ == "__main__":
    main()
