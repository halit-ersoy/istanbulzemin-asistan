"""Fixed synthetic probes. No chat text or archive files are passed to the model."""
import ast
import json
from pathlib import Path
import sys

WORKER = Path(__file__).resolve().parents[1]
ROOT = WORKER
if (WORKER / "source.txt").exists():
    ROOT = Path((WORKER / "source.txt").read_text(encoding="utf-8").strip()).resolve()
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(WORKER))

TARGETS = {"numbers": "services/answer_validation.py", "references": "services/retrieval_ranking.py"}


def slots(target, source):
    """Only replace existing regular expression literals in reviewed functions."""
    out = {}
    for node in ast.parse(source).body:
        if target == "numbers":
            if not isinstance(node, ast.FunctionDef) or node.name not in {"_num_variants", "_canonical_num"}:
                continue
        elif not (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                  and node.targets[0].id in {"_PROJECT_CODE", "_IDENTIFIER", "_NUMBERED_LABEL", "_DATE"}):
            continue
        for call in ast.walk(node):
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name) and call.func.value.id == "re"
                    and call.func.attr in {"compile", "fullmatch"} and isinstance(call.args[0], ast.Constant)):
                arg = call.args[0]
                out[str(arg.lineno)] = arg
    return out


def edit(target, source, replacements):
    if not 1 <= len(replacements) <= 4:
        raise ValueError("invalid edit count")
    allowed = slots(target, source)
    lines = source.splitlines(keepends=True)
    seen = set()
    for item in sorted(replacements, key=lambda x: int(x["line"]), reverse=True):
        line, pattern = str(item["line"]), item["pattern"]
        if line in seen or line not in allowed or not isinstance(pattern, str) or not 1 <= len(pattern) <= 300:
            raise ValueError("invalid pattern")
        seen.add(line)
        arg = allowed[line]
        first = lines[arg.lineno - 1].encode()[:arg.col_offset].decode()
        last = lines[arg.end_lineno - 1].encode()[arg.end_col_offset:].decode()
        lines[arg.lineno - 1:arg.end_lineno] = [first + repr(pattern) + last]
    return "".join(lines)


def check(target, source):
    # The source comes only from the trusted checkout plus repr(str) substitutions above.
    ns = {"__name__": "nightly_probe"}
    if target == "numbers":
        source = source.split("def _strip_citation_and_section_ordinals", 1)[0]
    exec(compile(source, TARGETS[target], "exec"), ns)
    if target == "numbers":
        canon, variants = ns["_canonical_num"], ns["_num_variants"]
        return {**{f"{n} → {v}": canon(n) == v for n, v in [
            ("0,125", "0.125"), ("0.001", "0.001"), ("10.000", "10000"),
            ("1.250,75", "1250.75"), ("1,250.75", "1250.75"), ("0,50", "0.5"),
            ("24.500.000", "24500000"), ("1,000", "1000")]},
            "0,125 ≠ 0125": not (variants("0,125") & variants("0125")),
            "0,125 = 0.125": bool(variants("0,125") & variants("0.125")),
            "10.000 ≠ 10": not (variants("10.000") & variants("10"))}
    boost = ns["document_reference_boosts"]
    cases = [
        ("IZM-2024-101", "Rapor_IZM-2024-101.pdf", True),
        ("IZM-2024-101", "IZM-2024-101_Rapor.pdf", True),
        ("IZM-2024-101", "IZM-2024-1010.pdf", False),
        ("IZM-2024-101", "IZM-2024-101-02.pdf", False),
        ("IZM-2024-101", "IZM_2024_101.pdf", True),
        ("IZM-2024-101", "XIZM-2024-101.pdf", False),
        ("revizyon 3", "Rapor_Rev3.pdf", True),
        ("revizyon 3", "Rapor_Rev31.pdf", False),
        ("12.05.2025", "2025-05-12.pdf", True),
        ("12.05.2025", "2025-05-13.pdf", False),
    ]
    return {f"{q} / {name} → {expected}": bool(boost(q, {1: (name, [])})) == expected
            for q, name, expected in cases}


if __name__ == "__main__":
    target = sys.argv[1]
    source = (ROOT / TARGETS[target]).read_text(encoding="utf-8")
    changes = json.loads(sys.stdin.buffer.read())
    if changes:
        source = edit(target, source, changes)
    print(json.dumps(check(target, source)))
