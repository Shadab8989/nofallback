"""Run nofallback over a folder of human-written code and count what it would flag.

    python scripts/false_positives.py <folder> [--show N]

Every file is treated as brand new, the worst case. Prints flags per rule, how many
catch-all blocks there were, and N sample flags to read by hand.
"""
import os
import random
import sys
from collections import Counter

sys.stdout.reconfigure(errors="replace")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks"))
import nofallback as nf  # noqa: E402

root = sys.argv[1]
show = int(sys.argv[sys.argv.index("--show") + 1]) if "--show" in sys.argv else 20
files = lines = blocks = 0
rules, hits = Counter(), []
for dirpath, _, names in os.walk(root):
    for name in names:
        path = os.path.join(dirpath, name)
        rel = os.path.relpath(path, root)
        ext = nf.ext_of(name)
        if ext not in nf.PY | nf.RB | nf.GO | nf.BRACE or nf.SKIP_PATH.search(rel.replace("\\", "/")):
            continue
        text = nf.read(path)
        if not text:
            continue
        files += 1
        lines += text.count("\n")
        blocks += len(nf.catch_blocks(text, ext))
        for line, why in nf.findings(rel, text):
            rules[why] += 1
            hits.append((rel, line, why))

print("files %d, lines %d, catch-all blocks %d, flags %d (%.2f per 1,000 lines)"
      % (files, lines, blocks, len(hits), 1000.0 * len(hits) / max(lines, 1)))
for why, n in rules.most_common():
    print("  %5d  %s" % (n, why))
random.seed(1)
for rel, line, why in random.sample(hits, min(show, len(hits))):
    print("  %s: %s   <- %s" % (rel, line, why))
