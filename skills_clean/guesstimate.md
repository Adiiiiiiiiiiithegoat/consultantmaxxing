# Playbook: guesstimate (estimate a number with little data)

## Clarify first
- What exactly is being counted, in what unit, for what geography and over what period?
- What will the number be used for, and how precise does it need to be?
- Does the scope include edge groups: commercial as well as household, new as well as
  replacement?

## Structure
Pick one route and say why:
- **Top-down, from demand:** population -> relevant segments -> share who buy or use ->
  frequency -> quantity or price per use.
- **Bottom-up, from supply:** number of outlets or machines -> capacity -> utilisation.
- Segment wherever behaviour differs a lot (income, city size, age, household vs
  commercial), and keep to three or four segments.
- Check the logic with the client before calculating, then calculate in the sandbox.
- Check the result with the other route or with a known figure; explain any big gap.
- **When it doesn't fit:** if the estimate serves a business decision, go on to what the
  number means for that decision.

## Common patterns (no training cases in this set: general method only)
No case of this type was available to mine, so no pattern here has a frequency. The usual
source of large errors is one unsegmented average applied to a very mixed population.

## Analyses (sandbox templates)
`top_down`, `bottom_up`, `sensitivity` on the two or three weakest assumptions.

## Traps
- Calculating before agreeing on the definition of what is being counted.
- One average for a mixed population.
- Assumptions with no stated basis.
- False precision: give a rounded figure and a range.
- Stopping at the first number with no sanity check.

## Definition of done
A rounded estimate with a range; every assumption stated, with its basis and labelled as an
estimate; the result checked by a second route or a known figure; the assumptions that
move the answer most named.
