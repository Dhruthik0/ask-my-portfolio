"""README analysis 2: a $50,000 deposit the day before a quarter ends.

Run: python docs/deposit_example.py
"""
start_value = 100_000.00        # value at the close of 2026-09-30, the day before Q4 starts
growth = 0.02                   # the investments gain 2% over the quarter
deposit = 50_000.00             # deposited on 2026-12-30, one day before the quarter ends
days = 92                       # 2026-09-30 to 2026-12-31
deposit_day = 91                # 2026-09-30 to 2026-12-30

end_value = start_value * (1 + growth) + deposit   # the deposit has no time to earn anything

naive = end_value / start_value - 1
weight = (days - deposit_day) / days
dietz = (end_value - start_value - deposit) / (start_value + weight * deposit)

print(f"end value              = {start_value:,.0f} x {1 + growth} + {deposit:,.0f} = {end_value:,.0f}")
print(f"naive end / start - 1  = {end_value:,.0f} / {start_value:,.0f} - 1 = {naive:.2%}")
print(f"deposit weight         = ({days} - {deposit_day}) / {days} = {weight:.4f}")
print(f"Modified Dietz         = ({end_value:,.0f} - {start_value:,.0f} - {deposit:,.0f}) / "
      f"({start_value:,.0f} + {weight:.4f} x {deposit:,.0f}) = {dietz:.2%}")
