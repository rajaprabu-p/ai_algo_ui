"""v30 settings (everything else is shared in strategy/engine.py)."""

LOG_IDENTIFIER = "v30"

# TRAILING_PROFIT_STAGE1 = [(50,45),(60,55),(70,65),(80,75),(90,85),(100,95)]
# TRAILING_PROFIT_STAGE2 = [(25,20),(30,25),(40,35),(50,45),(60,55),(70,65),(80,75),(90,85),(100,95)]
TRAILING_PROFIT_STAGE1 = [(25,15),(30,20),(35,25),(40,30),(45,35),(50,40),(55,45),(60,50),(65,55),(70,60),(75,65),(80,70),(85,75),(90,80),(95,85),(100,90)]
# v30 uses the same ladder all day. Stage 2 is a separate copy (not the same list
# object) so logs label it S1 before TRAILING_PROFIT_STAGE2_TIME and S2 after.
# Verified 2026-11-10: trades identical to the shared-list version on all 24 snapshot days.
TRAILING_PROFIT_STAGE2 = list(TRAILING_PROFIT_STAGE1)

# Raised from 4 on 9 Dec 2026: score-4 entries lost in both halves of the 3-year vendor backtest.
# Score 5 net vs 4: 3 years +14.4k, Kite 7 Oct-4 Dec +5.7k, vendor 7 Oct-7 Dec +3.3k.
ENTRY_SCORE_THRESHOLD = 5
# Stricter before 09:30 (11 Dec 2026): candles before EARLY_ENTRY_BEFORE need score 6 (all real
# conditions; "stretched" never fires, volume always passes). Kite 7 Oct-11 Dec, 11:00 cutoff,
# with the breakeven lock: +6,909 (32.3k -> 39.2k), but +8.7k of it from 3 days (12 Oct, 14 Oct,
# 13 Nov). Not tested on the 3-year vendor data (score 6 all day was -11k there).
EARLY_ENTRY_SCORE_THRESHOLD = 6
EARLY_ENTRY_BEFORE = "09:30"

# Trailing ladder driven by the highest completed candle CLOSE, not the intra-minute high,
# so a spike that reverses inside the minute does not lock a rung (12 Nov: +25 touched by
# 0.10 on a wick, exited early). 27-day backtest 2026-10-05..11-12: +22,289 -> +33,862,
# same max drawdown; v28 (coarser ladder) was worse with it, so v28 keeps highs.
TRAIL_ON_CLOSE = True

# Early lock steps [(high reaches, lock), ...] in points from entry: an intra-minute HIGH of +25
# moves the stop to the entry price (the ladder above still follows candle closes). [] = off.
# Tested 12 Dec 2026 with score 6 before 09:30 and the 11:00 cutoff, net of charges:
#                       vendor Jan 2024-Nov 2026   Kite 7 Oct-4 Dec 2026
#   [(25, 0)]                  -44.8k                     39.0k
#   [(25, 5)]                  -51.9k                     38.8k
#   [(20, 0), (25, 5)]         -53.9k                     28.8k
#   [] and no score 6 rule     -21.5k                     28.8k
EARLY_LOCK_STEPS = [(25, 0)]
