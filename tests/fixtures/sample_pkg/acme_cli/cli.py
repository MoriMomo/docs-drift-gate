import argparse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="acme")
    parser.add_argument("--output", default="out.json", help="Output file path")
    parser.add_argument("--strict", action="store_true", help="Fail on warnings")
    return parser
