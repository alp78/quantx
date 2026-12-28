# Landscape review — July 2026

A survey of what the open-source, academic, and commercial automated-trading
surface currently does, and what of it is worth importing into this system.

**Scope.** GitHub frameworks, peer-reviewed and working papers, vendor
documentation, practitioner blogs. Read on 2026-07-30.

**A warning about the sources.** Search for "best trading framework 2026" and
most of what comes back is SEO content with invented benchmark numbers. Claims
below are graded:

| Grade | Meaning |
|---|---|
| **[P]** | Peer-reviewed or a working paper by a named author with a method section |
| **[V]** | Vendor documentation — authoritative for that vendor, and only that |
| **[B]** | Practitioner blog or curated list — a lead, not evidence |
| **[?]** | Could not verify; do not act on without checking |

Nothing marked **[B]** or **[?]** should change a parameter in this repo
without independent confirmation.

---

## 1. Where this system already sits

Worth stating plainly before recommending anything, because several
"improvements" the landscape suggests are things already done here, and one of
the genuine strengths would be *destroyed* by adopting a mainstream framework.

**Ahead of the open-source median:**

* **Data quality.** `data/quality.py` — excursion, terminal/leading stub, and
  recycled-ticker masks — has no equivalent in Backtrader, VectorBT, Zipline, or
  Freqtrade. Those frameworks assume the vendor is right. The finding behind
  that module (a momentum ranker *selects for* corrupt bars; 0.07% bad data
  dominated a 13,886-symbol backtest) is not addressed anywhere in the surveyed
  surface.
* **Crash recovery.** A write-ahead intent journal with deterministic
  `client_order_id`, venue-as-truth reconciliation, and a `SIGKILL` test at both
  dangerous instants. NautilusTrader offers optional Redis state persistence
  [V]; nothing surveyed offers a tested kill-and-recover gate.
* **Selection discipline.** Plateau-over-peak with a median neighbourhood
  statistic, plus deflated Sharpe. Most frameworks ship a naive `argmax`.

**Behind the median:**

* One backtest path, no combinatorial paths, no PBO.
* No portfolio-level volatility target.
* No live venue adapter at all.
* Backtest and live are **two separate implementations** of position management.

That last one is the single largest architectural gap and section 4 is about it.

---

## 2. Frameworks — and why not to migrate

