/**
 * Shapes the backend actually returns.
 *
 * JSDoc rather than TypeScript so there is no compile step beyond what Vite
 * already does, but `checkJs` is on — these are enforced by `npm run check`,
 * not decoration. They exist because the API is the seam between two languages:
 * a renamed field in `quantx/web/app.py` is otherwise a blank panel at runtime
 * with nothing pointing at the cause.
 *
 * @typedef {object} Summary
 * @property {boolean} ok
 * @property {string[]} problems
 * @property {number|null} equity
 * @property {number|null} peak_equity
 * @property {number} drawdown
 * @property {string} state
 * @property {number} positions
 * @property {number} unresolved_orders
 * @property {string|null} last_cycle
 * @property {string|null} [venue]
 * @property {string|null} [system]
 * @property {boolean} [demo]
 * @property {{reduce:number, halt:number, flatten:number}} [limits]
 * @property {{settled:number, open:number, mean_bps:number, worst_bps:number, total_cash:number|null}} execution
 * @property {{n:number, win_rate:number, mean_return:number, total_pnl:number|null, mean_days:number, enough_to_infer:boolean}} trades
 *
 * @typedef {object} PositionRow
 * @property {string} symbol
 * @property {string} units
 * @property {string} entry_price
 * @property {string} stop
 * @property {string} high_water
 * @property {number} stop_distance
 * @property {number} days_held
 *
 * @typedef {object} BookRow
 * @property {string} symbol
 * @property {number} units
 * @property {number} entry_price
 * @property {number|null} price
 * @property {number} stop
 * @property {number} high_water
 * @property {number|null} stop_room
 * @property {number|null} unrealised
 * @property {number|null} value
 *
 * @typedef {object} Book
 * @property {BookRow[]} positions
 * @property {number} invested
 * @property {number|null} cash
 * @property {number|null} equity
 *
 * @typedef {object} ShortfallRow
 * @property {string} client_order_id
 * @property {string} cycle_id
 * @property {string} symbol
 * @property {string} side
 * @property {number} quantity
 * @property {number} planned_price
 * @property {number|null} fill_price
 * @property {number|null} shortfall_bps
 * @property {number|null} shortfall_cash
 * @property {string} planned_at
 * @property {string|null} filled_at
 *
 * @typedef {object} Execution
 * @property {{settled:number, open:number, mean_bps:number, worst_bps:number, total_cash:number|null}} summary
 * @property {ShortfallRow[]} rows
 *
 * @typedef {object} FunnelRow
 * @property {string} cycle_id
 * @property {string} at
 * @property {number} ranked
 * @property {number} slots_free
 * @property {number} taken
 * @property {number} already_held
 * @property {number} already_exiting
 * @property {number} no_quote
 * @property {number} no_usable_stop
 * @property {number} untradeable
 * @property {number} below_one_lot
 * @property {boolean} no_cash
 *
 * @typedef {object} TradeRow
 * @property {string} symbol
 * @property {string} quantity
 * @property {string} entry_at
 * @property {string} exit_at
 * @property {string} entry_price
 * @property {string} exit_price
 * @property {string} pnl
 * @property {number} return_pct
 * @property {number} days_held
 * @property {number|null} mfe
 * @property {number|null} mae
 * @property {string|null} exit_reason
 *
 * @typedef {object} ExitReasonRow
 * @property {string} reason
 * @property {number} n
 *
 * @typedef {object} CycleRow
 * @property {string} cycle_id
 * @property {string} at
 * @property {number|null} equity
 * @property {number} drawdown
 * @property {string} state
 * @property {number} positions
 * @property {number} entries
 * @property {number} exits
 * @property {number} submitted
 * @property {number} failed
 * @property {string|null} panel_last_bar
 * @property {number} duration_ms
 * @property {string} outcome
 * @property {string} halted
 *
 * @typedef {object} EquityPoint
 * @property {string} at
 * @property {number} equity
 *
 * @typedef {object} InstrumentRow
 * @property {string} symbol
 * @property {boolean} held
 * @property {number} [close]
 * @property {number} [change_pct]
 * @property {string} [last_bar]
 *
 * @typedef {object} Bar
 * @property {string} time
 * @property {number} open
 * @property {number} high
 * @property {number} low
 * @property {number} close
 * @property {number} volume
 *
 * @typedef {object} Point
 * @property {string} time
 * @property {number} value
 *
 * @typedef {object} Fill
 * @property {string} time
 * @property {string} side
 * @property {number} price
 * @property {number} quantity
 * @property {string} cycle
 *
 * @typedef {object} HeldPosition
 * @property {string} units
 * @property {number} entry_price
 * @property {string} entry_time
 * @property {number} stop
 * @property {number} high_water
 *
 * @typedef {object} InstrumentStats
 * @property {number} close
 * @property {number} change
 * @property {number} change_pct
 * @property {string} last_bar
 * @property {number|null} rsi4
 * @property {number|null} atr40
 * @property {number|null} volatility
 * @property {number|null} sma200
 * @property {boolean|null} above_trend
 * @property {boolean|null} volatility_in_band
 * @property {number[]} volatility_band
 * @property {number} [stop]
 * @property {number|null} [stop_room_pct]
 * @property {number|null} [unrealised_pct]
 *
 * @typedef {object} Instrument
 * @property {string} symbol
 * @property {Bar[]} bars
 * @property {Record<string, Point[]>} indicators
 * @property {Fill[]} markers
 * @property {HeldPosition|null} position
 * @property {InstrumentStats} stats
 */

export {};

/**
 * @typedef {object} Pick
 * @property {string} symbol
 * @property {'active'|'selling'|'closed'} status
 * @property {boolean} held  in the book right now
 * @property {string} added
 * @property {'you'|'ai'} source  where the idea came from; a person chose it either way
 * @property {string} note
 * @property {string|null} closed
 * @property {string|null} closed_reason
 */

/**
 * Measured from daily closes, by code. Percentages except close and usd_day.
 * @typedef {object} Facts
 * @property {string} symbol
 * @property {string} as_of
 * @property {number} close
 * @property {number|null} m1
 * @property {number|null} m6
 * @property {number|null} m12
 * @property {number|null} vs200
 * @property {number|null} vol
 * @property {number|null} high
 * @property {number|null} usd_day
 */

/**
 * @typedef {object} Suggestion
 * @property {string} symbol
 * @property {string} name
 * @property {string} why   the model's words
 * @property {string} risk  the model's words
 * @property {Facts} facts
 */

/**
 * @typedef {object} RecommendationRun
 * @property {string} when
 * @property {string} brief
 * @property {string} model
 * @property {string} summary
 * @property {Suggestion[]} choices
 * @property {{symbol: string, reason: string}[]} dropped
 */

/**
 * @typedef {object} Picks
 * @property {Pick[]} picks
 * @property {RecommendationRun|null} recommendation
 */
