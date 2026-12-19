"""Says where the extended lipid parameters of PACKMOL-Memgen are (Lipid_ext: the sterols other than cholesterol).

Run by the build job before tleap, with the Python of AmberTools:

    python amber_lipid_ext.py > lipid_ext.dir

tleap is then started with ``-I`` and that folder, where ``leaprc.lipid_ext`` and the files it loads are.
"""
import os
import sys


def main():
    try:
        import packmol_memgen
    except ImportError:
        sys.exit("PACKMOL-Memgen is not a module of this Python: the extended lipid parameters (Lipid_ext) come with it. "
                 "Set [builder] amber_python to the Python of AmberTools")
    folder = os.path.join(os.path.dirname(packmol_memgen.__file__), "data")
    if not os.path.isfile(os.path.join(folder, "leaprc.lipid_ext")):
        sys.exit(f"leaprc.lipid_ext is not in {folder}: this version of PACKMOL-Memgen has no extended lipid parameters")
    print(folder)


if __name__ == "__main__":
    main()
