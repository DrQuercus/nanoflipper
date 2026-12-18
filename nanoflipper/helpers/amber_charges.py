"""Makes the charges of a small molecule add up to its net charge, exactly.

Run by the build job on the MOL2 file antechamber wrote:

    python amber_charges.py L01.gaff.mol2 -1

AM1-BCC charges come out rounded: their sum misses the net charge by a few thousandths (0.999 for +1), which GROMACS
then refuses as a system that is not neutral. The difference is spread evenly over the atoms, a few millionths of
a charge each; what rounding still leaves goes to the first atom.
"""
import sys


def balance(charges, total):
    """The same charges, shifted evenly so that they add up to ``total`` once written with six decimals."""
    shift = (total - sum(charges)) / len(charges)
    out = [round(q + shift, 6) for q in charges]
    out[0] = round(out[0] + total - sum(out), 6)
    return out


def main():
    path, total = sys.argv[1], int(sys.argv[2])
    with open(path) as source:
        lines = source.read().split("\n")
    start = lines.index("@<TRIPOS>ATOM") + 1
    end = next(i for i in range(start, len(lines)) if lines[i].startswith("@<TRIPOS>"))
    rows = [i for i in range(start, end) if len(lines[i].split()) >= 9]
    before = [float(lines[i].split()[8]) for i in rows]
    if abs(sum(before) - total) > 0.05:
        sys.exit(f"The charges of {path} add up to {sum(before):+.3f}, not to the net charge {total:+d} of the molecule")
    for i, charge in zip(rows, balance(before, total)):
        head = lines[i].rsplit(None, 1)[0]
        lines[i] = f"{head} {charge:>10.6f}"
    with open(path, "w") as target:
        target.write("\n".join(lines))
    print(f"{path}: {len(rows)} charges, their sum {sum(before):+.6f} brought to {total:+d}")


if __name__ == "__main__":
    main()
