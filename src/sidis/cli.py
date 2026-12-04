import argparse

from sidis import __doc__ as _doc


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="sidis", description=_doc)
    parser.parse_args(argv)
