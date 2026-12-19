"""How close PACKMOL left the molecules: the pairs of atoms of different molecules that start under 1 Å apart.

Usage: python packing_contacts.py packed.pdb
Prints one line, for the page of the build. PACKMOL keeps atoms of different molecules 2 Å apart when it converges;
when it stops at its limit of rounds, some are closer, and the minimization has to take them apart. Molecules are
what the file separates with TER lines. Plain Python: any Python 3 runs it.
"""
import sys

LIMIT = 1.0


def read(path):
    atoms, molecule = [], 0
    with open(path) as lines:
        for line in lines:
            if line.startswith("TER"):
                molecule += 1
            elif line.startswith(("ATOM", "HETATM")):
                atoms.append((float(line[30:38]), float(line[38:46]), float(line[46:54]), molecule))
    return atoms


def contacts(atoms, limit=LIMIT):
    """(number of pairs of atoms of different molecules closer than ``limit``, the shortest of their distances)."""
    cells = {}
    for index, (x, y, z, _) in enumerate(atoms):
        cells.setdefault((int(x // limit), int(y // limit), int(z // limit)), []).append(index)
    count, closest = 0, None
    square = limit * limit
    for (cx, cy, cz), members in cells.items():
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    other = cells.get((cx + dx, cy + dy, cz + dz))
                    if not other:
                        continue
                    for i in members:
                        xi, yi, zi, mi = atoms[i]
                        for j in other:
                            if j <= i:
                                continue
                            xj, yj, zj, mj = atoms[j]
                            if mi == mj:
                                continue
                            d2 = (xi - xj) ** 2 + (yi - yj) ** 2 + (zi - zj) ** 2
                            if d2 < square:
                                count += 1
                                if closest is None or d2 < closest:
                                    closest = d2
    return count, (closest ** 0.5 if closest is not None else None)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    count, closest = contacts(read(sys.argv[1]))
    if count:
        print(f"{count} pair{'s' if count != 1 else ''} of atoms of different molecules start closer than {LIMIT:g} Å "
              f"(the closest at {closest:.2f} Å)")
    else:
        print(f"no pair of atoms of different molecules starts closer than {LIMIT:g} Å")


if __name__ == "__main__":
    main()
