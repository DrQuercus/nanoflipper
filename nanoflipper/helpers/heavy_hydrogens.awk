# Hydrogen mass repartitioning in a GROMACS topology: awk -v heavy=3.024 -f heavy_hydrogens.awk FILE FILE
# (the file is read twice). In every molecule the file describes, each hydrogen takes the mass "heavy", and the atom
# it is bound to gives up what the hydrogen gains: the mass of the molecule is the same. Molecules that come from
# included files (water, ions) are not touched: water stays as its model has it.
function section_of(line,    name) {
  name = line
  gsub(/[\[\] \t]/, "", name)
  return name
}
# a line of data: not a comment, not a directive of the preprocessor
function data(line) { return line !~ /^[ \t]*(;|#|$)/ }

/^[ \t]*\[/ {
  section = section_of($0)
  if (section == "moleculetype") molecule[FNR == NR ? 1 : 2]++
}
FNR == NR {
  if (data($0) && $0 !~ /^[ \t]*\[/) {
    m = molecule[1]
    if (section == "atoms" && NF >= 8) mass[m, $1] = $8 + 0
    if (section == "bonds" && NF >= 2) { pairs++; first[pairs] = m SUBSEP $1; second[pairs] = m SUBSEP $2 }
  }
  next
}
FNR == 1 {
  # between the two readings: what each atom weighs once the hydrogens are heavy
  for (key in mass) weight[key] = mass[key]
  for (i = 1; i <= pairs; i++) {
    a = first[i]; b = second[i]
    if (!(a in mass) || !(b in mass)) continue
    if (mass[a] < 1.5 && mass[b] >= 1.5) { weight[b] -= heavy - mass[a]; weight[a] = heavy; moved++ }
    else if (mass[b] < 1.5 && mass[a] >= 1.5) { weight[a] -= heavy - mass[b]; weight[b] = heavy; moved++ }
  }
  for (key in weight) if (weight[key] < 1.5) { print "heavy_hydrogens: an atom would be left with a mass of " weight[key] > "/dev/stderr"; bad = 1 }
  print "heavy_hydrogens: " moved + 0 " hydrogens made " heavy " Da in " FILENAME > "/dev/stderr"
}
{
  if (section == "atoms" && data($0) && $0 !~ /^[ \t]*\[/ && NF >= 8 && ((molecule[2], $1) in weight)) {
    rest = ""
    for (i = 9; i <= NF; i++) rest = rest " " $i
    printf "%6s %10s %6s %6s %6s %6s %10s %10.4f%s\n", $1, $2, $3, $4, $5, $6, $7, weight[molecule[2], $1], rest
  } else print
}
END { if (bad) exit 1 }
