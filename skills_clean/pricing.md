# Playbook: pricing (what should we charge, or should we change the price)

## Clarify first
- What is the goal of the price: profit, share, a launch, a response to a rival?
- What is being priced, for which customers, and what do they pay now or pay for the
  nearest alternative?
- What are the variable and fixed costs, and how much capacity is there?
- Are there limits: regulation, contracts, channel margins, a brand position to hold?

## Structure
Three views set the range, then volume decides the point inside it:
1. **Floor, from cost:** the variable cost, and what must be covered at expected volume.
2. **Ceiling, from value:** what the product saves or earns the customer compared with the
   next best alternative, by segment.
3. **Reference, from rivals:** their prices for comparable offers, and how they will react.
Then, for each candidate price: profit = (price - variable cost) x volume - fixed costs,
using the volume expected at that price.
- Split customers into segments before settling on one price; test whether tiers,
  bundles or a different charging unit beat a single price.
- **When it doesn't fit:** when the root problem is falling sales rather than the level of
  the price, use the profitability playbook first.

## Common patterns (no training cases in this set: general method only)
No case of this type was available to mine, so no pattern here has a frequency. The usual
tension is that cost sets the floor while willingness to pay sets the price.

## Analyses (sandbox templates)
`scenario_table` for profit at each candidate price, `break_even_units` for the volume
loss a price rise can absorb, `price_volume_mix` on past price moves, `grid` on price
and volume together.

## Traps
- Cost-plus pricing with no view of customer value.
- Assuming volume stays the same when the price changes.
- Forgetting rivals' reactions and cannibalisation of the client's other products.
- One price for customers who value the product very differently.
- Quoting a price with no estimate of the resulting profit.

## Definition of done
A specific price or price structure, by segment where it matters; the expected volume and
profit against today; what evidence supports the volume estimate; how rivals may respond;
and how to test the price before a full rollout.
