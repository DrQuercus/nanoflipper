"""Writes the tleap commands that add salt to a packed system, from the number of water molecules it holds.

Run by the build job, before tleap:

    python amber_salt.py packed.pdb 0.15 Na+ Cl- > salt.in

The number of ion pairs is the one that gives the concentration asked in the water of the system: 55.5 mol of
water per litre. tleap puts each ion in the place of a water molecule taken at random.
"""
import sys

WATER_MOL_PER_L = 55.5


def pairs(pdb_lines, concentration):
    waters = sum(1 for line in pdb_lines if line[:6] in ("ATOM  ", "HETATM") and line[17:20] in ("WAT", "HOH")
                 and line[12:16].strip() in ("O", "OW", "OH2"))
    return waters, int(round(concentration * waters / WATER_MOL_PER_L))


def main():
    path, concentration, cation, anion = sys.argv[1], float(sys.argv[2]), sys.argv[3], sys.argv[4]
    with open(path) as source:
        waters, count = pairs(source, concentration)
    print(f"# {waters} water molecules: {count} {cation} and {count} {anion} for {concentration:g} mol/L")
    if count:
        print(f"addionsrand sys {cation} {count}")
        print(f"addionsrand sys {anion} {count}")


if __name__ == "__main__":
    main()