| Project | Status | Verdict here |
|---|---|---|
| [NautilusTrader](https://nautilustrader.io/) | Active, Rust core + Python API [V] | **Borrow ideas, not the code.** Its headline property — identical strategy code in backtest and live — is exactly the gap in section 4. Migrating would mean discarding `data/quality.py` and the journal, which are the two best things here |
| [LEAN / QuantConnect](https://github.com/QuantConnect/Lean) | Active, C# core [B] | No. Cloud-first, and self-hosting trades one ops burden for a larger one |
| [pysystemtrade](https://github.com/robcarver17/pysystemtrade) | Active; maintenance moved to a two-owner org in 2026 [B] | **Read it, don't use it.** Futures/IBKR-shaped. Its production docs are the best free writing on running a systematic book alone, and its config layering (project defaults → private → per-system) is a pattern worth copying |
| [VectorBT](https://github.com/polakowo/vectorbt) | Active, open-core [B] | Possibly useful for parameter sweeps only. Fill modelling is simplified, so nothing it produces is evidence |
| Backtrader / Zipline | Effectively unmaintained [B] | No |
| [Freqtrade](https://www.freqtrade.io/) | Active, crypto-only, GPL-3.0 [V] | No. GPL, OHLCV-only, and the one tested crypto strategy here loses money anyway. Its **protections** concept — time-boxed trading halts per pair or globally — is worth stealing as an idea |

The curated "best-of" lists are not usable: `merovinh/best-of-algorithmic-trading`
currently tracks 43 entries of which **zero** are backtesting engines and zero
are live bots — it is now mostly books and YouTube channels. Treat these rankings
as dead.

**Conclusion: do not migrate.** Import four specific ideas — backtest/live
parity as one code path, explicit fill and latency models, protections, and
layered config.

---

## 3. Research validity — the highest-leverage gap

The largest risk to a $200 account run for years is not a bug; it is deploying a
strategy that was never real. Three techniques exist here that this repo does
not have, in order of value.

### 3.1 Combinatorial Purged Cross-Validation + PBO **[P]**

Walk-forward produces **one** out-of-sample path. One path gives a point
estimate and no distribution, so it cannot support a false-discovery rate, a
family-wise error rate, or a probability of backtest overfitting.

CPCV splits the history into N groups, trains on every combination of N−k, and
stitches the held-out blocks into **many** chronology-respecting paths — with
the same purging and embargo already implemented in `research/walkforward.py`.

* Arian, Norouzi & Seco (2024), *Backtest overfitting in the machine learning
  era* [P] compare K-Fold, Purged K-Fold, Walk-Forward and CPCV in a synthetic
  environment where ground truth is known. CPCV shows the lowest PBO and the
  best DSR statistic; **walk-forward specifically underperforms on false-discovery
  prevention**, with higher temporal variability.
* Bailey, Borwein, López de Prado & Zhu, *The Probability of Backtest
  Overfitting* [P] define PBO as the probability that the in-sample-optimal
  configuration underperforms the out-of-sample median, estimated by
  combinatorially symmetric cross-validation. Model-free and non-parametric.

**Fit here:** `make_folds` already purges and embargoes. `select_plateau`
already ranks candidates. CPCV is a different fold generator plus a path
reconstructor; PBO is the IS/OOS rank-pair logic over the same fold set. The
existing `deflated_sharpe` gets a genuinely estimated `trial_sharpe_variance`
across paths instead of across a single sweep.

**Half built** as `quantx.research.trials` and `scripts/trials.py`. The variance
is now measured rather than defaulted, and — the part that mattered more —
`n_trials` is counted off disk instead of being supplied from memory. `RunStore`
had been recording every experiment under a digest of its parameters, and
appending to a per-run `history.jsonl` on each save, all along; it simply was
not being read as a trial ledger. A trial is a distinct `(run_id, commit)` pair,
which counts a re-run under changed code as the extra look it is. Measured on
the four stored small-account runs: variance 0.0011, `E[max | no edge]` 0.034 —
so at n=4 the correction is nearly nothing, which is the honest answer and also
the point. The number starts to bite in the hundreds, which is exactly where an
automated search would put it.

The remaining half is what the paper actually asks for: variance across CPCV
*paths* rather than across saved runs. The ledger is the input that was missing;
the path reconstructor still is. And the count is a **floor** — a backtest run
in a notebook and never saved is invisible to it.

Reference implementation to read, not vendor: `eslazarev/purged-cross-validation`
(`purgedcv`), which implements purge, embargo, `PurgedKFold`,
`CombinatorialPurgedCV`, `reconstruct_paths`, PSR, DSR, and minimum track record
length against the scikit-learn splitter protocol [B].

### 3.2 Monte Carlo permutation testing **[P/B]**

Masters' MCPT: take log returns, permute them to destroy structure while
preserving distribution, re-run **the entire pipeline**, and compare the real
statistic against the permuted distribution.

Two reasons this matters more here than in most codebases:

1. It tests the **whole pipeline**, including the cross-sectional ranker and the
   quality masks. A look-ahead bug that survives walk-forward — because the leak
   is present in both train and test — dies here, because permutation destroys
   the thing being leaked.
2. It is non-parametric, so it makes no normality assumption about a trade
   distribution that is emphatically not normal.

Practical notes from the practitioner literature [B]: 1,000 permutations is a
floor and 10,000 is needed for p < 0.001; permuting close-to-close preserves
intrabar structure, and full-bar permutation is the stricter test. Expect a high
failure rate — that is the point.

**Caveat [P]:** MCPT on the single best strategy does not fix multiple
comparisons. White's Reality Check (2000) or the Romano–Wolf (2005) step-down
procedure test the best of a family; Romano–Wolf is more powerful than
Bonferroni because it uses the permutation distribution's correlation structure.
Deflated Sharpe is the parametric equivalent already implemented here.

### 3.3 Embargo sized to the holding period

Positions here are held for months. `walk_forward`'s embargo needs to be at
least the maximum holding period, or a training window can contain the resolution
of a trade whose entry sits in the test window. Worth an explicit audit against
`avg_days_held` — this is a five-line check with a real chance of finding
something.

---

## 4. Backtest/live parity — the architectural gap

`research/portfolio.py` simulates position management. `execution/cycle.py`
performs it. They are two implementations of the same logic, and they will
diverge — silently, and in the direction that flatters the backtest.

This is precisely what NautilusTrader is built around and what QuantConnect
markets as "change one line to go live" [V]. The idea is worth taking even though
the frameworks are not:

```
strategy(bars, params) -> target weights        # one function, no I/O
        │
        ├── research: portfolio simulator consumes targets
        └── live:     TradingCycle consumes the same targets
```

The deferred strategy→targets bridge is this. The completion test is a **replay
gate**: run the live path over historical bars against a mock broker, and assert
the resulting equity curve matches the backtest to within a stated tolerance.
That is also the month 4+ phase gate already written down — *"does live signal
generation match a backtest replay of the same day, exactly?"*

Blocking dependency, already identified: per-position trailing-stop high-water
state must persist and replay identically. It belongs in the journal, not in
memory.

---

## 5. Portfolio construction and signals

### 5.1 Volatility targeting **[P]** — the best-evidenced improvement available

Sizing here is per-trade ATR percent-risk with a percent-of-equity cap. There is
no **portfolio-level** volatility target. The trend literature is unusually
consistent that this is where the risk-adjusted return comes from:

* Hurst, Ooi & Pedersen, *A Century of Evidence on Trend-Following Investing*
  (AQR) [P] — 1/3/12-month TSMOM across 67 markets, 1880–2016, positions scaled
  so the **combined portfolio** targets 10% annualised ex-ante volatility.
* Baltas & Kosowski, *Demystifying Time-Series Momentum Strategies* [P] —
  performance depends heavily on the efficiency of the volatility estimator.
* Sepp & Lucic, *The Science and Practice of Trend-Following Systems* (2025,
  SSRN 3167787; arXiv 2607.19497) [P] — classifies systems as European /
  American / TSMOM and derives an exact relationship between P&L, autocorrelation
  and drift for EWMA-filtered systems. Practical consequence: trend profits track
  **long-horizon** autocorrelation even when short-horizon returns mean-revert,
  and longer lookbacks benefit from the *square* of drift.

The kill switch is currently a step function (reduce → halt → flatten). A
continuous volatility scalar has no cliff, degrades gracefully, and composes with
the switch rather than replacing it. Keep the switch as the floor.

### 5.2 Yang–Zhang volatility instead of close-to-close

`strategies/indicators.py:historic_volatility` is close-to-close. Baltas &
Kosowski [P] find the Yang–Zhang range estimator optimal for TSMOM efficiency.

This is a **direct hit on System 4**, which *ranks* on volatility: a more
efficient estimator changes the ranking, not just a reported number. OHLC is
already stored, so this is a contained change with a measurable effect. Test it
as a hypothesis under the section 3 machinery, not by eyeballing the CAGR.

### 5.3 Signal construction — turnover matters twice here

Baltas & Kosowski [P] find linear-trend-fitted signals dominate the naive
sign-of-past-return rule on **both** out-of-sample performance and turnover, and
that momentum is strongest at monthly rebalancing.

Turnover is doubly load-bearing in this project because of the Swiss Circular 36
safe harbour (holds ≥ 6 months, turnover < 5×). A signal that improves returns
*and* cuts turnover improves the after-tax result twice. See section 7.1.

### 5.4 Systems 1 and 4 — measured, and the prediction was wrong

Man Group's multi-strategy work [B] makes a point that lands directly here: risk
budgeted per *strategy* rather than per *cluster* concentrates silently — two
value strategies and one trend strategy at 25% each is 50% value. Groups are
formed by clustering on correlations of short-horizon returns.

Bensdorp System 1 (long trend, high momentum) and System 4 (long trend, low
volatility) are both long-only US equity trend. They are one cluster wearing two
names, and the diversification benefit is likely near zero. *Revisiting the
Structure of Trend Premia: When Diversification Hides Redundancy*
(arXiv:2510.23150) [P] argues this generally.

The prediction from that reasoning was that Systems 1 and 4 would be one cluster
wearing two names. **It was wrong, and `scripts/correlation.py` is what settled
it.** Measured over the full universe, 1995–2019:

| | System 1 | System 4 | 50/50 |
|---|---|---|---|
| CAGR | 14.62% | 12.05% | 13.51% |
| max drawdown | −50.84% | −21.72% | −42.37% |
| volatility | 22.1% | 12.9% | 15.2% |
| MAR | 0.29 | **0.55** | 0.32 |

| | |
|---|---|
| daily return correlation | 0.470 |
| **monthly return correlation** | **0.308** |
| S1 position-days also held by S4 | 0.3% |
| diversification ratio | 1.152 |

They are genuinely different systems. The reason is visible in the overlap: one
ranks by *high momentum* and the other by *low volatility*, which select almost
disjoint books — **0.3% shared position-days**. Sharing a universe, a direction
and a regime filter turns out not to be enough to make two systems one bet.

Two things follow that were not obvious before measuring:

* **Equal-capital 50/50 is the worst of the three.** It earns less than System 1
  and draws down more than twice as deep as System 4. The diversification is
  real but modest (1.15), and it is not worth buying at that price.
* **System 4 dominates on MAR — 0.55 against 0.29** — which independently
  supports the earlier choice of a 20% drawdown limit on System 4 alone.

The correlation is low enough to budget separately, so the remaining question is
*weights*, not *whether*. Equal **risk** rather than equal capital is the
obvious next thing to measure.

---

## 6. Execution

### 6.1 Live venue: Alpaca, with fractional as a hard requirement **[V]**

At $200, fractional trading is not a convenience. A single share of a typical
momentum name can exceed a whole sector allocation, and the existing whole-lot
sizing has already been observed to silently produce a flat equity curve.

Verified from Alpaca's own documentation:

| Property | Value | Consequence here |
|---|---|---|
| `client_order_id` | Client-supplied, unique, returned on the order object | The `ids.py` scheme maps straight onto it. Idempotency design is already correct |
| Fractional granularity | To 9 decimals; minimum $1.00 notional | `lot_size` becomes `1e-9` for fractionable assets, `1` otherwise — per asset, not global |
| `qty` vs `notional` | Mutually exclusive; sending both is a 400 | Pick one at the API boundary |
| Notional orders | **Cannot be replaced.** Any PATCH is rejected | Cancel-and-resubmit is the only amend path. Affects reconciliation |
| Time in force | `day` only for fractional | No GTC resting orders. Every unfilled order must be re-decided next cycle |
| Asset eligibility | `fractionable` boolean per asset | Must be checked pre-trade, not assumed |
| Bracket / OCO | Not supported with fractional | **Stops must be managed by this process**, not left resting at the venue |

That last row looked like the expensive one. **Measured, it is free — and then
some.** `scripts/test_c.py --evaluated` reruns both systems with the stop checked
at the close and executed at the next open, which is what a venue that will not
hold a resting stop forces:

| | S1 resting | S1 **evaluated** | S4 resting | S4 **evaluated** |
|---|---|---|---|---|
| CAGR | 14.62% | **19.94%** | 12.05% | **12.11%** |
| max drawdown | −50.84% | **−41.45%** | −21.72% | **−21.19%** |
| expectancy | 0.20R | **0.31R** | 1.36R | **1.76R** |
| trades | 637 | 477 | 421 | 328 |
| median hold | 54d | **77d** | 19d | **37d** |
| worst turnover | 7.61× | **6.81×** | 10.05× | **6.94×** |

Every column improves. The mechanism is whipsaw: a resting stop is hit by the
intraday *low*, so a wick through the level closes a position that recovers by
the close. Checking the close ignores the wick, and the ~25% of trades that
disappear are noise exits. Fewer trades also means lower costs, longer holds and
less turnover.

Two consequences beyond execution. System 1 moves from 14.62% to 19.94% against
a published 22.52%, so the *faithful* implementation of the book's rule was a
large part of its shortfall. And both systems move materially toward the
Circular 36 criteria in §7.1 — still outside, but System 4's worst turnover
falls from 10.05× to 6.94× and its median hold nearly doubles.

**So this is no longer a constraint to work around; it is the policy to prefer.**
It would be the right choice on a venue that offered resting stops. Caveat: one
backtest per policy, not a significance test — the permutation runs should be
repeated under ``EVALUATED`` before this is treated as settled.

Retail-broker caveat not in the vendor docs: at this account size the PDT rule is
irrelevant for a months-holding system, but cash-account settlement is not.

### 6.2 Order type: marketable limit, not market **[P]**

Anand, Samadi, Sokobin & Venkataraman, *Retail Limit Orders*, Review of Finance
— 19 US retail brokers, implementation-shortfall methodology (Perold 1988)
capturing both effective spread on the filled portion *and* opportunity cost on
the unfilled portion:

* Retail limit orders cost **~10 bp less** than comparable marketable orders,
  and the advantage **widens when spreads are wide and volatility is high**.
* Average fill rate **65%**; even orders placed well behind the quotes fill ~50%.
* Robust to stock, time-of-day, size, direction and broker fixed effects.

The asymmetry is what makes this attractive here. For a system holding for
months, a missed fill costs almost nothing — the position is re-decided tomorrow
on a signal that is still valid. 10 bp per trade against a strategy trading a few
times a year per name is a material fraction of expected edge.

**Prerequisite:** partial fills across multiple cycles. `OrderState.PARTIAL`
already exists and `remaining` is already computed, so the state machine is
ready; the cycle logic is not.

### 6.3 Measure realised slippage and feed it back

Backtest costs are currently assumed. The most common cause of live/backtest
divergence is a cost model nobody ever checked.

Record, per fill: decision price, submission time, fill price, fill time. The
difference is realised implementation shortfall. After a few dozen fills, replace
the assumed cost constant with the measured distribution and re-run the gates.
This is cheap — the journal already stores fills — and it converts the single
largest unknown into a number.

### 6.4 Pre-trade data freshness gate

`index_above_sma` now raises on a short benchmark, which caught the stale
BTC/USDT bug. There is no equivalent runtime assertion that *today's* bar is
actually today's. A trend system fed a stale bar does not error; it silently
trades yesterday's signal. Assert bar recency before the decision step, and
refuse to trade rather than trade blind — the same reasoning as §5 of the runbook.

---

## 7. Usability and operations

### 7.1 Make the tax constraint a first-class gate metric

Circular 36's safe harbour — holds ≥ 6 months, turnover < 5× — is a **hard
constraint on the strategy**, not paperwork. It is currently carried in the
operator's head.

Nothing in the surveyed landscape does this — it is specific to this
jurisdiction and this operator, and it is probably the highest usability return
in this document.

**Built** as `quantx.research.tax`, and it found something immediately. Both
systems are **far outside** the safe harbour, and not marginally:

| | System 1 | System 4 | limit |
|---|---|---|---|
| worst annual turnover | 7.61× | 10.05× | 5× |
| years breached | 1999, 2000, 2018 | 1999, 2000, 2006, 2018 | none |
| exits held ≥ 6 months | 16.5% | 19.2% | all |
| **median** hold | 54 days | 19 days | — |
| *mean* hold | 114 days | 162 days | — |

The mean-versus-median gap is the whole finding, and it is why this could not
have been spotted from the existing metrics. Test C reports a **114-day average
hold** for System 1 and passes a "multi-month holds" check on it. The median is
**54 days**. A trend system cuts losses fast and lets a few winners run for
years, so the mean is dragged upward by the tail while the *typical* exit — the
one the tax criterion asks about — happens inside two months.

Reading the average hold as evidence of a long-holding system was a mistake, and
it was a comfortable one to make because the number is the one Bensdorp
publishes.

This does not make the systems unusable; it moves them from "automatically
inside the safe harbour" to "a question for a fiduciary". But that is a decision
to take deliberately, which is exactly what an unmeasured constraint prevents.

### 7.2 Metrics that are missing

`PerformanceSummary` has total return, CAGR, max DD, DD duration, Sharpe, MAR,
win rate, win/loss, trades, costs, final equity. Absent and standard:

| Metric | Why |
|---|---|
| Sortino | Trend return distributions are right-skewed; Sharpe penalises the upside tail that trend exists to capture |
| Expectancy in R | The unit position sizing is expressed in. Already a stated project metric |
| Annual turnover | §7.1 |
| Time in market / average exposure | A 20% CAGR at 30% exposure is a different system from one at 100% |
| Rolling 12-month Sharpe | Point estimates hide regime dependence |
| Per-year return table | The single most useful diagnostic per unit of screen space |

### 7.3 Do **not** build a Prometheus/Grafana stack

The landscape recommends metrics/logs/traces via Prometheus + Grafana, with
Streamlit for research reporting [B]. For a fleet of services that is right. For
one `systemd` oneshot timer firing once a day it is a second system to operate,
with its own failure modes, monitoring a system that runs for seconds.

The correct retail answer is what already exists — Telegram digest plus
`quantx status` — with two cheap additions:

1. Write each cycle's digest to `state/reports/YYYY-MM-DD.md` as a durable audit
   trail independent of the log.
2. If a visual view is ever wanted, a read-only Streamlit page over the journal
   SQLite. Read-only, and never in the order path.

### 7.4 Config layering

pysystemtrade's three-layer config — project defaults, private config, per-system
config [B] — is the pattern to copy when a second strategy goes live. Not urgent
at one system; painful to retrofit at four.

---

## 8. Data and performance

`research/panel.py` is pandas over Parquet. The 2026 consensus stack is Parquet
storage → DuckDB as query layer → Polars for transformation → pandas for the
last mile [B].

Credible speedups on rolling operations are roughly 2–10×; the 72× figures in
circulation come from content-farm posts with no reproducible method **[?]** and
should be ignored.

**Recommendation: do not rewrite.** The engine is not the bottleneck — research
throughput is bounded by thinking. One contained change is worth it: use DuckDB
to query the Parquet store directly for ad-hoc universe questions, which avoids
loading a 13,886-symbol panel into memory to answer a question about six symbols.
Keep pandas in the engine, where the code is correct and tested.

Revisit only if section 3.1 lands and CPCV turns single backtests into hundreds
of paths — at that point compute genuinely becomes the constraint, and the right
answer is probably parallelism rather than a different dataframe library.

### Point-in-time universe data

Norgate is the most-cited source for historically accurate index constituents
plus delisted securities [B], but it is a Windows-installed proprietary database
and locks on subscription lapse. EODHD exposes historical constituents through
the fundamentals endpoint (`GSPC.INDX` with `HistoricalTickerComponents`) —
a two-step, REST-native workflow [V]. Given the existing EODHD subscription and
the retention constraint, staying on EODHD and reconstructing membership from
that endpoint is the sane path.

---

## 9. Explicitly rejected

| Idea | Why not |
|---|---|
| Migrate to NautilusTrader / LEAN | Discards the two strongest components (quality masks, journal) to gain one property that can be built directly — §4 |
| Freqtrade / FreqAI | GPL-3.0, OHLCV-only, crypto-only; the one tested crypto strategy loses money |
| Hummingbot | Market making. A different business requiring capital, latency and inventory risk this system does not have |
| ML factor models / deep RL | The measured constraint is data quality and validity, not model capacity. Adding parameters to an under-validated pipeline makes the section 3 problem worse |
| LLM anywhere in the order path | Standing rule. Non-negotiable |
| Prometheus + Grafana | §7.3 |
| Polars/DuckDB rewrite | §8 |

---

## 9b. The decision: trade System 4 alone

Recorded here because it is the conclusion the rest of this document was
gathering evidence for, and because `run_cycle.TRADED_SYSTEM` points at it.

**Both systems clear a fair null.** Drift-neutral permutation, `EVALUATED`
stops, 1,686 symbols, 200 permutations, Sharpe as the statistic:

| | observed | null median | null max | beat or matched | p |
|---|---|---|---|---|---|
| System 1 | 0.8957 | 0.2041 | 0.5362 | 0 / 200 | ≤ 0.005 |
| System 4 | 0.9005 | −0.2514 | 0.2050 | 0 / 200 | ≤ 0.005 |

So significance does not decide it. Two things do.

**System 1's record is largely the late 1990s.** From 2001 its CAGR falls
19.94% → 10.34% and its MAR 0.48 → 0.26. System 4 barely moves: 12.37% →
11.22%, MAR 0.58 → **0.63**, i.e. slightly *better* outside the window that
produced its headline numbers.

**Every blend scores below System 4 alone.**

| MAR | full history | from 2001 |
|---|---|---|
| System 1 | 0.48 | 0.26 |
| System 4 | **0.58** | **0.63** |
| equal-risk (35/65) | 0.49 | 0.44 |
| 50/50 | 0.48 | 0.38 |

`scripts/correlation.py` prints a verdict of "distinct enough to budget
separately", on a diversification ratio of 1.14–1.16. That verdict measures
*volatility*, and volatility does diversify between these two. Drawdown does
not: both are long-only equity and they fall together. The ratio is not wrong,
it is answering a different question than the one that decides an allocation.

Note also that System 1's null distribution sits far higher (median 0.204
against System 4's −0.251). A randomly permuted panel earns a positive Sharpe
under System 1's ranking, so System 1 needs a larger raw number to say the same
thing — consistent with everything above.

**The tax constraint binds regardless.** Post-2000 turnover stops breaching
Circular 36 (worst 4.69× and 4.37× against the 5× limit; the 1999–2000 breaches
were a dot-com artefact), but the six-month holding criterion fails badly —
26% of exits held 6m+, median hold 45–80 days. Circular 36 requires *all*
criteria, so the safe harbour is unavailable either way. Anyone trading these
systems from Switzerland should plan on not having it; that is a conversation
for a fiduciary, not a parameter to tune.

---

## 10. Priority

Ordered by expected value, not by effort.

**Done**

| | Where |
|---|---|
| MCPT over the whole pipeline (§3.2) | `quantx.research.permutation`, `scripts/permutation_test.py` |
| S1/S4 correlation (§5.4) | `scripts/correlation.py` — answer: **distinct**, prediction was wrong |
| Turnover and holding-period measurement (§7.1) | `quantx.research.tax` — answer: **both outside the safe harbour** |
| Strategy→targets bridge (§4) | `quantx.strategies.targets`, `quantx.execution.plan` |
| Replay gate (§4) | `tests/test_parity.py` — caught a real divergence on its first run |
| Persist trailing-stop state (§4) | `OrderJournal.save_positions` / `.positions` |

**Now — validity, before more capital or more strategies**

1. CPCV + PBO alongside walk-forward (§3.1)
2. ~~Audit embargo against actual holding period (§3.3)~~ — done, and it was
   silently halving the walk-forward record
3. ~~Equal-**risk** rather than equal-capital weights across S1 and S4 (§5.4)~~
   — measured, and the answer was to drop System 1 (§9b)

**Next — before live money**

4. ~~Wire `run_cycle.py` to `SystemPlanner`~~ — done, gated by
   `tests/test_parity.py`
5. ~~Decide the stop policy against a measured cost (§6.1)~~ — `EVALUATED` wins
   on every metric and is now the default

**Then — live**

6. ~~Alpaca adapter with fractional support~~ — written, but **never rehearsed
   against the network**; there is no account yet (RUNBOOK §4b)
7. Marketable limit orders with multi-cycle partial fills (§6.2)
8. Realised slippage measurement feeding back into the cost model (§6.3)
9. ~~Pre-trade bar freshness gate (§6.4)~~ — done, `check_freshness`

**Ongoing**

10. Portfolio volatility target beneath the kill switch (§5.1)
11. Yang–Zhang volatility, tested as a hypothesis (§5.2)
12. Missing metrics and per-cycle report files (§7.2, §7.3)

---

## Sources

Papers and working papers **[P]**

- Bailey, Borwein, López de Prado & Zhu — [The Probability of Backtest Overfitting](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf)
- Bailey & López de Prado — [The Deflated Sharpe Ratio](https://www.researchgate.net/publication/286121118_The_Deflated_Sharpe_Ratio_Correcting_for_Selection_Bias_Backtest_Overfitting_and_Non-Normality)
- Arian, Norouzi & Seco — [Backtest Overfitting in the Machine Learning Era](https://papers.ssrn.com/sol3/Delivery.cfm/SSRN_ID4686376_code4361537.pdf?abstractid=4686376&mirid=1) ([published version](https://www.sciencedirect.com/science/article/abs/pii/S0950705124011110))
- Sepp & Lucic — [The Science and Practice of Trend-Following Systems](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=3167787) ([arXiv](https://arxiv.org/abs/2607.19497), [slides](https://artursepp.com/2025/06/22/the-science-and-practice-of-trend-following-systems-paper-and-presentation/))
- Baltas & Kosowski — [Demystifying Time-Series Momentum Strategies](https://www.returnstacked.com/academic-review/demystifying-time-series-momentum-strategies-volatility-estimators-trading-rules-and-pairwise-correlations/)
- Hurst, Ooi & Pedersen — [A Century of Evidence on Trend-Following Investing](https://alphaarchitect.com/time-series-momentum-aka-trend-following-the-historical-evidence/)
- [Revisiting the Structure of Trend Premia: When Diversification Hides Redundancy](https://arxiv.org/pdf/2510.23150)
- [TrendFolios: A Portfolio Construction Framework](https://arxiv.org/abs/2506.09330)
- Anand, Samadi, Sokobin & Venkataraman — [Retail Limit Orders](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=4964266) ([Review of Finance](https://academic.oup.com/rof/advance-article/doi/10.1093/rof/rfaf049/8277182), [working PDF](https://microstructure.exchange/papers/Retail%20Limit%20Orders%2004082025.pdf))
- Battalio et al. — [Do (Should) Brokers Route Standing Limit Orders?](https://mendoza.nd.edu/wp-content/uploads/2019/01/2017_fall_seminar_series_robert_battalio_paper.pdf)

Vendor documentation **[V]**

- [Alpaca — Fractional Trading](https://docs.alpaca.markets/us/docs/fractional-trading), [Placing Orders](https://docs.alpaca.markets/us/docs/orders-at-alpaca), [Python SDK request reference](https://alpaca.markets/sdks/python/api_reference/trading/requests.html)
- [Interactive Brokers — Fractional Trading](https://www.interactivebrokers.com/en/trading/fractional-trading.php), [Stock commissions](https://www.interactivebrokers.com/en/pricing/commissions-stocks.php)
- [NautilusTrader](https://nautilustrader.io/)
- [Freqtrade — Protections](https://www.freqtrade.io/en/2024.1/includes/protections/), [Hyperopt](https://www.freqtrade.io/en/stable/hyperopt/)
- [EODHD — survivorship-bias-free analysis](https://eodhd.com/financial-academy/financial-faq/survivorship-bias-free-financial-analysis)

Code and practitioner sources **[B]**

- [purgedcv — purged / combinatorial CV](https://github.com/eslazarev/purged-cross-validation)
- [pysystemtrade](https://github.com/robcarver17/pysystemtrade)
- [Man Group — Building a Multi-Strategy Portfolio](https://www.man.com/insights/building-a-multi-strategy-portfolio)
- [Timothy Masters MCPT — practitioner writeup](https://www.susanpotter.net/quant/monte-carlo-permutation-tests-strategy-significance/)
- [Concretum — survivorship-bias-free database with Norgate](https://concretumgroup.com/how-to-construct-a-survivorship-bias-free-database-in-norgate-using-python/)
- [Polars + DuckDB in-process analytics](https://www.opensourceforu.com/2026/03/polars-duckdb-the-new-power-combo-for-in-process-analytics/)
