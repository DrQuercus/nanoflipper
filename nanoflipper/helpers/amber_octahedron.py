"""Sizes the truncated octahedron tleap builds, from a first trial of it.

tleap's solvateoct takes a distance between the molecules and the faces of the box, not the size of the box, and it
turns the molecules before it measures them: what box a distance gives is only known once tleap has made it. The
build therefore makes a first box with a distance of its choice, reads its size, and asks again with the distance
that gives the size wanted. The size of the box follows the distance exactly: two ångströms for each one.

Run by the build job, between the two runs of tleap:

    python amber_octahedron.py probe.inpcrd 12.0 62.5 < ../leap_template.in > leap.in

where 12.0 is the distance of the first box and 62.5 the distance wanted between a molecule and its periodic images,
both in ångströms. ``@BUFFER@`` in the template is replaced with the distance to ask.
"""
import sys

LEAST = 8.0     # Å: no less water than this around the molecules


def box_of(inpcrd_text):
    """The lengths and angles of the box an Amber coordinate file ends with."""
    values = [float(value) for value in inpcrd_text.strip().splitlines()[-1].split()]
    if len(values) != 6:
        raise ValueError("the last line of the coordinate file is not a box (three lengths and three angles)")
    return values[:3], values[3:]


def buffer_for(first_side, first_buffer, wanted_side):
    """The distance to ask tleap for, for the box to have the side wanted."""
    return max(LEAST, first_buffer + (wanted_side - first_side) / 2)


def main():
    path, first_buffer, wanted = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
    with open(path) as source:
        lengths, angles = box_of(source.read())
    if max(lengths) - min(lengths) > 0.01 or any(abs(angle - 109.4712) > 0.01 for angle in angles):
        sys.exit(f"The first box of tleap is not a truncated octahedron (sides {lengths}, angles {angles})")
    buffer = buffer_for(lengths[0], first_buffer, wanted)
    print(f"first box: {lengths[0]:.2f} Å between images with {first_buffer:g} Å around the molecules; "
          f"{wanted:.2f} Å are wanted: {buffer:.2f} Å around them", file=sys.stderr)
    if buffer <= LEAST:
        print(f"(no less than {LEAST:g} Å of water around the molecules: the box is larger than asked)", file=sys.stderr)
    sys.stdout.write(sys.stdin.read().replace("@BUFFER@", f"{buffer:.3f}"))


if __name__ == "__main__":
    main()
