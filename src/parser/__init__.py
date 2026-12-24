"""Module 1: Parse JLCEDA Pro (.eprj3) schematic & PCB into normalized `BoardContext`."""

from .board_parser import normalize_raw_board, parse_eprj3_project

__all__ = ["normalize_raw_board", "parse_eprj3_project"]
