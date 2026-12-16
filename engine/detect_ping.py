# 
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
# import time

from alerts.alert_payload import build_trade_alert
from alerts.execute import execute_trade_and_log, send_newyork_summary
from alerts.summary_alert import build_summary_alert
from data.market_data import filter_daily_candles
from data.models.candle import NY_TZ
from engine.initialization import initialize_ping
from framework.models.auction.engine.auction_engine import refresh_auction
from framework.models.compression import detect_compression
from framework.models.reversal_setup import check_for_reversal_setup_confirmation
from framework.models.sweep_validation import validate_sweeps
from framework.state.weekly_state import update_weekly_1h_structure
from helpers.additional_windows import SPECIFIC_WINDOWS
from helpers.date_time_helpers import to_ny_datetime
from helpers.liquidity_levels import add_1am_ob_mitigation_levels, add_8am_ib_fvg_levels, add_8am_ob_mitigation_levels, add_ib_ce_key_level, add_post_8am_mitigation_levels, get_liquidity_values, refresh_liquidity, reset_liquidity, update_compression_range_levels
from helpers.sessions import in_session
from helpers.swing_points import get_valid_swings
from helpers.time_windows import get_active_window, is_blocked_time
from logs.log_candidates import log_auction_status, log_test_initialize
from modules.imbalance_detector import detect_3m_imbalance_inside_ob_candle, detect_9am_fvg
from modules.ob_detector import detect_30m_order_block
from modules.smt_detector import detect_30m_swing_smt, detect_4h_smt, detect_7h_smt, detect_bearish_smt_key_levels, detect_bullish_smt_key_levels, detect_current_4h_smt, detect_current_7h_smt, detect_current_day_smt, detect_daily_smt, detect_daily_smt_precise, detect_htf_smt_liquidity, detect_htf_smt_precise, detect_short_term_smt, summary_smt, update_smt_context
from modules.sweep_detector import detect_30m_and_key_level_sweep, detect_key_liquidity_sweep, update_sweep_info, validate_candidate_sweep

def update_weekly_1h_structure_abs(nq_weekly_state, nq_weekly_1h_candles, es_weekly_state, es_weekly_1h_candles, current_30m_start_utc):
    nq_weekly_state = update_weekly_1h_structure(nq_weekly_state, nq_weekly_1h_candles)
    es_weekly_state = update_weekly_1h_structure(es_weekly_state, es_weekly_1h_candles)
    return nq_weekly_state, es_weekly_state

four_hour_close_markers = [
    (1, 30),
    (5, 30),
    (9, 30),
    (13, 30),
    (17, 30),
    (21, 30),
]

def detect_ping(
    runtime,
    candle_repo,
    contract_repo,
    candle_30m_nq,
    candle_30m_es,
    current_30m_start,
    start_up=False
    
):
    # Existing 30m strategy processing
    # Move the body of the existing backtest
    # 30m loop here.
    #
    # Do NOT change the strategy logic.
    
    last_closed_nq = candle_30m_nq
    last_closed_es = candle_30m_es
    last_closed_candle_timestamp = candle_30m_nq.timestamp
    print("\n=======================================")
    print("Last closed timestamp: ", last_closed_candle_timestamp)
    print("\n=======================================")
    # UTC converted timestamps for db queries
    current_30m_start_utc = current_30m_start.astimezone(timezone.utc)
    last_closed_candle_utc = last_closed_candle_timestamp.astimezone(timezone.utc)
    # dt = datetime.fromisoformat(last_closed_candle_timestamp)
    # dt_current = datetime.fromisoformat(current_30m_start)
    dt = last_closed_candle_timestamp
    dt_current = current_30m_start
    
    is_1h_candle_close = False
    is_4h_candle_close = False
    is_7h_candle_close = False
    is_daily_candle_close = False
    if dt.minute == 30:
        is_1h_candle_close = True
    if dt.hour in [21, 1, 5, 9, 13] and dt.minute == 30:
        is_4h_candle_close = True
    if dt.hour in [0, 7, 14] and dt.minute == 30:
        is_7h_candle_close = True
    if dt.hour == 18 and dt.minute == 00:
        is_daily_candle_close = True
    

    # if i == 1:
    if dt.hour == 18 and dt.minute == 0:
        # initialize runtime state
        initialize_ping(
            contract_repo=contract_repo,
            candle_repo=candle_repo,
            runtime=runtime,
            weekday=dt.weekday(),
        )
        log_test_initialize({"logging": ""})
        # update runtime state
    # ============================
    # code to run in every 30m loop
    # ============================
    # if i >= 1:
    # get completed 4h and 7h and 1d candle
   
    # 1d candle
    last_3_1d_nq=None
    last_3_1d_es=None
    
    # we have 1d candle built at last closed 16:30 candle
    if dt.hour in [18,] and dt.minute == 00:
        last_3_1d_nq = candle_repo.get_last_n(
            contract=runtime.nq_contract,
            timeframe=1440,
            end=last_closed_candle_utc if dt.hour == 18 else current_30m_start_utc,
            n=3,
        )
        last_3_1d_es = candle_repo.get_last_n(
            contract=runtime.es_contract,
            timeframe=1440,
            end=last_closed_candle_utc if dt.hour == 18 else current_30m_start_utc,
            n=3,
        )
    # start last closed 8am 30m candle, 
    # 7h candle
    last_3_7h_nq=None
    last_3_7h_es=None
    
    # start last closed 8am 30m candle, 
    # we have 7hr candle built at last closed 7:30 candle
    if is_7h_candle_close:
        last_3_7h_nq = candle_repo.get_last_n(
            contract=runtime.nq_contract,
            timeframe=420,
            end=last_closed_candle_utc if dt.hour == 18 else current_30m_start_utc,
            n=3,
        )
        last_3_7h_es = candle_repo.get_last_n(
            contract=runtime.es_contract,
            timeframe=420,
            end=last_closed_candle_utc if dt.hour == 18 else current_30m_start_utc,
            n=3,
        )
        
    # 4h candle
    last_3_4h_nq=None
    last_3_4h_es=None
    if is_4h_candle_close:
        last_3_4h_nq = candle_repo.get_last_n(
            contract=runtime.nq_contract,
            timeframe=240,
            end=last_closed_candle_utc if dt.hour == 18 else current_30m_start_utc,
            n=3,
        )
        last_3_4h_es = candle_repo.get_last_n(
            contract=runtime.es_contract,
            timeframe=240,
            end=last_closed_candle_utc if dt.hour == 18 else current_30m_start_utc,
            n=3,
        )

    # 1h candle
    last_3_1h_nq=None
    last_3_1h_es=None
    if is_1h_candle_close:
        last_3_1h_nq = candle_repo.get_last_n(
            contract=runtime.nq_contract,
            timeframe=60,
            end=last_closed_candle_utc if dt.hour == 18 else current_30m_start_utc,
            n=3,
        )
        last_3_1h_es = candle_repo.get_last_n(
            contract=runtime.es_contract,
            timeframe=60,
            end=last_closed_candle_utc if dt.hour == 18 else current_30m_start_utc,
            n=3,
        )
        
    nq_candles_3m_for_auction = candle_repo.get_last_n(
        contract=runtime.nq_contract,
        timeframe=3,
        end=current_30m_start_utc,
        n=40,
    )
    es_candles_3m_for_auction = candle_repo.get_last_n(
        contract=runtime.es_contract,
        timeframe=3,
        end=current_30m_start_utc,
        n=40,
    )
        
    # update auction engine with context and status
    refresh_auction(
        auction_engine=runtime.nq_auction_engine,
        candle_30m=last_closed_nq,
        ltf_candles=nq_candles_3m_for_auction,
        last_3_1h_candles=last_3_1h_nq,
        last_3_4h_candles=last_3_4h_nq,
        last_3_7h_candles=last_3_7h_nq,
        last_3_1d_candles=last_3_1d_nq,
    )
    refresh_auction(
        auction_engine=runtime.es_auction_engine,
        candle_30m=last_closed_es,
        ltf_candles=es_candles_3m_for_auction,
        last_3_1h_candles=last_3_1h_es,
        last_3_4h_candles=last_3_4h_es,
        last_3_7h_candles=last_3_7h_es,
        last_3_1d_candles=last_3_1d_es,
    )
    log_auction_status(
        last_closed_candle = last_closed_nq,
        smt_context = runtime.smt_context,
        es_auction_summary = runtime.es_auction_engine.status.h7summary(),
        
        nq_auction_summary = runtime.nq_auction_engine.status.h7summary(),
        
    )
    
    if dt.hour == 8:
        # print("nq auction engine status: ", runtime.nq_auction_engine.status.summary())
        print("nq auction engine status at 8am, commenting")
        
        
    # continue
    # if i == 2:
    # update weekly state a the end of new 1h candle
    nq_1h_candles = None
    es_1h_candles = None
    if dt_current.minute==0 and dt_current.hour !=18:
        
        nq_weekly_1h_candles = candle_repo.get_between(
            contract=runtime.nq_contract,
            timeframe=60,
            start=runtime.week_start_utc,
            end=last_closed_nq.timestamp.astimezone(timezone.utc),
        )
        es_weekly_1h_candles = candle_repo.get_between(
            contract=runtime.es_contract,
            timeframe=60,
            start=runtime.week_start_utc,
            end=last_closed_nq.timestamp.astimezone(timezone.utc),
        )
        update_weekly_1h_structure_abs(nq_weekly_state = runtime.nq_weekly_state, nq_weekly_1h_candles=nq_weekly_1h_candles, es_weekly_state=runtime.es_weekly_state, es_weekly_1h_candles=es_weekly_1h_candles, current_30m_start_utc=current_30m_start_utc)
        if dt_current.hour >=2 and dt_current.hour < 10:
            runtime.es_london_market_context.update_market_phase(runtime.es_weekly_state, last_closed_nq.timestamp)
            runtime.nq_london_market_context.update_market_phase(runtime.nq_weekly_state, last_closed_nq.timestamp)

    # if i >= 3:
    
    print("\n---------------------------")
    
    # update weekly context at formation of new 1hr candle
    # weekly_context.update(candle_1h) 
    # weekly_context.update_cisd(prev, current)
    # weekly_context.update_fvg(c1, c2, c3)
    # prifile = weekly_context.infer_profile()
    # reset setup candidates at the start of each 7h window
    window_name = get_active_window(current_30m_start)
    
    # TODO: revisit and check again. candidates reset
    # resetting candidates after alerts are sent at window change
    if window_name != runtime.current_window:
        print("🔄 New window detected:", window_name)
        # reset only candidates whose alert is sent when a new window starts
        # dont reset active candidates    
        if runtime.nq_buy_candidate.alert_sent:
            runtime.nq_buy_candidate.reset()
        if runtime.nq_sell_candidate.alert_sent:
            runtime.nq_sell_candidate.reset()
        if runtime.es_buy_candidate.alert_sent:
            runtime.es_buy_candidate.reset()
        if runtime.es_sell_candidate.alert_sent:
            runtime.es_sell_candidate.reset()
        runtime.current_window = window_name

    print("Current window:", runtime.current_window)
    # previous 30m candle just closed
    # last_closed_nq = nq_30m[i - 1]
    # last_closed_es = es_30m[i - 1]

    print("current 30m boundary at: ", current_30m_start)
    print("NQ Last closed:", last_closed_nq.timestamp, "| Open: ", last_closed_nq.open, "| Low: ", last_closed_nq.low, "| High: ", last_closed_nq.high, "| Close: ", last_closed_nq.close)
    print("ES Last closed:", last_closed_es.timestamp, "| Open: ", last_closed_es.open, "| Low: ", last_closed_es.low, "| High: ", last_closed_es.high, "| Close: ", last_closed_es.close)
    # print("current 30m boundary at:", current_30m_start)

    # is_post_1AM_IB = in_session(current_30m_start, 2, 0, 8, 0)

    # is_post_8AM_IB = in_session(current_30m_start, 9, 0, 15, 0)
    is_post_1AM_IB = in_session(  
        current_30m_start,
        SPECIFIC_WINDOWS["post_1AM_IB"],
    )
    
    is_post_8AM_IB = in_session(
        current_30m_start,
        SPECIFIC_WINDOWS["post_8AM_IB"],
    )

    # section to update context after the end of prev candle to current last closed candles
    if dt.hour == 9 and dt.minute == 00:
        # add 8am IB CE as key level for migration structures
        # at this point in loop, last closed 8:30 candle is not processed to store ib8
        # so adding ib8 ce as key level to liquidity levels for migration structures
        # at the beginning of next candle before processing it
        add_ib_ce_key_level(structure_data=runtime.nq_ny_market_context, liquidity_levels=runtime.liquidity_nq)
        add_ib_ce_key_level(structure_data=runtime.es_ny_market_context, liquidity_levels=runtime.liquidity_es)
        # add mitigation level from ny am structure
        add_post_8am_mitigation_levels(structure_data=runtime.nq_ny_market_context, liquidity_levels=runtime.liquidity_nq)
        add_post_8am_mitigation_levels(structure_data=runtime.es_ny_market_context, liquidity_levels=runtime.liquidity_es)
        # add compression levels from nyam structure to liquidity objects
        
        
        
    
    # update currest_session for i=0, 1, 2 
    # this block is not required as we can update session and 7h builder candles
    # from 18:00 and in each 30m loop
    # if (i == 3):
    # if dt.hour == 19 and dt.hour == 30:
        # nq_current_session_high = max(nq_30m[0]["high"], nq_30m[1]["high"], nq_30m[2]["high"])
        # nq_current_session_low = min(nq_30m[0]["low"], nq_30m[1]["low"], nq_30m[2]["low"])
        # TODO: remove - we are storing current day session high and low in market context
        # nq_current_session_high = max(nq_30m[0]["high"], nq_30m[1]["high"], nq_30m[2]["high"])
        # nq_current_session_low = min(nq_30m[0]["low"], nq_30m[1]["low"], nq_30m[2]["low"])
        # es_current_session_high = max(es_30m[0]["high"], es_30m[1]["high"], es_30m[2]["high"])
        # es_current_session_low = min(es_30m[0]["low"], es_30m[1]["low"], es_30m[2]["low"])
        # update 18:00 candle with the initial 3 candles
        # nq_seven_hour_builder.update(nq_30m[0])
        # nq_seven_hour_builder.update(nq_30m[1])
        # nq_seven_hour_builder.update(nq_30m[2])
        # print("nq 7h before: ", nq_seven_hour_builder.candles["6PM"].values())
        
        # nq_seven_hour_builder.candles["6PM"].ib_high = 29283.75
        # nq_seven_hour_builder.candles["6PM"].ib_low = 29110
        # nq_seven_hour_builder.candles["6PM"].ib_open = 29135
        # nq_seven_hour_builder.candles["6PM"].ib_close = 29232.75
        # nq_seven_hour_builder.candles["6PM"].ib_ce = (29110+29283.75)/2
        # es_seven_hour_builder.update(es_30m[0])
        # es_seven_hour_builder.update(es_30m[1])
        # es_seven_hour_builder.update(es_30m[2])
        # print("es 7h before: ", es_seven_hour_builder.candles["6PM"].values())                   
        # es_seven_hour_builder.candles["6PM"].ib_high = 7435
        # es_seven_hour_builder.candles["6PM"].ib_low = 7408.5
        # es_seven_hour_builder.candles["6PM"].ib_ce = (7408.5+7435)/2
        # nq_seven_hour_builder.candles["6PM"].ib_open = 7410
        # nq_seven_hour_builder.candles["6PM"].ib_close = 7429
        # nq_market_context.update_session_range(nq_30m[0]["high"], nq_30m[0]["low"], nq_30m[0]["open"], nq_30m[0]["close"], dt.hour, dt.minute, nq_30m[0]["timestamp"])
        # nq_market_context.update_session_range(nq_30m[1]["high"], nq_30m[1]["low"], nq_30m[1]["open"], nq_30m[1]["close"], dt.hour, dt.minute, nq_30m[1]["timestamp"])
        # nq_market_context.update_session_range(nq_30m[2]["high"], nq_30m[2]["low"], nq_30m[2]["open"], nq_30m[2]["close"], dt.hour, dt.minute, nq_30m[2]["timestamp"])
        # es_market_context.update_session_range(es_30m[0]["high"], es_30m[0]["low"], es_30m[0]["open"], es_30m[0]["close"], dt.hour, dt.minute, nq_30m[0]["timestamp"])
        # es_market_context.update_session_range(es_30m[1]["high"], es_30m[1]["low"], es_30m[1]["open"], es_30m[1]["close"], dt.hour, dt.minute, nq_30m[1]["timestamp"])
        # es_market_context.update_session_range(es_30m[2]["high"], es_30m[2]["low"], es_30m[2]["open"], es_30m[2]["close"], dt.hour, dt.minute, nq_30m[2]["timestamp"])
        # nq_market_context.session_open = 29135

    # print("nq 7h: ", nq_seven_hour_builder.candles["6PM"].values())                
    # print("es 7h: ", es_seven_hour_builder.candles["6PM"].values())                    
    
    # if dt_current.minute == 00:
    #     update_weekly_1h_structure_abs(nq_weekly_state = runtime.nq_weekly_state, es_weekly_state= runtime.es_weekly_state, current_30m_start=current_30m_start)
    
    # at the start of each new candle check if there is a sweep candidate with type = breakout and if the current candle closes above the sweep_candle open, then confirm the breakout sweep and update the type to rejection
    # changing breakout to rejection if the next candle closes above or below the sweep level

    # last_40_candles_3_nq = candle_repo.get_last_n(
    #                             contract=runtime.nq_contract,
    #                             timeframe=3,
    #                             end=current_30m_start_utc,
    #                             n=40,
    #                         )
    # last_40_candles_3_es = candle_repo.get_last_n(
    #                             contract=runtime.es_contract,
    #                             timeframe=3,
    #                             end=current_30m_start_utc,
    #                             n=40,
    #                         )
    historical_start_ny = last_closed_nq.timestamp - timedelta(days=14)
    historical_start_utc = historical_start_ny.astimezone(timezone.utc)
    historical_end_ny = last_closed_nq.timestamp - timedelta(minutes=30)
    historical_end_utc = historical_end_ny.astimezone(timezone.utc)

    historical_nq_30m = candle_repo.get_between(
        contract=runtime.nq_contract,
        timeframe=30,
        start=historical_start_utc,
        end=historical_end_utc,
    )
    # print("length 30m candles: ", len(historical_nq_30m))
    historical_es_30m = candle_repo.get_between(
        contract=runtime.es_contract,
        timeframe=30,
        start=historical_start_utc,
        end=historical_end_utc,
    )
    # print("length es 30m candles: ", len(historical_es_30m))
    previous_nq_30m_candle = historical_nq_30m[-1]
    previous_es_30m_candle = historical_es_30m[-1]
    last_40_candles_3_nq=nq_candles_3m_for_auction
    last_40_candles_3_es=es_candles_3m_for_auction
    if runtime.nq_buy_candidate.active and runtime.nq_buy_candidate.check_breakout_rejection:
        update_sweep_info(runtime.nq_buy_candidate, last_40_candles_3_nq, last_closed_nq, previous_nq_30m_candle)
    if runtime.nq_sell_candidate.active and runtime.nq_sell_candidate.check_breakout_rejection:
        update_sweep_info(runtime.nq_sell_candidate, last_40_candles_3_nq, last_closed_nq, previous_nq_30m_candle)
    if runtime.es_buy_candidate.active and runtime.es_buy_candidate.check_breakout_rejection:
        update_sweep_info(runtime.es_buy_candidate, last_40_candles_3_es, last_closed_es, previous_es_30m_candle)
    if runtime.es_sell_candidate.active and runtime.es_sell_candidate.check_breakout_rejection:
        update_sweep_info(runtime.es_sell_candidate, last_40_candles_3_es, last_closed_es, previous_es_30m_candle)

    # check for validity of active candidates
    if runtime.nq_buy_candidate.active:
        validate_candidate_sweep(runtime.nq_buy_candidate, last_closed_nq)
    if runtime.nq_sell_candidate.active:
        validate_candidate_sweep(runtime.nq_sell_candidate, last_closed_nq)
    if runtime.es_buy_candidate.active:
        validate_candidate_sweep(runtime.es_buy_candidate, last_closed_es)
    if runtime.es_sell_candidate.active:
        validate_candidate_sweep(runtime.es_sell_candidate, last_closed_es)
    # invalidate failed candidates
    # invalidate of ob is confirmed
    # disabling resetting of candidates as there can be multiple sweeps before a 
    # a candidate becomes ready for alert
    # if runtime.nq_buy_candidate.active and runtime.nq_buy_candidate.final_ob_confirmed and runtime.nq_buy_candidate.sweep_candle_extreme > last_closed_nq.low:
    #     print("invalidating failed nq, es buy candaidates")
    #     runtime.nq_buy_candidate.reset()
    #     # runtime.es_buy_candidate.reset()
    # if runtime.nq_sell_candidate.active and runtime.nq_sell_candidate.final_ob_confirmed and runtime.nq_sell_candidate.sweep_candle_extreme < last_closed_nq.high:
    #     print("invalidating failed nq, es sell candaidates")
    #     runtime.nq_sell_candidate.reset()
    #     runtime.es_sell_candidate.reset()
    # if runtime.es_buy_candidate.active and runtime.es_buy_candidate.final_ob_confirmed and runtime.es_buy_candidate.sweep_candle_extreme > last_closed_es.low:
    #     print("invalidating failed nq, es buy candaidates 2")
    #     runtime.es_buy_candidate.reset()
    #     runtime.nq_buy_candidate.reset()
    # if runtime.es_sell_candidate.active and runtime.es_sell_candidate.final_ob_confirmed and runtime.es_sell_candidate.sweep_candle_extreme < last_closed_es.high:
    #     print("invalidating failed nq, es sell candaidates 2")
    #     runtime.es_sell_candidate.reset()
    #     runtime.nq_sell_candidate.reset()
    
    # update 7hr candle through seven hour builder
    # he 18:00 7hr candle is not complete with the first 3 30m candles
    runtime.nq_seven_hour_builder.update(last_closed_nq)
    # print("nq 7h after ib ready: ", nq_seven_hour_builder.candles["6PM"].values())   
    runtime.es_seven_hour_builder.update(last_closed_es)

    # update weekly state
    # if dt_current.minute == 00:
        # update_weekly_1h_structure_abs(nq_weekly_state = nq_weekly_state, es_weekly_state= es_weekly_state, current_30m_start=current_30m_start)
        # nq_1h_filtered_candles = filter_htf_candles(nq["1h"], current_30m_start)
        # # print("nq_1h_filtered: ", nq_1h_filtered)
        
        # es_1h_filtered_candles = filter_htf_candles(es["1h"], current_30m_start)
        # # print("es_1h_filtered: ", es_1h_filtered)
        # nq_weekly_state = update_weekly_1h_structure(nq_weekly_state, nq_1h_filtered_candles)
        # print("nq weekly state: ", nq_weekly_state)
        # es_weekly_state = update_weekly_1h_structure(es_weekly_state, es_1h_filtered_candles)
        # print("es weekly state: ", es_weekly_state)
        # nq_delivery_state = update_daily_delivery_state(nq_delivery_state, es_delivery_state,   )
    
    # get liquidity levels at end of each 30m candle
    session_start = datetime.combine(
        last_closed_candle_timestamp.date(),
        time(18, 0),
        tzinfo=NY_TZ,
    )

    if last_closed_candle_timestamp.hour < 18:
        session_start -= timedelta(days=1)
    # print("last_closed_candle_timestamp: ", last_closed_candle_timestamp)
    # print("session_start: ", session_start)

    # historical_nq = nq_30m[:i]
    # historical_nq = candle_repo.get_between(
    #     contract=runtime.nq_contract,
    #     timeframe=30,
    #     start=session_start.astimezone(timezone.utc),
    #     end=(last_closed_candle_timestamp - timedelta(minutes=30)).astimezone(timezone.utc),
    # )
    
    
    previous_3_nq_30m_candles = historical_nq_30m[-3:]
    previous_3_es_30m_candles = historical_es_30m[-3:]
    #  gather session liquidity
    # print("pdh xx: ", runtime.nq_pdh, runtime.nq_pdl)
    runtime.liquidity_nq = get_liquidity_values(symbol= runtime.nq_contract, candles_30m = historical_nq_30m, test_date=None, liquidity_levels=runtime.liquidity_nq, current_start = current_30m_start, pdh = runtime.nq_pdh, pdl = runtime.nq_pdl)
    runtime.liquidity_es = get_liquidity_values(symbol= runtime.es_contract, candles_30m = historical_es_30m, test_date=None, liquidity_levels=runtime.liquidity_es, current_start = current_30m_start, pdh = runtime.es_pdh, pdl = runtime.es_pdl)
    # print("liquidity_nq xx: ", runtime.liquidity_nq)
    # at 1am store ob_level formed before 1am
    # storing OB levels formed before 1am as key level and removing old active candidates
    if dt_current.hour == 1 and dt_current.minute == 00:
        # add bearish and bullish ob levels to liquidity levels
        bullish_nq_ob_level = runtime.nq_buy_candidate.ob_level if runtime.nq_buy_candidate.final_ob_confirmed else None
        bullish_es_ob_level = runtime.es_buy_candidate.ob_level if runtime.es_buy_candidate.final_ob_confirmed else None
        bearish_nq_ob_level = runtime.nq_sell_candidate.ob_level if runtime.nq_sell_candidate.final_ob_confirmed else None
        bearish_es_ob_level = runtime.es_sell_candidate.ob_level if runtime.es_sell_candidate.final_ob_confirmed else None
        add_1am_ob_mitigation_levels(liquidity_levels=runtime.liquidity_nq, bullish_ob_level=bullish_nq_ob_level, bearish_ob_level=bearish_nq_ob_level)
        add_1am_ob_mitigation_levels(liquidity_levels=runtime.liquidity_es, bullish_ob_level= bullish_es_ob_level, bearish_ob_level=bearish_es_ob_level)
        # reset active candidates
        # TODO: dont reset candidates
        # runtime.nq_buy_candidate.reset()
        # runtime.es_buy_candidate.reset()
        # runtime.nq_sell_candidate.reset()
        # runtime.es_sell_candidate.reset()

    # update london context with IBS
    if dt.hour == 1 and dt.minute == 30:
        runtime.nq_london_market_context.set_18_1am_ibs(runtime.nq_seven_hour_builder.candles["6PM"].values(),runtime.nq_seven_hour_builder.candles["1AM"].values(), runtime.nq_market_context.session_high, runtime.nq_market_context.session_low)
        runtime.es_london_market_context.set_18_1am_ibs(runtime.es_seven_hour_builder.candles["6PM"].values(),runtime.es_seven_hour_builder.candles["1AM"].values(), runtime.es_market_context.session_high, runtime.es_market_context.session_low)
        print("nq london structure: ", runtime.nq_london_market_context.structure)
        print("es london structure: ", runtime.es_london_market_context.structure)
        
    # update london context with 2AM 4hr IB
    if dt.hour == 2 and dt.minute == 00:
        runtime.nq_london_market_context.set_2am_ib(last_closed_nq)
        runtime.es_london_market_context.set_2am_ib(last_closed_es)
        print("nq 2am IB: ", runtime.nq_london_market_context.ib_2)
        print("es 2am IB: ", runtime.es_london_market_context.ib_2)
        # update ob_levels if new are formed after 1am IB
        bullish_nq_ob_level = runtime.nq_buy_candidate.ob_level if runtime.nq_buy_candidate.final_ob_confirmed else None
        bullish_es_ob_level = runtime.es_buy_candidate.ob_level if runtime.es_buy_candidate.final_ob_confirmed else None
        bearish_nq_ob_level = runtime.nq_sell_candidate.ob_level if runtime.nq_sell_candidate.final_ob_confirmed else None
        bearish_es_ob_level = runtime.es_sell_candidate.ob_level if runtime.es_sell_candidate.final_ob_confirmed else None
        add_1am_ob_mitigation_levels(liquidity_levels=runtime.liquidity_nq, bullish_ob_level=bullish_nq_ob_level, bearish_ob_level=bearish_nq_ob_level)
        add_1am_ob_mitigation_levels(liquidity_levels=runtime.liquidity_es, bullish_ob_level= bullish_es_ob_level, bearish_ob_level=bearish_es_ob_level)
    
    # update london context
    if dt.hour > 1 and dt.hour < 8:
        # print("liquidity nq: ", runtime.liquidity_nq)
        runtime.nq_london_market_context.update(last_closed_nq, runtime.liquidity_nq)
        runtime.es_london_market_context.update(last_closed_es, runtime.liquidity_es)
    
    # at 8am store ob_level formed before 8am
    # calling this block at dt.hour == 8 intead of 7 beacause ob detection is below towards the end
    if dt.hour == 8 and dt.minute == 30:
        print("8:30 candle")
    if dt.hour == 8 and dt.minute == 00:
        # add bearish and bullish ob levels to liquidity levels
        bullish_nq_ob_level = runtime.nq_buy_candidate.ob_level if runtime.nq_buy_candidate.final_ob_confirmed else None
        bullish_es_ob_level = runtime.es_buy_candidate.ob_level if runtime.es_buy_candidate.final_ob_confirmed else None
        bearish_nq_ob_level = runtime.nq_sell_candidate.ob_level if runtime.nq_sell_candidate.final_ob_confirmed else None
        bearish_es_ob_level = runtime.es_sell_candidate.ob_level if runtime.es_sell_candidate.final_ob_confirmed else None
        print("bullish_nq_ob_level: ", bullish_nq_ob_level)
        print("bullish_es_ob_level: ", bullish_es_ob_level)
        print("bearish_nq_ob_level: ", bearish_nq_ob_level)
        print("bearish_es_ob_level: ", bearish_es_ob_level)

        add_8am_ob_mitigation_levels(liquidity_levels=runtime.liquidity_nq, bullish_ob_level=bullish_nq_ob_level, bearish_ob_level=bearish_nq_ob_level)
        add_8am_ob_mitigation_levels(liquidity_levels=runtime.liquidity_es, bullish_ob_level= bullish_es_ob_level, bearish_ob_level=bearish_es_ob_level)
        # reset active candidates
        # TODO: Dont reset candidates (review again)
        # runtime.nq_buy_candidate.reset()
        # runtime.es_buy_candidate.reset()
        # runtime.nq_sell_candidate.reset()
        # runtime.es_sell_candidate.reset()
    # update new york context with IBs
    if dt_current.hour == 9 and dt_current.minute == 00:
        # print("nq ibs: ")
        # print("ib18: ",  runtime.nq_seven_hour_builder.candles["6PM"].values())
        runtime.nq_ny_market_context.set_8am_ib(runtime.nq_seven_hour_builder.candles, runtime.nq_london_market_context.ib_18, runtime.nq_london_market_context.ib_1)
        runtime.es_ny_market_context.set_8am_ib(runtime.es_seven_hour_builder.candles, runtime.es_london_market_context.ib_18, runtime.es_london_market_context.ib_1)
        if runtime.nq_ny_market_context.structure["name"] in ["bullish_macro_decompression", "bearish_macro_decompression"]:
            # store 30m 6to8 candles in ny_market_context
            current_trading_date = current_30m_start.date()
            nq_candles_30m_6_to_730 = candle_repo.get_between(
                contract=runtime.nq_contract,
                timeframe=30,
                start=datetime.combine(
                    current_trading_date,
                    time(6, 0),
                    tzinfo=NY_TZ,
                ).astimezone(timezone.utc),
                end=datetime.combine(
                    current_trading_date,
                    time(7, 30),
                    tzinfo=NY_TZ,
                ).astimezone(timezone.utc),
            )
            runtime.nq_ny_market_context.candles_30m_6to730 = nq_candles_30m_6_to_730
        if runtime.es_ny_market_context.structure["name"] in ["bullish_macro_decompression", "bearish_macro_decompression"]:
            # store 30m 6to8 candles in es_market_context
            current_trading_date = current_30m_start.date()
            es_candles_30m_6_to_730 = candle_repo.get_between(
                contract=runtime.es_contract,
                timeframe=30,
                start=datetime.combine(
                    current_trading_date,
                    time(6, 0),
                    tzinfo=NY_TZ,
                ).astimezone(timezone.utc),
                end=datetime.combine(
                    current_trading_date,
                    time(7, 30),
                    tzinfo=NY_TZ,
                ).astimezone(timezone.utc),
            )
            runtime.es_ny_market_context.candles_30m_6to730 = es_candles_30m_6_to_730
        # print("test 1: ", runtime.nq_ny_market_context.structure)
        # print("rest es: ", runtime.es_ny_market_context.structure)
        # print("add new mitigation or equilibrium level to liquidity key levels")
        # print("xxib8am: ",  runtime.nq_seven_hour_builder.candles["8AM"].values())
        # print("xxib8am: ",  runtime.es_seven_hour_builder.candles["8AM"].values())

        # we have structure for ny am, determine if 8am IB forms an fvg
        fvg_results = detect_9am_fvg(
            runtime.nq_contract, runtime.es_contract, candle_repo, current_30m_start_utc
        )
        # add_8am_ib_fvg_levels(liquidity_levels, bullish_fvg_level, bearish_fvg_level):
        bullish_nq_fvg_level = None
        bullish_es_fvg_level = None
        bearish_nq_fvg_level = None
        bearish_es_fvg_level = None
        if fvg_results["NQ"] is None:
            bullish_nq_fvg_level = None
        else:
            if fvg_results["NQ"]["type"] == "bullish":
                bullish_nq_fvg_level = fvg_results["NQ"]["level"]
            else:
                bearish_nq_fvg_level = fvg_results["NQ"]["level"]

        if fvg_results["ES"] is None:
                    bullish_es_fvg_level = None
        else:
            if fvg_results["ES"]["type"] == "bullish":
                bullish_es_fvg_level = fvg_results["ES"]["level"]
            else:
                bearish_es_fvg_level = fvg_results["ES"]["level"]

        # a htf fvg has a risk of double sweep inside FVG
        # add_8am_ib_fvg_levels(liquidity_levels=runtime.liquidity_nq, bullish_fvg_level=bullish_nq_fvg_level, bearish_ob_level=bearish_nq_fvg_level)
        # add_8am_ib_fvg_levels(liquidity_levels=runtime.liquidity_es, bullish_fvg_level=bullish_es_fvg_level, bearish_ob_level=bearish_es_fvg_level)

        # print("es liquidity levels: ", runtime.liquidity_es)
        # send nyam summary at 9am est
        summary_message = build_summary_alert(runtime.nq_ny_market_context, runtime.es_ny_market_context, current_30m_start)
        send_newyork_summary(summary_message, start_up)
        # ob levels as mitigation level for migration structures
        # dont mix ob levels and structure migration mtl levels
        # not using bearish and bullish ob levels in market context, they are stored as key levels in liquidity levels
        # nq_ny_market_context.structure["bearish_ob_level"] = runtime.nq_sell_candidate.ob_level if runtime.nq_sell_candidate.final_ob_confirmed else None
        # nq_ny_market_context.structure["bullish_ob_level"] = runtime.nq_buy_candidate.ob_level if runtime.nq_buy_candidate.final_ob_confirmed else None
        # es_ny_market_context.structure["bearish_ob_level"] = runtime.es_sell_candidate.ob_level if runtime.es_sell_candidate.final_ob_confirmed else None
        # es_ny_market_context.structure["bullish_ob_level"] = runtime.es_buy_candidate.ob_level if runtime.es_buy_candidate.final_ob_confirmed else None
        
        # # add 8am IB CE as key level for migration structures
        # add_ib_ce_key_level(structure_data=nq_ny_market_context, liquidity_levels=liquidity_nq)
        # add_ib_ce_key_level(structure_data=es_ny_market_context, liquidity_levels=liquidity_es)
        # add mitigation level from structure as key level
        # add_post_8am_mitigation_levels(structure_data=nq_ny_market_context, liquidity_levels=liquidity_nq)
        # add_post_8am_mitigation_levels(structure_data=es_ny_market_context, liquidity_levels=liquidity_es)
        # update ob_levels if new are formed after 8am IB
        bullish_nq_ob_level = runtime.nq_buy_candidate.ob_level if runtime.nq_buy_candidate.final_ob_confirmed else None
        bullish_es_ob_level = runtime.es_buy_candidate.ob_level if runtime.es_buy_candidate.final_ob_confirmed else None
        bearish_nq_ob_level = runtime.nq_sell_candidate.ob_level if runtime.nq_sell_candidate.final_ob_confirmed else None
        bearish_es_ob_level = runtime.es_sell_candidate.ob_level if runtime.es_sell_candidate.final_ob_confirmed else None
        # add ob mitigation levels formed before or after 8am
        add_8am_ob_mitigation_levels(liquidity_levels=runtime.liquidity_nq, bullish_ob_level=bullish_nq_ob_level, bearish_ob_level=bearish_nq_ob_level)
        add_8am_ob_mitigation_levels(liquidity_levels=runtime.liquidity_es, bullish_ob_level= bullish_es_ob_level, bearish_ob_level=bearish_es_ob_level)
        # add 
        # reset or disable or allow pre 8am Ib candidates
        # reset active candidates.
        # TODO: reset based on structures
        # runtime.nq_buy_candidate.reset()
        # runtime.es_buy_candidate.reset()
        # runtime.nq_sell_candidate.reset()
        # runtime.es_sell_candidate.reset()    
        
    if dt.hour == 10 and dt.minute == 0:
        # print("es ibs: ")
        # print("ib18: ",  runtime.es_seven_hour_builder.candles["6PM"].values())
        runtime.nq_ny_market_context.set_10am_ib(last_closed_nq)
        runtime.es_ny_market_context.set_10am_ib(last_closed_es)
        # print("nq 10am IB: ", runtime.nq_ny_market_context.ib_10)
        # print("es 10am IB: ", runtime.es_ny_market_context.ib_10)
    
    # update market context for NQ and ES
    runtime.nq_market_context.update_session_range(last_closed_nq.high, last_closed_nq.low, last_closed_nq.open, last_closed_nq.close, dt.hour, dt.minute, last_closed_candle_timestamp)
    runtime.es_market_context.update_session_range(last_closed_es.high, last_closed_es.low, last_closed_es.open, last_closed_es.close, dt.hour, dt.minute, last_closed_candle_timestamp)
    # print("session_open: ", nq_market_context.session_open)
    # print("session_high: ", nq_market_context.session_high)
    # print("session_low: ", nq_market_context.session_low)
    # print("session_close: ", nq_market_context.session_close)
    # update Newyork Context
    if dt.hour > 8 and dt.hour < 15:
        runtime.nq_ny_market_context.update(last_closed_nq, runtime.liquidity_nq)
        runtime.es_ny_market_context.update(last_closed_es, runtime.liquidity_es)
        
    # update atr_usage based on daily atr and session range
    
    runtime.nq_market_context.update_atr_usage(current_30m_start=current_30m_start, close=last_closed_nq.close, weekly_bias=runtime.nq_weekly_state["bias"])
    runtime.es_market_context.update_atr_usage(current_30m_start=current_30m_start, close=last_closed_es.close, weekly_bias=runtime.es_weekly_state["bias"])
    # print("nq atr: ", nq_market_context.get_atr_info())
    # print("es atr: ", es_market_context.get_atr_info())
    
    if runtime.nq_market_context.ib_ready:
        runtime.nq_market_context.update_ib_acceptance(last_closed_nq.close)
        runtime.es_market_context.update_ib_acceptance(last_closed_es.close)
        runtime.nq_market_context.compute_expansion_metrics(last_closed_nq.timestamp)
        runtime.es_market_context.compute_expansion_metrics(last_closed_es.timestamp)
        runtime.nq_market_context.update_relative_expansion(runtime.es_market_context.expansion_ratio)
        runtime.es_market_context.update_relative_expansion(runtime.nq_market_context.expansion_ratio)
        # ideally detect_day_type() function should run only when needed at 10:00, 10:30, 11:00 and 11:30
        # which reduces unnecessary checks
        nq_day_type = runtime.nq_market_context.detect_day_type(timestamp=last_closed_nq.timestamp, current_timestamp=current_30m_start, close=last_closed_nq.close, weekly_bias=runtime.nq_weekly_state["bias"])
        es_day_type = runtime.es_market_context.detect_day_type(timestamp=last_closed_es.timestamp, current_timestamp=current_30m_start, close=last_closed_nq.close, weekly_bias=runtime.es_weekly_state["bias"])
        print("nq day type: ", nq_day_type)
        print("es dat type: ", es_day_type)
    # call set_ib towards the end so ib_ready is true for the next candle
    # populate IB for NQ and ES
    # not using ib setup now
    # if dt_current.hour == 9:
    #     # update Ib setup 
    #     runtime.nq_ib_candidate.update(runtime.nq_seven_hour_builder.candles["8AM"].values())
    #     runtime.es_ib_candidate.update(runtime.es_seven_hour_builder.candles["8AM"].values())
    #     runtime.nq_market_context.set_ib(runtime.nq_ib_candidate.ib_high, runtime.nq_ib_candidate.ib_low)
    #     runtime.es_market_context.set_ib(runtime.es_ib_candidate.ib_high, runtime.es_ib_candidate.ib_low)
    
    # print("NQ Market Context: ", nq_market_context.values())
    # print("ES Market Context: ", es_market_context.values())
    
    #  check if there is already a sweep
    # DO we need to reset sweeps values?
    sweep_nq_highs = None
    sweep_nq_lows = None
    sweep_es_highs = None
    sweep_es_lows = None
    sweep_nq_highs_key_level = None
    sweep_es_highs_key_level = None
    sweep_nq_lows_key_level = None
    sweep_es_lows_key_level = None
    
    # print("liquidity nq levels: ", liquidity_nq)
    # print("liquidity es levels: ", liquidity_es)
    # get valid swing points and key levels and send to detect_30m_key_level_sweep
    nq_valid_swing_lows, nq_valid_swing_highs = get_valid_swings(historical_nq_30m)
    es_valid_swing_lows, es_valid_swing_highs = get_valid_swings(historical_es_30m)

    # just before detecting new sweep, we will reset the candidates which are already sent as trade alert
    # Reset candidates whose alerts have already been sent
    # in the code above we are using obs from active candidates and storing the key levels
    # so dont reste at the beginning of the loop
    # if runtime.nq_buy_candidate.alert_sent:
    #     runtime.nq_buy_candidate.reset()

    # if runtime.nq_sell_candidate.alert_sent:
    #     runtime.nq_sell_candidate.reset()

    # if runtime.es_buy_candidate.alert_sent:
    #     runtime.es_buy_candidate.reset()

    # if runtime.es_sell_candidate.alert_sent:
    #     runtime.es_sell_candidate.reset()

    # sweep detection 30m Swing points
    sweep_nq_highs, sweep_nq_lows = detect_30m_and_key_level_sweep(instrument = "NQ", valid_swing_highs=nq_valid_swing_highs, valid_swing_lows = nq_valid_swing_lows, candles_3m = last_40_candles_3_nq, inside_candles_1m = None, last_closed_candle = last_closed_nq, key_levels = runtime.liquidity_nq, current_30m_start = current_30m_start)
    sweep_es_highs, sweep_es_lows = detect_30m_and_key_level_sweep(instrument = "ES", valid_swing_highs=es_valid_swing_highs, valid_swing_lows = es_valid_swing_lows, candles_3m = last_40_candles_3_es, inside_candles_1m = None, last_closed_candle = last_closed_es, key_levels = runtime.liquidity_es, current_30m_start = current_30m_start)
    
    # sweep detection at key levels
    sweep_nq_highs_key_level, sweep_nq_lows_key_level = detect_key_liquidity_sweep(instrument = "NQ", key_levels = runtime.liquidity_nq, candles_3m = last_40_candles_3_nq, inside_candles_1m = None, last_closed_candle = last_closed_nq, current_30m_start = current_30m_start)
    sweep_es_highs_key_level, sweep_es_lows_key_level = detect_key_liquidity_sweep(instrument = "ES", key_levels = runtime.liquidity_es, candles_3m = last_40_candles_3_es, inside_candles_1m = None, last_closed_candle = last_closed_es, current_30m_start = current_30m_start)
    print("pausing sweep infos")
    # print("sweep_nq_highs: ", sweep_nq_highs)
    # print("sweep_nq_lows: ", sweep_nq_lows)
    # print("sweep_es_highs: ", sweep_es_highs)
    # print("sweep_es_lows: ", sweep_es_lows)
    # print("sweep_nq_highs_key_level: ", sweep_nq_highs_key_level)
    # print("sweep_nq_lows_key_level: ", sweep_nq_lows_key_level)
    # print("sweep_es_highs_key_level: ", sweep_es_highs_key_level)
    # print("sweep_es_lows_key_level: ", sweep_es_lows_key_level)
    
    # we have detected a sweep at this point.
    # clear sweeps after the formation of new IB, for example if 8am IB is sandwich or inside IB, clear sweeps before this session
    # below is not required as we are invalidating sweeps and candidates formed before start of IB
    # during IB sweep candidates can become active
    # if dt.hour == 1 and dt.minute == 30:
    #     if nq_london_market_context.structure['is_strong_compression'] or es_london_market_context.structure['is_strong_compression']:
    #         # invalidate all previous sweeps and candidates,
    #         # wait for sweep of compression extremes
    #         print("New IB with strong compression: clearing sweeps and resetting candidates")
    #         sweep_nq_highs = None
    #         sweep_nq_highs_key_level = None
    #         sweep_es_highs = None
    #         sweep_es_highs_key_level = None
    #         sweep_nq_lows = None
    #         sweep_nq_lows_key_level = None
    #         sweep_es_lows = None
    #         sweep_es_lows_key_level = None
    #         runtime.nq_buy_candidate.reset()
    #         runtime.es_buy_candidate.reset()
    #         runtime.nq_sell_candidate.reset()
    #         runtime.es_sell_candidate.reset()
    # if dt.hour == 8 and dt.minute == 30:
    #     if nq_ny_market_context.structure["is_strong_compression"] or es_ny_market_context.structure["is_strong_compression"] or nq_ny_market_context.structure["is_compression"] or es_ny_market_context.structure["is_compression"] :
    #         # invalidate all previous sweeps and candidates
    #         print("New 8am Ib with strong or weak compression: Clearing previous sweeps and resetting candidates")
    #         sweep_nq_highs = None
    #         sweep_nq_highs_key_level = None
    #         sweep_es_highs = None
    #         sweep_es_highs_key_level = None
    #         sweep_nq_lows = None
    #         sweep_nq_lows_key_level = None
    #         sweep_es_lows = None
    #         sweep_es_lows_key_level = None
    #         runtime.nq_buy_candidate.reset()
    #         runtime.es_buy_candidate.reset()
    #         runtime.nq_sell_candidate.reset()
    #         runtime.es_sell_candidate.reset()

    # TODO: if there is a sweep then check for compression otherwise skip
    # filter sweeps using compression logic
    
    is_compression_nq = False
    is_compression_es = False
    compression_range_nq = None
    compression_range_es = None
    compression_sweep_data_es = None
    compression_sweep_data_nq = None
    
    # detect compression values at each beginning of 30m cycle
    # use the compression range to invalidate sweeps
    is_compression_nq, compression_flags_nq, compression_range_nq = detect_compression(runtime.nq_seven_hour_builder.candles)
    is_compression_es, compression_flags_es, compression_range_es = detect_compression(runtime.es_seven_hour_builder.candles)
    # compression is stored in london_context and newyork_context
    # get compression and compression range based on london and newyork context
    if is_post_1AM_IB:
        is_compression_nq, compression_range_nq, compression_sweep_data_nq = runtime.nq_london_market_context.get_compression_data()
        is_compression_es, compression_range_es, compression_sweep_data_es = runtime.es_london_market_context.get_compression_data()
        if dt.hour == 1 and dt.minute == 30:
            if is_compression_nq or is_compression_es:
                print("resetting previous candidates as we have compression at 1am IB")
                runtime.nq_buy_candidate.reset()
                runtime.nq_sell_candidate.reset()
                runtime.es_buy_candidate.reset()
                runtime.es_sell_candidate.reset()
        # we have compression range, update liquidity key levels if not already there
        update_compression_range_levels(runtime.liquidity_nq, compression_range_nq, "1AM")
        update_compression_range_levels(runtime.liquidity_es, compression_range_es, "1AM")
        # print("nq_liquidity_rr: ", liquidity_nq)
        # print("es_liquidity_rr: ", liquidity_es)
        # print("li_re: ", li_re)
        # liquidity_nq = li_re
        # print("nq_liquidity: ", liquidity_nq)
        
    if is_post_8AM_IB:
        # print nq and es market structure at each 30m candle close
        print("nq market structure ny at each 30m candle: ", runtime.nq_ny_market_context.structure["name"])
        print("es market structure ny at each 30m candle: ", runtime.es_ny_market_context.structure["name"])
        # update compression levels based on 8am IB to liquidity levels
        # moved to beginning of for loop as the compression range levels are updated after the
        # formation of 8am IB and ready for sweep test. sweep test code is above
        # update_compression_range_levels(liquidity_nq, compression_range_nq, "8AM")
        # update_compression_range_levels(liquidity_es, compression_range_es, "8AM")
        # pre compression state updates
        # fetch compression data
        is_compression_nq, compression_range_nq, compression_sweep_data_nq, compression_state_nq = runtime.nq_ny_market_context.get_compression_data()
        is_compression_es, compression_range_es, compression_sweep_data_es, compression_state_es = runtime.es_ny_market_context.get_compression_data()
        print("compression data nq pre update: ##")
        # print("compression data nq pre update: ", is_compression_nq, compression_range_nq, compression_sweep_data_nq, compression_state_nq)
        # print("compression data es pre update: ", is_compression_es, compression_range_es, compression_sweep_data_es, compression_state_es)
        # update compression state
        runtime.nq_ny_market_context.update_compression_state(last_closed_nq, runtime.liquidity_nq)
        runtime.es_ny_market_context.update_compression_state(last_closed_es, runtime.liquidity_es)

        # fetch compression data
        is_compression_nq, compression_range_nq, compression_sweep_data_nq, compression_state_nq = runtime.nq_ny_market_context.get_compression_data()
        is_compression_es, compression_range_es, compression_sweep_data_es, compression_state_es = runtime.es_ny_market_context.get_compression_data()

        update_compression_range_levels(runtime.liquidity_nq, compression_range_nq, "8AM")
        update_compression_range_levels(runtime.liquidity_es, compression_range_es, "8AM")
        print("compression data after updates: ##")
        # print("compression data nq: ", is_compression_nq, compression_range_nq, compression_sweep_data_nq, compression_state_nq)
        # print("compression data es: ", is_compression_es, compression_range_es, compression_sweep_data_es, compression_state_es)
        
        # update compression state values. remaining updates to structure at end of 30m done above
        
        # print("nq_liquidity_rr: ", liquidity_nq)
        # print("es_liquidity_rr: ", liquidity_es)
        
    is_post_1am_8am_ibs = is_post_8AM_IB or is_post_1AM_IB

    print("is post 8am: ", is_post_8AM_IB)
    print("is post 1am: ", is_post_1AM_IB)
    

    # flow for types of compression on both nq and es
    # 1. if both nq and es strong compression => require inducement
    # 2. either is weak or both weak => no inducement, strong displacement with smt
    # 3. sandwich => require inducement
    # 4. partial_overlap_neutral => no inducement required, sweep above rebalance level or between rebalance level and range high or low
    # 5. if strong compression, expect one more sweep, inducement
    # 6. no compression trend day => atr exhaustion
    # 7. partial overlap => no inducement, smt + exhaustion + key level
    
    # store compression data in market context as they form and dont change
    # compression range is the latest compression range
    runtime.nq_market_context.update_compression_info(compression_flags_nq, compression_range_nq)
    runtime.es_market_context.update_compression_info(compression_flags_es, compression_range_es)
    # print("check last closed nq: ", last_closed_nq)
    # print("check compression range nq: ", compression_range_nq)
    nq_sweep_rejected_highs = True
    es_sweep_rejected_highs = True
    nq_sweep_rejected_lows = True   
    es_sweep_rejected_lows = True
    invalidate_sweeps_highs = False
    invalidate_sweeps_lows = False
    # if compression - inside 1am ib inside 18 ib
    
    # nq_compression_or_recompression = compression_flags_nq["nested_1_in_18"] or compression_flags_nq["engulfing_1_over_18"]
    # es_compression_or_recompression = compression_flags_es["nested_1_in_18"] or compression_flags_es["engulfing_1_over_18"]
    # compression or re-compression at 1am IB, trade only extremes
    ny_tz = ZoneInfo("America/New_York")

    nine_am = datetime.combine(
        last_closed_nq.timestamp.date(),
        time(9, 0),
        tzinfo=ny_tz
    )
    
    if is_post_8AM_IB and last_closed_nq.timestamp > nine_am:
        sweep_validation_result = validate_sweeps(
            sweep_nq_highs=sweep_nq_highs,
            sweep_nq_highs_key_level=sweep_nq_highs_key_level,
            sweep_es_highs=sweep_es_highs,
            sweep_es_highs_key_level=sweep_es_highs_key_level,
            sweep_nq_lows=sweep_nq_lows,
            sweep_nq_lows_key_level=sweep_nq_lows_key_level,
            sweep_es_lows=sweep_es_lows,
            sweep_es_lows_key_level=sweep_es_lows_key_level,
            # is_post_1am_8am_ibs=is_post_1am_8am_ibs,
            last_closed_nq=last_closed_nq,
            last_closed_es=last_closed_es,
            nq_ny_market_context = runtime.nq_ny_market_context,
            es_ny_market_context = runtime.es_ny_market_context,
        )
        
        print("sweep_validation_result: ", sweep_validation_result)
        # if both sweeps on nq and es are not valid then skp the flow
        # if (
            # not sweep_validation_result["NQ"]["validation"]["highs"]["is_valid"]
            # and not sweep_validation_result["NQ"]["validation"]["lows"]["is_valid"]
            # and not sweep_validation_result["ES"]["validation"]["highs"]["is_valid"]
            # and not sweep_validation_result["ES"]["validation"]["lows"]["is_valid"]
        # ):
            # return
        
        
        # update sweep candidates with sweep validation data
        if sweep_validation_result["NQ"]["sweep_model"] is not None:
            if sweep_nq_highs is not None:
                sweep_nq_highs["is_valid"] = sweep_validation_result["NQ"]["validation"]["highs"]["is_valid"]
                sweep_nq_highs["caution"] = sweep_validation_result["NQ"]["validation"]["highs"]["caution"]
                sweep_nq_highs["sweep_model"] = sweep_validation_result["NQ"]["sweep_model"]
            if sweep_nq_highs_key_level is not None:
                sweep_nq_highs_key_level["is_valid"] = sweep_validation_result["NQ"]["validation"]["highs"]["is_valid"]
                sweep_nq_highs_key_level["caution"] = sweep_validation_result["NQ"]["validation"]["highs"]["caution"]
                sweep_nq_highs_key_level["sweep_model"] = sweep_validation_result["NQ"]["sweep_model"]
            
            if sweep_nq_lows is not None:
                sweep_nq_lows["is_valid"] = sweep_validation_result["NQ"]["validation"]["lows"]["is_valid"]
                sweep_nq_lows["caution"] = sweep_validation_result["NQ"]["validation"]["lows"]["caution"]
                sweep_nq_lows["sweep_model"] = sweep_validation_result["NQ"]["sweep_model"]
            if sweep_nq_lows_key_level is not None:
                sweep_nq_lows_key_level["is_valid"] = sweep_validation_result["NQ"]["validation"]["lows"]["is_valid"]
                sweep_nq_lows_key_level["caution"] = sweep_validation_result["NQ"]["validation"]["lows"]["caution"]
                sweep_nq_lows_key_level["sweep_model"] = sweep_validation_result["NQ"]["sweep_model"]
        if sweep_validation_result["ES"]["sweep_model"] is not None:
            if sweep_es_highs is not None:
                sweep_es_highs["is_valid"] = sweep_validation_result["ES"]["validation"]["highs"]["is_valid"]
                sweep_es_highs["caution"] = sweep_validation_result["ES"]["validation"]["highs"]["caution"]
                sweep_es_highs["sweep_model"] = sweep_validation_result["ES"]["sweep_model"]

            if sweep_es_highs_key_level is not None:
                sweep_es_highs_key_level["is_valid"] = sweep_validation_result["ES"]["validation"]["highs"]["is_valid"]
                sweep_es_highs_key_level["caution"] = sweep_validation_result["ES"]["validation"]["highs"]["caution"]
                sweep_es_highs_key_level["sweep_model"] = sweep_validation_result["ES"]["sweep_model"]
            if sweep_es_lows is not None:
                sweep_es_lows["is_valid"] = sweep_validation_result["ES"]["validation"]["lows"]["is_valid"]
                sweep_es_lows["caution"] = sweep_validation_result["ES"]["validation"]["lows"]["caution"]
                sweep_es_lows["sweep_model"] = sweep_validation_result["ES"]["sweep_model"]
            if sweep_es_lows_key_level is not None:
                sweep_es_lows_key_level["is_valid"] = sweep_validation_result["ES"]["validation"]["lows"]["is_valid"]
                sweep_es_lows_key_level["caution"] = sweep_validation_result["ES"]["validation"]["lows"]["caution"]
                sweep_es_lows_key_level["sweep_model"] = sweep_validation_result["ES"]["sweep_model"]

    # TODO: inducement sweep count for strong compression vs weak compression
    # moved to validate_sweep function
    # if is_post_1AM_IB and is_compression_nq and (sweep_nq_highs or sweep_nq_highs_key_level) and last_closed_nq.open > compression_range_nq["low"] and last_closed_nq.open < compression_range_nq["high"]:
    #     # also captures staircase_overlap_bearish and staircase_overlap_bullish when candle is inside compression zones
    #     # below we have a separate block for sweep outside compression range and candle outside compression range
    #     # nq_swept_level = max(sweep_nq_highs["sweep_level"], sweep_nq_highs_key_level["sweep_level"]) if sweep_nq_highs and sweep_nq_highs_key_level else (sweep_nq_highs["sweep_level"] if sweep_nq_highs else sweep_nq_highs_key_level["sweep_level"])
    #     print("101:")
    #     invalidate_sweeps_highs = True
    #     nq_swept_level = (
    #         max(sweep_nq_highs["sweep_level"], sweep_nq_highs_key_level["sweep_level"]) if sweep_nq_highs is not None and sweep_nq_highs_key_level is not None
    #         else sweep_nq_highs["sweep_level"] if sweep_nq_highs is not None
    #         else sweep_nq_highs_key_level["sweep_level"] if sweep_nq_highs_key_level is not None
    #         else None
    #     )
    #     if nq_swept_level < compression_range_nq["high"] and last_closed_nq.high < compression_range_nq["high"]:
    #         print("NQ Sweep at highs rejected due to compression. invalidating sweep inside compression range")
    #         print("1011:")
    #         # sweep_nq_highs = None
    #         # sweep_nq_highs_key_level = None
    #         # here rejected highs implies price is still inside compression range
    #         nq_sweep_rejected_highs = True
    #     elif compression_sweep_data_nq["count_high"] == 1 and nq_ny_market_context.structure["range_low_swept"]:
    #         print("1012-1:")
    #         # price already swept compression low and is out of inducement phase, 
    #         # so expect sharp rejection because of liquidity
    #         nq_sweep_rejected_highs = False

    #     elif compression_sweep_data_nq["count_high"] >= 2:
    #         print("1012:")
    #         # here count_high == 1 => inducecment level
    #         # count_high >=2 => sweep of inducement level => actual move
    #         nq_sweep_rejected_highs = False
    #     else:
    #         print("1013:")
    #         # here nq swept keylevel and compression high, inducement is not confirmed
    #         # disallow sweep if the breakout is less than 10 points on nq and less than 
    #         # 3 points on ES
    #         nq_sweep_rejected_highs = False
    #         if abs(last_closed_nq.high - compression_range_nq["high"]) < 10:
    #             print("1014:")
    #             print("NQ sweep at highs accepted but price near compression range. exercise caution")
    #             # add caution flag to sweep as the sweep is not deep and could be inducement
    #             # dont invalidate the sweep but use extra confirmation at final trade filter
    #             nq_sweep_rejected_highs = False
    #             if sweep_nq_highs is not None:
    #                 sweep_nq_highs["caution"] = True
    #             if sweep_nq_highs_key_level is not None:
    #                 sweep_nq_highs_key_level["caution"] = True
                
    # if is_post_1AM_IB and is_compression_es and (sweep_es_highs or sweep_es_highs_key_level) and last_closed_es["open"] > compression_range_es["low"] and last_closed_es["open"] < compression_range_es["high"]:
    #     # es_swept_level = max(sweep_es_highs["sweep_level"], sweep_es_highs_key_level["sweep_level"]) if sweep_es_highs and sweep_es_highs_key_level else (sweep_es_highs["sweep_level"] if sweep_es_highs else sweep_es_highs_key_level["sweep_level"])
    #     invalidate_sweeps_highs = True
    #     print("102:")

    #     print("compre3: ", compression_sweep_data_es)
    #     es_swept_level = (
    #         max(sweep_es_highs["sweep_level"], sweep_es_highs_key_level["sweep_level"]) if sweep_es_highs is not None and sweep_es_highs_key_level is not None
    #         else sweep_es_highs["sweep_level"] if sweep_es_highs is not None
    #         else sweep_es_highs_key_level["sweep_level"] if sweep_es_highs_key_level is not None
    #         else None
    #     )
    #     if es_swept_level < compression_range_es["high"] and last_closed_es.high < compression_range_es["high"]:
    #         print("ES Sweep at highs rejected due to compression. invalidating sweep inside compression range")
    #         print("1021:")
    #         # sweep_es_highs = None
    #         # sweep_es_highs_key_level = None
    #         es_sweep_rejected_highs = True
    #     elif compression_sweep_data_es["count_high"] == 1 and es_ny_market_context.structure["range_low_swept"]:
    #         print("1012-1:")
    #         # price already swept compression low and is out of inducement phase, 
    #         # so expect sharp rejection because of liquidity
    #         es_sweep_rejected_highs = False
    #     elif compression_sweep_data_es["count_high"] >= 2:
    #         print("1022:")
    #         es_sweep_rejected_highs = False
    #     else:
    #         print("1023:")
    #         es_sweep_rejected_highs = False
    #         if abs(last_closed_es.high - compression_range_es["high"]) < 3:        
    #             print("1024:")        
    #             print("ES sweep at highs accepted but price near compression range. exercise caution")
    #             # add caution flag to sweep as the sweep is not deep and could be inducement
    #             # dont invalidate the sweep but use extra confirmation at final trade filter
    #             es_sweep_rejected_highs = False
    #             if sweep_es_highs is not None:
    #                 sweep_es_highs["caution"] = True
    #             if sweep_es_highs_key_level is not None:
    #                 sweep_es_highs_key_level["caution"] = True
                

    #  if both es and nq sweeps inside compression, invalidate sweeps
    #  store smt with sweeper information
    # if invalidate_sweeps_highs:
    #     print("103:")
    #     if es_sweep_rejected_highs and nq_sweep_rejected_highs:
    #         print("Both NQ and ES sweeps at highs rejected due to compression. no smt, invalidating all sweeps inside compression range")
    #         print("1031:")
    #         sweep_nq_highs = None
    #         sweep_nq_highs_key_level = None
    #         sweep_es_highs = None
    #         sweep_es_highs_key_level = None
    #     elif es_sweep_rejected_highs and not nq_sweep_rejected_highs:
    #         # smt with NQ as sweeper
    #         # TODO: here there could be no es compresion and candle closed above IB breakout. above flow is skipping this
    #         # as there is no compression on es es_sweep_rejected_highs is always truse
    #         print("1032:")
    #         nq_ny_market_context.sweep["is_smt_high"] = True
    #         es_ny_market_context.sweep["is_smt_high"] = True
    #         nq_ny_market_context.sweep["sweeper_high"] = "NQ"
    #         es_ny_market_context.sweep["sweeper_high"] = "NQ"
    #     elif nq_sweep_rejected_highs and not es_sweep_rejected_highs:
    #         # smt with NQ as sweeper
    #         # TODO: same as above 1032:
    #         print("1033:")
    #         nq_ny_market_context.sweep["is_smt_high"] = True
    #         es_ny_market_context.sweep["is_smt_high"] = True
    #         nq_ny_market_context.sweep["sweeper_high"] = "ES"
    #         es_ny_market_context.sweep["sweeper_high"] = "ES"
    #     else:
    #         print("1034:")
    #         # valid sweep with no smt
    #         nq_ny_market_context.sweep["is_smt_high"] = False
    #         es_ny_market_context.sweep["is_smt_high"] = False
    #         nq_ny_market_context.sweep["sweeper_high"] = None
    #         es_ny_market_context.sweep["sweeper_high"] = None
        

    # if is_post_1AM_IB and is_compression_nq and (sweep_nq_lows or sweep_nq_lows_key_level) and last_closed_nq.open > compression_range_nq["low"] and last_closed_nq.open < compression_range_nq["high"]:
    #     print("sweep_nq_lows: ", sweep_nq_lows)
    #     print("104:")
    #     if sweep_nq_lows is not None:
    #         print("sweep_nq_lows: ", sweep_nq_lows["sweep_level"])
    #     print("sweep_nq_lows_key_level: ", sweep_nq_lows_key_level)
    #     print("last_closed_nq: ", last_closed_nq)
    #     print("compression_range_nq: ", compression_range_nq)
    #     # nq_swept_level = min(sweep_nq_lows["sweep_level"], sweep_nq_lows_key_level["sweep_level"]) if sweep_nq_lows and sweep_nq_lows_key_level else (sweep_nq_lows["sweep_level"] if sweep_nq_lows else sweep_nq_lows_key_level["sweep_level"])
    #     invalidate_sweeps_lows = True
    #     nq_swept_level = (
    #         min(sweep_nq_lows["sweep_level"], sweep_nq_lows_key_level["sweep_level"])
    #         if sweep_nq_lows is not None and sweep_nq_lows_key_level is not None
    #         else sweep_nq_lows["sweep_level"] if sweep_nq_lows is not None
    #         else sweep_nq_lows_key_level["sweep_level"] if sweep_nq_lows_key_level is not None
    #         else None
    #     )
    #     print("nq swept level 1: ", nq_swept_level)
    #     print("com r low 2: ", compression_range_nq["low"])
    #     print("last closed low 3: ", last_closed_nq.low)
        
    #     if nq_swept_level > compression_range_nq["low"] and last_closed_nq.low > compression_range_nq["low"]:
    #         print("NQ Sweep at lows rejected due to compression. invalidating sweep inside compression range")
    #         print("section 4")
    #         # sweep_nq_lows = None
    #         # sweep_nq_lows_key_level = None
    #         nq_sweep_rejected_lows = True
    #     elif compression_sweep_data_nq["count_low"] == 1 and nq_ny_market_context.structure["range_high_swept"]:
    #         print("1012-1:")
    #         # price already swept compression low and is out of inducement phase, 
    #         # so expect sharp rejection because of liquidity
    #         nq_sweep_rejected_lows = False
    #     elif compression_sweep_data_nq["count_low"] >= 2:
    #         print("section 5")
    #         # if sweep is previous candle low then be cautious, wait for displacement or one more sweep
    #         prev_to_last_closed_nq = nq_30m[i - 2]
    #         print("prev_to_last_closed_nq: ", prev_to_last_closed_nq.low)
    #         if nq_swept_level == prev_to_last_closed_nq.low:
    #             print("section 5.1")
    #             nq_sweep_rejected_lows = True
    #         else:
    #             nq_sweep_rejected_lows = False
    #     else:
    #         print("section 6")
    #         nq_sweep_rejected_lows = False
    #         print("compression_range_nq: ", compression_range_nq)
    #         print("last_closed_nq: ", last_closed_nq.low)
    #         if abs(last_closed_nq.low - compression_range_nq["low"]) < 10:
    #             print("section 7")
    #             print("NQ sweep at lows accepted but price near compression range. exercise caution: ", abs(last_closed_nq.low - compression_range_nq["low"]))
    #             # add caution flag to sweep as the sweep is not deep and could be inducement
    #             # dont invalidate the sweep but use extra confirmation at final trade filter
    #             nq_sweep_rejected_lows = False
    #             if sweep_nq_lows is not None:
    #                 sweep_nq_lows["caution"] = True
    #             if sweep_nq_lows_key_level is not None:
    #                 sweep_nq_lows_key_level["caution"] = True
    # print("section 8: nq_sweep_rejected_lows: ", nq_sweep_rejected_lows)
    # if is_post_1AM_IB and is_compression_es and (sweep_es_lows or sweep_es_lows_key_level) and last_closed_es["open"] > compression_range_es["low"] and last_closed_es["open"] < compression_range_es["high"]:
    #     # es_swept_level = min(sweep_es_lows["sweep_level"], sweep_es_lows_key_level["sweep_level"]) if sweep_es_lows and sweep_es_lows_key_level else (sweep_es_lows["sweep_level"] if sweep_es_lows else sweep_es_lows_key_level["sweep_level"])
    #     invalidate_sweeps_lows = True
    #     print("105:")
    #     es_swept_level = (
    #         min(sweep_es_lows["sweep_level"], sweep_es_lows_key_level["sweep_level"])
    #         if sweep_es_lows is not None and sweep_es_lows_key_level is not None
    #         else sweep_es_lows["sweep_level"] if sweep_es_lows is not None
    #         else sweep_es_lows_key_level["sweep_level"] if sweep_es_lows_key_level is not None
    #         else None
    #     )
    #     if es_swept_level > compression_range_es["low"] and last_closed_es.low > compression_range_es["low"]:
    #         print("ES Sweep at lows rejected due to compression. invalidating sweep inside compression range")
    #         # sweep_es_lows = None
    #         # sweep_es_lows_key_level = None
    #         es_sweep_rejected_lows = True
    #     elif compression_sweep_data_es["count_low"] == 1 and es_ny_market_context.structure["range_high_swept"]:
    #         print("1012-1:")
    #         # price already swept compression low and is out of inducement phase, 
    #         # so expect sharp rejection because of liquidity
    #         es_sweep_rejected_lows = False
    #     elif compression_sweep_data_es["count_low"] >= 2:
    #         es_sweep_rejected_highs = False
    #     else:
    #         es_sweep_rejected_lows = False
    #         print("last_closed_es low: ", last_closed_es.low, "compression_range_es low: ", compression_range_es["low"])
    #         if abs(last_closed_es.low - compression_range_es["low"]) < 3:
    #             print("last_closed_es low: ", last_closed_es.low, "compression_range_es low: ", compression_range_es["low"])
    #             print("ES sweep at lows accepted but price near compression range. exercise caution", abs(last_closed_es.low - compression_range_es["low"]))
    #             es_sweep_rejected_lows = True
    #             # add caution flag to sweep as the sweep is not deep and could be inducement
    #             # dont invalidate the sweep but use extra confirmation at final trade filter
    #             es_sweep_rejected_lows = False
    #             if sweep_es_lows is not None:
    #                 sweep_es_lows["caution"] = True
    #             if sweep_es_lows_key_level is not None:
    #                 sweep_es_lows_key_level["caution"] = True
    # #  if both es and nq sweeps at lows inside compression, invalidate sweeps
    # if invalidate_sweeps_lows:
    #     print("106:")
    #     if es_sweep_rejected_lows and nq_sweep_rejected_lows:
    #         print("Both NQ and ES sweeps at lows rejected due to compression. invalidating all sweeps inside compression range")
    #         sweep_nq_lows = None
    #         sweep_nq_lows_key_level = None
    #         sweep_es_lows = None
    #         sweep_es_lows_key_level = None
    #     elif es_sweep_rejected_lows and not nq_sweep_rejected_lows:
    #         # smt with NQ as sweeper
    #         nq_ny_market_context.sweep["is_smt_low"] = True
    #         es_ny_market_context.sweep["is_smt_low"] = True
    #         nq_ny_market_context.sweep["sweeper_low"] = "NQ"
    #         es_ny_market_context.sweep["sweeper_low"] = "NQ"
    #     elif nq_sweep_rejected_lows and not es_sweep_rejected_lows:
    #         # smt with ES as sweeper
    #         nq_ny_market_context.sweep["is_smt_low"] = True
    #         es_ny_market_context.sweep["is_smt_low"] = True
    #         nq_ny_market_context.sweep["sweeper_low"] = "ES"
    #         es_ny_market_context.sweep["sweeper_low"] = "ES"
    #     else:
    #         # valid sweep with no smt
    #         nq_ny_market_context.sweep["is_smt_low"] = False
    #         es_ny_market_context.sweep["is_smt_low"] = False
    #         nq_ny_market_context.sweep["sweeper_low"] = None
    #         es_ny_market_context.sweep["sweeper_low"] = None
    # # ----------------------------------
    
    # london session
    
    # compression -> expansion -> re-compression
    # 1am Ib is engulfing - reset candidates. price will go into re-compression and then manipulate 
    # and expand. here is we are basically ignoring continuation signals from the first 7hr candle if there is compression detected because of the potential for manipulation and false breakouts. we will wait for a clean breakout from the compression range and then look for continuation signals. this is especially important for the first 7hr candle because it sets the tone for the rest of the day and is more likely to be manipulated. by ignoring continuation signals from the first 7hr candle in a compression scenario, we can avoid getting caught in false breakouts and increase our chances of identifying genuine continuation setups later in the day when the price breaks out of the compression range.
    # if (compression_flags_nq["engulfing_1_over_18"] or compression_flags_es["engulfing_1_over_18"]) and dt_current.hour == 2 and dt_current.minute == 0:
    #     # at the formation of engulfing 1am IB reset all candidates and current candle sweeps
    #     # this is not true. the price movement can be directional in the direction of IB. 
    #     # so 1am can sweep one side and also sweep the other side with strong body which
    #     # can continue in IB direction when there is a strong body or not recompression
    #     print("Engulfing compression detected in NQ. rejecting all sweeps for the first 7hr candle to avoid false breakouts and manipulation. waiting for a clean breakout from the compression range before looking for continuation signals.")
    #     print("commenting")
    #     # sweep_nq_highs = None
    #     # sweep_nq_highs_key_level = None
    #     # sweep_nq_lows = None
    #     # sweep_nq_lows_key_level = None
    #     # sweep_es_highs = None
    #     # sweep_es_highs_key_level = None
    #     # sweep_es_lows = None
    #     # sweep_es_lows_key_level = None
    #     # runtime.nq_buy_candidate.reset()
    #     # runtime.nq_sell_candidate.reset()
    #     # runtime.es_buy_candidate.reset()
    #     # runtime.es_sell_candidate.reset()
    # # sweep detection at previous hour highs and lows

    # if not sweep_nq and not sweep_es:
    #     continue
    # if sweep_nq and not sweep_nq["sweep_key_level"]:
    #     continue
    # print("Liquidity levels NQ:", liquidity_nq)
    # print("Liquidity levels ES:", liquidity_es)
    # print("nq seven hour candle: ", nq_seven_hour_builder.candles["1AM"].values())
    # print("nq seven hour candle: ", nq_seven_hour_builder.candles["8AM"].values())
    # print("nq seven hour candle: ", nq_seven_hour_builder.candles["3PM"].values())
    
    # capture key level sweep separately, 1hr sweep

    # if sweep_nq and sweep_nq["sweep_key_level"]:
    # if sweep_nq_highs or sweep_nq_key_level_highs

    
    if sweep_nq_highs or sweep_nq_highs_key_level:
        if sweep_nq_highs_key_level:
            print("SWEEP DETECTED NQ Highs at Key Level:", sweep_nq_highs_key_level)
            # runtime.nq_sell_candidate.register_sweep(sweep_nq_highs_key_level["timestamp"], sweep_nq_highs_key_level["sweep_candle_high"], sweep_nq_highs_key_level["sweep_time"], sweep_nq_highs_key_level["sweep_and_ob_confirmed"], sweep_nq_highs_key_level["sweep_and_ob_entry"], sweep_nq_highs_key_level["sweep_and_ob_ce_confirmed"], sweep_nq_highs_key_level["sweep_and_ob_ce_entry"], sweep_nq_highs_key_level["sweep_and_ob_confirmation_timestamp"], sweep_nq_highs_key_level["swept_levels"], "NQ", sweep_nq_highs_key_level["sweep_type"], sweep_nq_highs_key_level["sweep_candle"], sweep_nq_highs_key_level["sweep_level"], sweep_nq_highs_key_level.get("caution", False))
            if sweep_nq_highs_key_level["is_valid"]:
                runtime.nq_sell_candidate.register_sweep(sweep_nq_highs_key_level)
            
        elif sweep_nq_highs:
            print("SWEEP DETECTED NQ Highs:", sweep_nq_highs)
            # runtime.nq_sell_candidate.register_sweep(sweep_nq_highs["timestamp"], sweep_nq_highs["sweep_candle_high"], sweep_nq_highs["sweep_time"], sweep_nq_highs["sweep_and_ob_confirmed"], sweep_nq_highs["sweep_and_ob_entry"], sweep_nq_highs["sweep_and_ob_ce_confirmed"], sweep_nq_highs["sweep_and_ob_ce_entry"], sweep_nq_highs["sweep_and_ob_confirmation_timestamp"], sweep_nq_highs["swept_levels"], "NQ", sweep_nq_highs["sweep_type"], sweep_nq_highs["sweep_candle"], sweep_nq_highs["sweep_level"], sweep_nq_highs.get("caution", False))
            if sweep_nq_highs["is_valid"]:
                runtime.nq_sell_candidate.register_sweep(sweep_nq_highs)
            
    if sweep_nq_lows or sweep_nq_lows_key_level:
        if sweep_nq_lows_key_level:
            print("SWEEP DETECTED NQ Lows at Key Level:", sweep_nq_lows_key_level)
            # runtime.nq_buy_candidate.register_sweep(sweep_nq_lows_key_level["timestamp"], sweep_nq_lows_key_level["sweep_candle_low"], sweep_nq_lows_key_level["sweep_time"], sweep_nq_lows_key_level["sweep_and_ob_confirmed"], sweep_nq_lows_key_level["sweep_and_ob_entry"], sweep_nq_lows_key_level["sweep_and_ob_ce_confirmed"], sweep_nq_lows_key_level["sweep_and_ob_ce_entry"], sweep_nq_lows_key_level["sweep_and_ob_confirmation_timestamp"], sweep_nq_lows_key_level["swept_levels"], "NQ", sweep_nq_lows_key_level["sweep_type"], sweep_nq_lows_key_level["sweep_candle"], sweep_nq_lows_key_level["sweep_level"], sweep_nq_lows_key_level.get("caution", False))
            if sweep_nq_lows_key_level["is_valid"]:
                runtime.nq_buy_candidate.register_sweep(sweep_nq_lows_key_level)
            
        elif sweep_nq_lows:
            print("Sweep detected NQ Lows:", sweep_nq_lows)
            # runtime.nq_buy_candidate.register_sweep(sweep_nq_lows["timestamp"], sweep_nq_lows["sweep_candle_low"], sweep_nq_lows["sweep_time"], sweep_nq_lows["sweep_and_ob_confirmed"], sweep_nq_lows["sweep_and_ob_entry"], sweep_nq_lows["sweep_and_ob_ce_confirmed"], sweep_nq_lows["sweep_and_ob_ce_entry"], sweep_nq_lows["sweep_and_ob_confirmation_timestamp"], sweep_nq_lows["swept_levels"], "NQ", sweep_nq_lows["sweep_type"], sweep_nq_lows["sweep_candle"], sweep_nq_lows["sweep_level"], sweep_nq_lows.get("caution", False))
            if sweep_nq_lows["is_valid"]:
                runtime.nq_buy_candidate.register_sweep(sweep_nq_lows)
            


    if sweep_es_highs or sweep_es_highs_key_level:
        if sweep_es_highs_key_level:
            print("SWEEP DETECTED ES Highs at Key Level:", sweep_es_highs_key_level)
            # runtime.es_sell_candidate.register_sweep(sweep_es_highs_key_level["timestamp"], sweep_es_highs_key_level["sweep_candle_high"], sweep_es_highs_key_level["sweep_time"], sweep_es_highs_key_level["sweep_and_ob_confirmed"], sweep_es_highs_key_level["sweep_and_ob_entry"], sweep_es_highs_key_level["sweep_and_ob_ce_confirmed"], sweep_es_highs_key_level["sweep_and_ob_ce_entry"], sweep_es_highs_key_level["sweep_and_ob_confirmation_timestamp"], sweep_es_highs_key_level["swept_levels"], "ES", sweep_es_highs_key_level["sweep_type"], sweep_es_highs_key_level["sweep_candle"], sweep_es_highs_key_level["sweep_level"], sweep_es_highs_key_level.get("caution", False))
            if sweep_es_highs_key_level["is_valid"]:
                runtime.es_sell_candidate.register_sweep(sweep_es_highs_key_level)
            # else:
            #     runtime.es_sell_candidate.reset()
        elif sweep_es_highs:     
            print("SWEEP DETECTED ES Highs:", sweep_es_highs)
            # runtime.es_sell_candidate.register_sweep(sweep_es_highs["timestamp"], sweep_es_highs["sweep_candle_high"], sweep_es_highs["sweep_time"], sweep_es_highs["sweep_and_ob_confirmed"], sweep_es_highs["sweep_and_ob_entry"], sweep_es_highs["sweep_and_ob_ce_confirmed"], sweep_es_highs["sweep_and_ob_ce_entry"], sweep_es_highs["sweep_and_ob_confirmation_timestamp"], sweep_es_highs["swept_levels"], "ES", sweep_es_highs["sweep_type"], sweep_es_highs["sweep_candle"], sweep_es_highs["sweep_level"], sweep_es_highs.get("caution", False))
            if sweep_es_highs["is_valid"]:
                runtime.es_sell_candidate.register_sweep(sweep_es_highs)
            # else:
            #     runtime.es_sell_candidate.reset()
            
    
    if sweep_es_lows or sweep_es_lows_key_level:
        if sweep_es_lows_key_level:
            print("SWEEP DETECTED ES Lows at Key Level:", sweep_es_lows_key_level)
            # runtime.es_buy_candidate.register_sweep(sweep_es_lows_key_level["timestamp"], sweep_es_lows_key_level["sweep_candle_low"], sweep_es_lows_key_level["sweep_time"], sweep_es_lows_key_level["sweep_and_ob_confirmed"], sweep_es_lows_key_level["sweep_and_ob_entry"], sweep_es_lows_key_level["sweep_and_ob_ce_confirmed"], sweep_es_lows_key_level["sweep_and_ob_ce_entry"], sweep_es_lows_key_level["sweep_and_ob_confirmation_timestamp"], sweep_es_lows_key_level["swept_levels"], "ES", sweep_es_lows_key_level["sweep_type"], sweep_es_lows_key_level["sweep_candle"], sweep_es_lows_key_level["sweep_level"], sweep_es_lows_key_level.get("caution", False))
            if sweep_es_lows_key_level["is_valid"]:
                runtime.es_buy_candidate.register_sweep(sweep_es_lows_key_level)
            
        elif sweep_es_lows:
            print("Sweep detected ES Lows:", sweep_es_lows)
            # runtime.es_buy_candidate.register_sweep(sweep_es_lows["timestamp"], sweep_es_lows["sweep_candle_low"], sweep_es_lows["sweep_time"], sweep_es_lows["sweep_and_ob_confirmed"], sweep_es_lows["sweep_and_ob_entry"], sweep_es_lows["sweep_and_ob_ce_confirmed"], sweep_es_lows["sweep_and_ob_ce_entry"], sweep_es_lows["sweep_and_ob_confirmation_timestamp"], sweep_es_lows["swept_levels"], "ES", sweep_es_lows["sweep_type"], sweep_es_lows["sweep_candle"], sweep_es_lows["sweep_level"], sweep_es_lows.get("caution", False))
            if sweep_es_lows["is_valid"]:
                runtime.es_buy_candidate.register_sweep(sweep_es_lows)
            

    #  continue if there are no active candidates

    if not runtime.nq_buy_candidate.active and not runtime.nq_sell_candidate.active and not runtime.es_sell_candidate.active and not runtime.es_buy_candidate.active:
        return

    # if (
        # not (runtime.nq_buy_candidate.active and not runtime.nq_buy_candidate.alert_sent) 
        # and not (runtime.nq_sell_candidate.active and not runtime.nq_sell_candidate.alert_sent)
        # and not (runtime.es_buy_candidate.active and not runtime.es_buy_candidate.alert_sent)  
        # and not (runtime.es_sell_candidate.active and not runtime.es_sell_candidate.alert_sent)
    # ):
        # return


    # print for debug
    if runtime.nq_buy_candidate.active:
        print("Nq Buy candidate active:", runtime.nq_buy_candidate.active,
            "| NQ sweep at:", runtime.nq_buy_candidate.sweep_timestamp, "| NQ ob:", runtime.nq_buy_candidate.ob_data)
    if runtime.nq_sell_candidate.active:
        print("Nq Sell candidate active:", runtime.nq_sell_candidate.active,
            "| NQ sweep at:", runtime.nq_sell_candidate.sweep_timestamp)
    if runtime.es_buy_candidate.active:
        print("Es Buy candidate active:", runtime.es_buy_candidate.active,
            "| ES sweep at:", runtime.es_buy_candidate.sweep_timestamp)
    if runtime.es_sell_candidate.active:
        print("Es Sell candidate active:", runtime.es_sell_candidate.active,
            "| ES sweep at:", runtime.es_sell_candidate.sweep_timestamp)

    # smt = detect_smt_dual(
    # nq_30m[:i],
    # es_30m[:i])

    # if not smt["smt_confirmed"]:
    #     continue

    # print("SMT CONFIRMED:", smt)

    # ob = detect_30m_order_block(
    # nq_30m[:i],
    # direction="SHORT" if sweep["side"] == "buy_side" else "LONG"
    # )
    # --- NQ OB detection ---
    # call OB detector for both candidates if either is active
    # we dont need to skip once sweep and ob is formed
    # continue to detect OB, in case of smt if there is not sweep on ES but on NQ, and ES forms OB we can alert SMT signal
    # if runtime.nq_buy_candidate.active and not runtime.nq_buy_candidate.sweep_and_ob_confirmed or runtime.es_buy_candidate.active and not runtime.es_buy_candidate.sweep_and_ob_confirmed:
    last_30_candles_nq = candle_repo.get_last_n(
        contract=runtime.nq_contract,
        timeframe=30,
        end=current_30m_start_utc,
        n=30,
    )
    last_30_candles_es = candle_repo.get_last_n(
        contract=runtime.es_contract,
        timeframe=30,
        end=current_30m_start_utc,
        n=30,
    )
    
    if runtime.nq_buy_candidate.active or runtime.es_buy_candidate.active:

        nq_ob = detect_30m_order_block(last_30_candles_nq, runtime.nq_buy_candidate, runtime.es_buy_candidate, last_closed_es)

        if nq_ob:
            runtime.nq_buy_candidate.register_ob(nq_ob)

        es_ob = detect_30m_order_block(last_30_candles_es, runtime.es_buy_candidate, runtime.nq_buy_candidate, last_closed_nq)
        if es_ob:
            runtime.es_buy_candidate.register_ob(es_ob)

    if runtime.nq_sell_candidate.active or runtime.es_sell_candidate.active:
        # print("calling detect 30m OB")
        nq_ob = detect_30m_order_block(last_30_candles_nq, runtime.nq_sell_candidate, runtime.es_sell_candidate, last_closed_es)
        # print("nq ob: ", nq_ob)
        if nq_ob:
            runtime.nq_sell_candidate.register_ob(nq_ob)

        es_ob = detect_30m_order_block(last_30_candles_es, runtime.es_sell_candidate, runtime.nq_sell_candidate, last_closed_nq)
        # print("es ob: ", es_ob)
        if es_ob:
            runtime.es_sell_candidate.register_ob(es_ob)
            # print("es sell candidate OB: ", runtime.es_sell_candidate.ob_data)
        
    #  confirmation of sweep on or actual ob detection
    
    if (runtime.nq_buy_candidate.sweep_and_ob_confirmed or runtime.nq_buy_candidate.ob_confirmed):
        runtime.nq_buy_candidate.final_ob_confirmed = True
    if (runtime.nq_sell_candidate.sweep_and_ob_confirmed or runtime.nq_sell_candidate.ob_confirmed):
        runtime.nq_sell_candidate.final_ob_confirmed = True
    if (runtime.es_buy_candidate.sweep_and_ob_confirmed or runtime.es_buy_candidate.ob_confirmed):
        runtime.es_buy_candidate.final_ob_confirmed = True
    if (runtime.es_sell_candidate.sweep_and_ob_confirmed or runtime.es_sell_candidate.ob_confirmed):
        runtime.es_sell_candidate.final_ob_confirmed = True

    if runtime.es_sell_candidate.final_ob_confirmed and runtime.es_sell_candidate.sweep_timestamp is None:
        if not runtime.nq_sell_candidate.final_ob_confirmed:
            print("ES no sweep and OB confirmed but NQ ob not confirmed. resetting ES sell candidate")
            runtime.es_sell_candidate.reset()
    if runtime.es_buy_candidate.final_ob_confirmed and runtime.es_buy_candidate.sweep_timestamp is None:
        if not runtime.nq_buy_candidate.final_ob_confirmed:
            print("ES no sweep and OB confirmed but NQ ob not confirmed. resetting ES buy candidate")
            runtime.es_buy_candidate.reset()
    if runtime.nq_sell_candidate.final_ob_confirmed and runtime.nq_sell_candidate.sweep_timestamp is None:
            if not runtime.es_sell_candidate.final_ob_confirmed:
                print("NQ no sweep and OB confirmed but ES ob not confirmed. resetting NQ sell candidate")
                runtime.nq_sell_candidate.reset()
    if runtime.nq_buy_candidate.final_ob_confirmed and runtime.nq_buy_candidate.sweep_timestamp is None:
        if not runtime.es_buy_candidate.final_ob_confirmed:
            print("NQ no sweep and OB confirmed but ES ob not confirmed. resetting NQ buy candidate")
            runtime.nq_buy_candidate.reset()
    
    
    # we can continue if no OBs found for active candidates
    should_continue = False
    if (runtime.nq_buy_candidate.active and not runtime.nq_buy_candidate.final_ob_confirmed) and (runtime.es_buy_candidate.active and not runtime.es_buy_candidate.final_ob_confirmed) and (runtime.nq_sell_candidate.active and not runtime.nq_sell_candidate.final_ob_confirmed) and (runtime.es_sell_candidate.active and not runtime.es_sell_candidate.final_ob_confirmed):
        print("should continue: nq, es buy candidate not ready ", should_continue)
        should_continue = True
    
    if should_continue:
        return
    
    # check smt once OB is confirmed, as it will be confirmation for smt to hold
    key_level_bullish_smt_result = detect_bullish_smt_key_levels(runtime.nq_buy_candidate.swept_levels,
        runtime.es_buy_candidate.swept_levels)
    key_level_bearish_smt_result = detect_bearish_smt_key_levels(runtime.nq_sell_candidate.swept_levels,
        runtime.es_sell_candidate.swept_levels)
    
    bullish_30m_swing_smt, bearish_30m_swing_smt = detect_30m_swing_smt(nq_valid_swing_highs, nq_valid_swing_lows, es_valid_swing_highs, es_valid_swing_lows, last_closed_nq, last_closed_es)
    
    if bullish_30m_swing_smt is None and bearish_30m_swing_smt is None:
        print('no smt result')
    else:
        # print("30m swing bullish smt, bearish smt: ", bullish_30m_swing_smt, bearish_30m_swing_smt)
        print("30m swing bullish smt, bearish smt: commenting details")
    
    if key_level_bullish_smt_result is None and key_level_bearish_smt_result is None:
        print("no key level smt")
    else:
        # print("key_level_bullish_smt_result: ", key_level_bullish_smt_result)
        # print("key_level_bearish_smt_result: ", key_level_bearish_smt_result)
        print("key level smt resut commenting")
    # detect smt at key level
    # print("nq keys: ", nq.keys())
    # nq_1h_filtered = filter_htf_candles(nq["1h"], current_30m_start)
    # print("nq_1h_filtered: ", nq_1h_filtered)
    nq_1h_filtered = nq_1h_candles
    es_1h_filtered = es_1h_candles
    nq_1h_filtered = candle_repo.get_last_n(
        contract=runtime.nq_contract,
        timeframe=60,
        end=current_30m_start_utc,
        n=40,
    )
    es_1h_filtered = candle_repo.get_last_n(
        contract=runtime.es_contract,
        timeframe=60,
        end=current_30m_start_utc,
        n=40,
    )
    previous_2_nq_1h_candles = nq_1h_filtered[-2:]
    previous_2_es_1h_candles = es_1h_filtered[-2:]
    nq_4h_filtered = candle_repo.get_last_n(
        contract=runtime.nq_contract,
        timeframe=240,
        end=current_30m_start_utc,
        n=10,
    )
    es_4h_filtered = candle_repo.get_last_n(
        contract=runtime.es_contract,
        timeframe=240,
        end=current_30m_start_utc,
        n=10,
    )
    previous_2_nq_4h_candles = nq_4h_filtered[-2:]
    previous_2_es_4h_candles = es_4h_filtered[-2:]
    nq_7h_filtered = candle_repo.get_last_n(
        contract=runtime.nq_contract,
        timeframe=420,
        end=current_30m_start_utc,
        n=10,
    )
    es_7h_filtered = candle_repo.get_last_n(
        contract=runtime.es_contract,
        timeframe=420,
        end=current_30m_start_utc,
        n=10,
    )
    previous_2_nq_7h_candles = nq_7h_filtered[-2:]
    previous_2_es_7h_candles = es_7h_filtered[-2:]

    nq_1d_filtered = candle_repo.get_last_n(
        contract=runtime.nq_contract,
        timeframe=1440,
        end=current_30m_start_utc,
        n=30,
    )
    es_1d_filtered = candle_repo.get_last_n(
        contract=runtime.es_contract,
        timeframe=1440,
        end=current_30m_start_utc,
        n=30,
    )
    previous_2_nq_daily_candles = nq_1d_filtered[-2:]
    previous_2_es_daily_candles = es_1d_filtered[-2:]

    
    # print("es_1h_filtered: ", es_1h_filtered)
    print("pre detect smt")
    print("bullish_smt_1h: ", runtime.nq_market_context.bullish_smt_1h)
    print("bearish_smt_1h: ", runtime.nq_market_context.bearish_smt_1h)
    # detect smt at 1h
    h1_bullish_smt, h1_bearish_smt = detect_htf_smt_precise(nq_1h_filtered, es_1h_filtered)
    
    # consolidating the smt broader from detect_htf_smt_liquidity into htf layer
    h1_bullish_smt_liquidity, h1_bearish_smt_liquidity = detect_htf_smt_liquidity(nq_1h_filtered, es_1h_filtered, "1h_liquidity", 30)
    h4_bullish_smt_liquidity, h4_bearish_smt_liquidity = detect_htf_smt_liquidity(nq_4h_filtered, es_4h_filtered, "4h_liquidity", 8)
    h7_bullish_smt_liquidity, h7_bearish_smt_liquidity = detect_htf_smt_liquidity(nq_7h_filtered, es_7h_filtered, "7h_liquidity", 8)
    
    runtime.smt_context["1h_htf_bullish"] = h1_bullish_smt_liquidity
    runtime.smt_context["1h_htf_bearish"] = h1_bearish_smt_liquidity
    runtime.smt_context["4h_htf_bullish"] = h4_bullish_smt_liquidity
    runtime.smt_context["4h_htf_bearish"] = h4_bearish_smt_liquidity
    runtime.smt_context["7h_htf_bullish"] = h7_bullish_smt_liquidity
    runtime.smt_context["7h_htf_bearish"] = h7_bearish_smt_liquidity

    print("recent_smt 4h: ", h4_bullish_smt_liquidity, h4_bearish_smt_liquidity)
    print("recent_smt 7h: ", h7_bullish_smt_liquidity, h7_bearish_smt_liquidity)
    if h1_bullish_smt is not None or h1_bearish_smt is not None:
        # store smt details in market context and update when it fails
        print("h1 bullish smt, bearish smt: ", h1_bullish_smt, h1_bearish_smt)
        runtime.nq_market_context.update_1h_smt(h1_bullish_smt, h1_bearish_smt)
    # check if smt is holdinh
    runtime.nq_market_context.update_1h_smt_status(last_closed_nq, last_closed_es)

    if h1_bullish_smt_liquidity is not None or h1_bearish_smt_liquidity is not None:
        # store smt details in market context and update when it fails
        print("h1 bullish smt liquidity, bearish smt liquidity: ", h1_bullish_smt_liquidity, h1_bearish_smt_liquidity)
        runtime.nq_market_context.update_1h_smt_liquidity(h1_bullish_smt_liquidity, h1_bearish_smt_liquidity)
    
    # detect daily smt at current session high and low
    # nq_1d_filtered = filter_daily_candles(nq["1d"], current_30m_start)
    # print("nq_1h_filtered: ", nq_1h_filtered)
    
    # es_1d_filtered = filter_daily_candles(es["1d"], current_30m_start)
    # print("es_1h_filtered: ", es_1h_filtered)
    

    d1_bullish_smt, d1_bearish_smt = detect_daily_smt_precise(nq_1d_filtered, es_1d_filtered, {"session_high": runtime.nq_market_context.session_high, "session_low": runtime.nq_market_context.session_low}, {"session_high": runtime.es_market_context.session_high, "session_low": runtime.es_market_context.session_low})
    nq_1h_valid_swing_lows, nq_1h_valid_swing_highs = get_valid_swings(nq_1h_filtered)
    es_1h_valid_swing_lows, es_1h_valid_swing_highs = get_valid_swings(es_1h_filtered)
    
    # htf smt - 4h
    if is_4h_candle_close:
        htf_4h_bullish_smt, htf_4h_bearish_smt = detect_4h_smt(
            previous_2_nq_4h_candles,
            previous_2_es_4h_candles,
        )
        if htf_4h_bullish_smt:
            runtime.smt_context["4h_previous_bullish"] = htf_4h_bullish_smt

        if htf_4h_bearish_smt:
            runtime.smt_context["4h_previous_bearish"] = htf_4h_bearish_smt
    
    # htf smt - 7h
    if is_7h_candle_close:
        htf_7h_bullish_smt, htf_7h_bearish_smt = detect_7h_smt(
            previous_2_nq_7h_candles,
            previous_2_es_7h_candles,
        )
        if htf_7h_bullish_smt:
            runtime.smt_context["7h_previous_bullish"] = htf_7h_bullish_smt

        if htf_7h_bearish_smt:
            runtime.smt_context["7h_previous_bearish"] = htf_7h_bearish_smt
    
    # htf smt - 7h
    if is_daily_candle_close:
        htf_daily_bullish_smt, htf_daily_bearish_smt = detect_daily_smt(
            previous_2_nq_daily_candles,
            previous_2_es_daily_candles,
        )
        if htf_daily_bullish_smt:
            runtime.smt_context["daily_previous_bullish"] = htf_daily_bullish_smt

        if htf_daily_bearish_smt:
            runtime.smt_context["daily_previous_bearish"] = htf_daily_bearish_smt

    
    
    # current candle htf smt on 4h, 7h and daily, updated at each 30m candle close
    current_4h_bullish_smt, current_4h_bearish_smt = detect_current_4h_smt(
        nq_last_10_30m_candles = historical_nq_30m[-10:],
        es_last_10_30m_candles = historical_es_30m[-10:],
        previous_nq_4h=nq_4h_filtered[-1],
        previous_es_4h=es_4h_filtered[-1],
        last_closed_nq_30m_candle=last_closed_nq,
        last_closed_es_30m_candle=last_closed_es
    )
    runtime.smt_context["4h_current_bullish"] = current_4h_bullish_smt
    runtime.smt_context["4h_current_bearish"] = current_4h_bearish_smt

    current_7h_bullish_smt, current_7h_bearish_smt = detect_current_7h_smt(
        nq_last_16_30m_candles = historical_nq_30m[-16:],
        es_last_16_30m_candles = historical_es_30m[-16:],
        previous_nq_7h=nq_7h_filtered[-1],
        previous_es_7h=es_7h_filtered[-1],
        last_closed_nq_30m_candle=last_closed_nq,
        last_closed_es_30m_candle=last_closed_es
    )
    runtime.smt_context["7h_current_bullish"] = current_7h_bullish_smt
    runtime.smt_context["7h_current_bearish"] = current_7h_bearish_smt

    current_day_bullish_smt, current_day_bearish_smt = detect_current_day_smt(
        current_nq_day_high = runtime.nq_market_context.session_high,
        current_es_day_high = runtime.es_market_context.session_high,
        current_nq_day_low = runtime.nq_market_context.session_low,
        current_es_day_low = runtime.es_market_context.session_low,
        nq_pdh = runtime.nq_pdh,
        es_pdh = runtime.es_pdh,
        nq_pdl = runtime.nq_pdl,
        es_pdl = runtime.es_pdl,
        current_timestamp = last_closed_nq.timestamp,
    )
    runtime.smt_context["daily_current_bullish"] = current_day_bullish_smt
    runtime.smt_context["daily_current_bearish"] = current_day_bearish_smt

    # update smt context
    update_smt_context(runtime=runtime, last_closed_es=last_closed_es, last_closed_nq=last_closed_nq)


    
    # short term smt detection
    short_term_bullish_smt, short_term_bearish_smt = detect_short_term_smt(
        nq_30m_swings_high= nq_valid_swing_highs,
        nq_30m_swings_low= nq_valid_swing_lows,
        es_30m_swings_high= es_valid_swing_highs,
        es_30m_swings_low= es_valid_swing_lows,
        nq_1h_swings_high= nq_1h_valid_swing_highs,
        nq_1h_swings_low= nq_1h_valid_swing_lows,
        es_1h_swings_high= es_1h_valid_swing_highs,
        es_1h_swings_low= es_1h_valid_swing_lows,
        previous_3_nq_30m_candles= previous_3_nq_30m_candles,
        previous_3_es_30m_candles= previous_3_es_30m_candles,
        previous_2_nq_1h_candles= previous_2_nq_1h_candles,
        previous_2_es_1h_candles= previous_2_es_1h_candles,
        current_nq_candle= last_closed_nq,
        current_es_candle= last_closed_es,
    )
    if key_level_bullish_smt_result:
        short_term_bullish_smt.extend(key_level_bullish_smt_result)

    if key_level_bearish_smt_result:
        short_term_bearish_smt.extend(key_level_bearish_smt_result)
    # Only update runtime context when a new SMT was detected
    if short_term_bullish_smt:
        runtime.smt_context["short_term_bullish"].extend(
            short_term_bullish_smt
        )

    if short_term_bearish_smt:
        runtime.smt_context["short_term_bearish"].extend(
            short_term_bearish_smt
        )
    # smt summary
    summary_bullish_smt, summary_bearish_smt = summary_smt(h7_bullish_smt_liquidity, h7_bearish_smt_liquidity, h4_bullish_smt_liquidity, h4_bearish_smt_liquidity, h1_bullish_smt_liquidity, h1_bearish_smt_liquidity, h1_bullish_smt, h1_bearish_smt, key_level_bullish_smt_result, key_level_bearish_smt_result, bullish_30m_swing_smt, bearish_30m_swing_smt)
    # print for debug
    print("Nq Buy candidate OB:", runtime.nq_buy_candidate.ob_confirmed, "| NQ sweep at:", runtime.nq_buy_candidate.sweep_timestamp,
        "| OB data:", runtime.nq_buy_candidate.ob_data, "| Final OB confirmed:", runtime.nq_buy_candidate.final_ob_confirmed)

    print("Nq Sell candidate OB:", runtime.nq_sell_candidate.ob_confirmed, "| NQ sweep at:", runtime.nq_sell_candidate.sweep_timestamp,
        "| OB data:", runtime.nq_sell_candidate.ob_data, "| Final OB confirmed:", runtime.nq_sell_candidate.final_ob_confirmed)

    print("Es Buy candidate OB:", runtime.es_buy_candidate.ob_confirmed, "| ES sweep at:", runtime.es_buy_candidate.sweep_timestamp,
        "| OB data:", runtime.es_buy_candidate.ob_data, "| Final OB confirmed:", runtime.es_buy_candidate.final_ob_confirmed)

    print("Es Sell candidate OB:", runtime.es_sell_candidate.ob_confirmed, "| ES sweep at:", runtime.es_sell_candidate.sweep_timestamp,
        "| OB data:", runtime.es_sell_candidate.ob_data, "| Final OB confirmed:", runtime.es_sell_candidate.final_ob_confirmed)


    fvg = None
    
    if runtime.nq_buy_candidate.final_ob_confirmed and not runtime.nq_buy_candidate.fvg_confirmed:
        print("Processing FVG for NQ Buy candidate")
        #  imbalance should be present between sweep time and Ob time

        fvg = detect_3m_imbalance_inside_ob_candle(
            # nq_3m,
            last_40_candles_3_nq,
            runtime.nq_buy_candidate,
            "NQ",
            last_closed_nq
        )
        if fvg:
            runtime.nq_buy_candidate.register_fvg(fvg)
            print("Bullish FVG detected:", fvg)
    
    if runtime.nq_sell_candidate.final_ob_confirmed and not runtime.nq_sell_candidate.fvg_confirmed:
        print("Processing FVG for NQ Sell candidate")

        fvg = detect_3m_imbalance_inside_ob_candle(
            # nq_3m,
            last_40_candles_3_nq,
            runtime.nq_sell_candidate,
            "NQ",
            last_closed_nq
        )
        print("bearish fvg: ", fvg)
        if fvg:
            runtime.nq_sell_candidate.register_fvg(fvg)
            print("Bearish FVG detected:", fvg)
    
    if runtime.es_buy_candidate.final_ob_confirmed and not runtime.es_buy_candidate.fvg_confirmed:
        print("Processing FVG for ES Buy candidate")

        fvg = detect_3m_imbalance_inside_ob_candle(
            # es_3m,
            last_40_candles_3_es,
            runtime.es_buy_candidate,
            "ES",
            last_closed_es
        )
        if fvg:
            runtime.es_buy_candidate.register_fvg(fvg)
            print("Bullish FVG detected:", fvg)

    if runtime.es_sell_candidate.final_ob_confirmed and not runtime.es_sell_candidate.fvg_confirmed:
        print("Processing FVG for ES Sell candidate")

        fvg = detect_3m_imbalance_inside_ob_candle(
            # es_3m,
            last_40_candles_3_es,
            runtime.es_sell_candidate,
            "ES",
            last_closed_es
        )
        if fvg:
            runtime.es_sell_candidate.register_fvg(fvg)
            print("Bearish FVG detected:", fvg)
    # changed from OR to AND, as FVG confirmation is a must, especially during NY open at 9:30
    #  if(runtime.nq_sell_candidate.fvg_confirmed and runtime.nq_sell_candidate.final_ob_confirmed):
    if(runtime.nq_sell_candidate.fvg_confirmed and runtime.nq_sell_candidate.final_ob_confirmed):
        print("NQ Sell candidate ready for alert. FVG confirmed:", runtime.nq_sell_candidate.fvg_confirmed, "| Final OB confirmed:", runtime.nq_sell_candidate.final_ob_confirmed, "| current candle time:", current_30m_start)
        # print("Market Context: ", nq_market_context.values())
    # else:
        # print("NQ Sell candidate NOT ready for alert. FVG confirmed:", runtime.nq_sell_candidate.fvg_confirmed, "| Sweep and OB confirmed:", runtime.nq_sell_candidate.sweep_and_ob_confirmed, "| current candle time:", current_30m_start)
        # print("Market Context: ", nq_market_context.values())
    if(runtime.nq_buy_candidate.fvg_confirmed and runtime.nq_buy_candidate.final_ob_confirmed):
        print("NQ buy candidate ready for alert. FVG confirmed:", runtime.nq_buy_candidate.fvg_confirmed, "| Final OB confirmed:", runtime.nq_buy_candidate.final_ob_confirmed, "| current candle time:", current_30m_start)
        # print("Market Context: ", nq_market_context.values())
    # else:
    #     print("NQ buy candidate NOT ready for alert. FVG confirmed:", runtime.nq_buy_candidate.fvg_confirmed, "| Sweep and OB confirmed:", runtime.nq_buy_candidate.sweep_and_ob_confirmed, "| current candle time:", current_30m_start)
        # print("Market Context: ", nq_market_context.values())
    if(runtime.es_sell_candidate.fvg_confirmed and runtime.es_sell_candidate.final_ob_confirmed):
        print("es Sell candidate ready for alert. FVG confirmed:", runtime.es_sell_candidate.fvg_confirmed, "| Final OB confirmed:", runtime.es_sell_candidate.final_ob_confirmed, "| current candle time:", current_30m_start)
        # print("Market Context: ", es_market_context.values())
    # else:
    #     print("ES Sell candidate NOT ready for alert. FVG confirmed:", runtime.es_sell_candidate.fvg_confirmed, "| Sweep and OB confirmed:", runtime.es_sell_candidate.sweep_and_ob_confirmed, "| current candle time:", current_30m_start)
        # print("Market Context: ", es_market_context.values())
    if(runtime.es_buy_candidate.fvg_confirmed and runtime.es_buy_candidate.final_ob_confirmed):
        print("ES buy candidate ready for alert. FVG confirmed:", runtime.es_buy_candidate.fvg_confirmed, "| Sweep and OB confirmed:", runtime.es_buy_candidate.sweep_and_ob_confirmed, "| Final OB confirmed:", runtime.es_buy_candidate.final_ob_confirmed, "| current candle time:", current_30m_start)
        # print("Market Context: ", es_market_context.values())
    # else:
    #     print("ES buy candidate NOT ready for alert. FVG confirmed:", runtime.es_buy_candidate.fvg_confirmed, "| Sweep and OB confirmed:", runtime.es_buy_candidate.sweep_and_ob_confirmed, "| current candle time:", current_30m_start)
        # print("Market Context: ", es_market_context.values())

    # filter alerts based on Market Context
    # send alert if FVG confirmed and alert not sent for that candidate

    # group contexts
    es_context = {
        "market_context": runtime.es_market_context,
        "weekly_context": runtime.es_weekly_state,
        "london_context": runtime.es_london_market_context,
        "newyork_context": runtime.es_ny_market_context,
        "liquidity_levels": runtime.liquidity_es,
        "auction_engine": runtime.es_auction_engine,
        
    }
    nq_context = {
        "market_context": runtime.nq_market_context,
        "weekly_context": runtime.nq_weekly_state,
        "london_context": runtime.nq_london_market_context,
        "newyork_context": runtime.nq_ny_market_context,
        "liquidity_levels": runtime.liquidity_nq,
        "auction_engine": runtime.nq_auction_engine,
        
    }

    if (runtime.nq_sell_candidate.fvg_confirmed and runtime.nq_sell_candidate.final_ob_confirmed) and not runtime.nq_sell_candidate.alert_sent:
        # filter using market context
        send = False
        if (runtime.nq_market_context.day_type == "reversal" or runtime.nq_market_context.day_type is None) and runtime.nq_market_context.bias == "bearish":
            send = True
        # filter based on SMT and other market context
        # if nq_market_context.atr_usage > 0.8:
        #     send = True
        send = check_for_reversal_setup_confirmation(runtime.current_window, runtime.smt_context, runtime.nq_weekly_state, runtime.nq_market_context, runtime.nq_london_market_context, runtime.nq_ny_market_context, runtime.nq_seven_hour_builder.candles, runtime.liquidity_nq, runtime.nq_sell_candidate, last_closed_nq, current_30m_start, summary_bullish_smt, summary_bearish_smt, es_context, runtime.es_sell_candidate, runtime.nq_auction_engine)
        print("nq rocket triggered: ", runtime.nq_ny_market_context.execution_state["rocket_triggered"])
        # check for alert at 9:30
        if send:
            # check for blocked time
            result = is_blocked_time(current_30m_start)
            if result:
                print("is blocked time (current_30m_start): ", current_30m_start)
                send = False
                print("send from blocked time: ", send)
            # current_last_closed_dt = to_ny_datetime(last_closed_nq.timestamp)
            # confirmation_dt = to_ny_datetime(runtime.nq_sell_candidate.confirmation_time)
            # if confirmation_dt < current_last_closed_dt:
            #     print("current time is ahead of confirmation time, not sending alert")
            #     send = False
            
            # check smt and other confirmations
            # if no smt, both es and nq should have OB with displacement
            # counter trend check later. candidate move might be finished. below condition disallows reversal
            # if runtime.nq_buy_candidate.alert_sent or runtime.es_buy_candidate.alert_sent:
            #     send = False
        print("send === ", send, "trade confirmation time: ", runtime.nq_sell_candidate.confirmation_time, "last_closed_candle: ", last_closed_nq.timestamp)
        if send:
            print("Market Context: ", runtime.nq_market_context.values())
            message = build_trade_alert(candle_repo = candle_repo, contract_id = runtime.nq_contract, candidate = runtime.nq_sell_candidate, liquidity_map = runtime.liquidity_nq, daily_atr = runtime.nq_daily_atr, current_time = current_30m_start)
            if message:
                execute_trade_and_log(runtime.nq_sell_candidate, message, start_up, runtime.is_backtest)
                # send_telegram_alert_to_all(message)
                # runtime.nq_sell_candidate.alert_sent = True
                # insert_trade(nq_sell_candidate)

                # conn = sqlite3.connect(DB_FILE)
                # cursor = conn.cursor()

                # cursor.execute("SELECT COUNT(*) FROM trades")
                # print("Total trades:", cursor.fetchone())

                # conn.close()
    if (runtime.nq_buy_candidate.fvg_confirmed and runtime.nq_buy_candidate.final_ob_confirmed) and not runtime.nq_buy_candidate.alert_sent:
        send = False
        if (runtime.nq_market_context.day_type == "reversal" or runtime.nq_market_context.day_type is None) and (runtime.nq_market_context.bias == "bullish" or runtime.nq_market_context.bias == "neutral"):
            send = True
        # if nq_market_context.atr_usage > 0.8:
        #     send = True
        send = check_for_reversal_setup_confirmation(runtime.current_window, runtime.smt_context, runtime.nq_weekly_state, runtime.nq_market_context, runtime.nq_london_market_context, runtime.nq_ny_market_context, runtime.nq_seven_hour_builder.candles, runtime.liquidity_nq, runtime.nq_buy_candidate, last_closed_nq, current_30m_start, summary_bullish_smt, summary_bearish_smt, es_context, runtime.es_buy_candidate, runtime.nq_auction_engine)
        print("send from check nq buy candidate: ", send)
        # check for alert at 9:30
        if send:
            result = is_blocked_time(current_30m_start)
            if result:
                print("is blocked time (current_30m_start): ", current_30m_start)
                send = False
                print("send from blocked time: ", send)
            
            # current_last_closed_dt = to_ny_datetime(last_closed_nq.timestamp)
            # confirmation_dt = to_ny_datetime(nq_buy_candidate.confirmation_time)
            # if confirmation_dt < current_last_closed_dt:
            #     print("current time is ahead of confirmation time, not sending alert")
            #     send = False
            # send = True
            print("send == ", send, "trade confirmation time: ", runtime.nq_buy_candidate.confirmation_time, "last_closed_candle: ", last_closed_nq.timestamp)
            # counter trend check later. candidate move might be finished. below condition disallows reversal
            # if runtime.nq_sell_candidate.alert_sent or runtime.es_sell_candidate.alert_sent:
            #     send = False
        if send:
            print("Market Context: ", runtime.nq_market_context.values())
            # send alert for NQ buy candidate
            message = build_trade_alert(candle_repo = candle_repo, contract_id = runtime.nq_contract, candidate = runtime.nq_buy_candidate, liquidity_map = runtime.liquidity_nq, daily_atr = runtime.nq_daily_atr, current_time = current_30m_start)
            if message:
                execute_trade_and_log(runtime.nq_buy_candidate, message, start_up, runtime.is_backtest)
                # send_telegram_alert_to_all(message)
                # runtime.nq_buy_candidate.alert_sent = True
                # insert_trade(nq_buy_candidate)
    
    if (runtime.es_sell_candidate.fvg_confirmed and runtime.es_sell_candidate.final_ob_confirmed) and not runtime.es_sell_candidate.alert_sent:
        # filters
        # session time
        # earlier 7h bias, sweep of Asia session high or low
        # rejection of IB at asia session sweep
        # atr for move
        send = False                    
        send = check_for_reversal_setup_confirmation(runtime.current_window, runtime.smt_context, runtime.es_weekly_state, runtime.es_market_context, runtime.es_london_market_context, runtime.es_ny_market_context, runtime.es_seven_hour_builder.candles, runtime.liquidity_es, runtime.es_sell_candidate, last_closed_es, current_30m_start, summary_bullish_smt, summary_bearish_smt, nq_context, runtime.nq_sell_candidate, runtime.es_auction_engine)
        print("send 1: ", send)
        # if (es_market_context.day_type == "reversal" or es_market_context.day_type is None) and nq_market_context.bias == "bearish":
        #     send = True
        #     print("es sell: step 2")
        # else:
        #     print("es sell: step 3")
        # if es_market_context.atr_usage > 0.8:
        #     send = True
        #     print("es sell: step 4")
        # elif es_current_session_high > es_current_session_low:
        #     # allow continuation shorts
        #     send = True
        #     print("es sell: step 5")
        # elif es_current_session_high < es_current_session_low:
        #     #  dont allow shorts. atr incomplete, allow longs
        #     print("es sell: step 6")
        #     send = False
        # check for alert at 9:30
        # if send is true, check other conditions
        if send:
            result = is_blocked_time(current_30m_start)
            if result:
                print("is blocked time (current_30m_start): ", current_30m_start)
                send = False
                print("send from blocked time: ", send)
            
            # check last_closed_timestamp with confirmation_time
            current_last_closed_dt = to_ny_datetime(last_closed_es.timestamp)
            confirmation_dt = to_ny_datetime(runtime.es_sell_candidate.confirmation_time)
            if confirmation_dt < current_last_closed_dt:
                print("current time is ahead of confirmation time, not sending alert")
                send = False
            # send = True
            print("ES send == ", send, "trade confirmation time: ", runtime.es_sell_candidate.confirmation_time, "last_closed_candle: ", last_closed_es.timestamp)
            # counter trend check later. candidate move might be finished. below condition disallows reversal
            #  if runtime.nq_buy_candidate.alert_sent or runtime.es_buy_candidate.alert_sent:
            #     send = False
        print("send 2: ", send)
        if send:
            print("ES Market Context: ", runtime.es_market_context.values())
            # send alert for ES sell candidate
            message = build_trade_alert(candle_repo = candle_repo, contract_id = runtime.es_contract, candidate = runtime.es_sell_candidate, liquidity_map = runtime.liquidity_es, daily_atr = runtime.es_daily_atr, current_time = current_30m_start)
            if message:
                execute_trade_and_log(runtime.es_sell_candidate, message, start_up, runtime.is_backtest)
                # send_telegram_alert_to_all(message)
                # runtime.es_sell_candidate.alert_sent = True
                # insert_trade(es_sell_candidate)
    
    if (runtime.es_buy_candidate.fvg_confirmed and runtime.es_buy_candidate.final_ob_confirmed) and not runtime.es_buy_candidate.alert_sent:
        send = False
        if (runtime.es_market_context.day_type == "reversal" or runtime.es_market_context.day_type is None) and (runtime.es_market_context.bias == "bullish" or runtime.es_market_context.bias == "neutral"):
            send = True
        # if es_market_context.atr_usage > 0.8:
        #     send = True
        send = check_for_reversal_setup_confirmation(runtime.current_window, runtime.smt_context, runtime.es_weekly_state, runtime.es_market_context, runtime.es_london_market_context, runtime.es_ny_market_context, runtime.es_seven_hour_builder.candles, runtime.liquidity_es, runtime.es_buy_candidate, last_closed_es, current_30m_start, summary_bullish_smt, summary_bearish_smt, nq_context, runtime.nq_buy_candidate, runtime.es_auction_engine)
        print("send 3: ", send)
        # check for alert at 9:30
        if send:
            result = is_blocked_time(current_30m_start)
            if result:
                print("is blocked time (current_30m_start): ", current_30m_start)
                send = False
                print("send from blocked time: ", send)
            
            # current_last_closed_dt = to_ny_datetime(last_closed_es["timestamp"])
            # confirmation_dt = to_ny_datetime(runtime.es_buy_candidate.confirmation_time)
            # if confirmation_dt < current_last_closed_dt:
            #     print("current time is ahead of confirmation time, not sending alert")
            #     send = False
            # send = True
            print("send == ", send, "trade confirmation time: ", runtime.es_buy_candidate.confirmation_time, "last_closed_candle: ", last_closed_es.timestamp)
            # counter trend check later. candidate move might be finished. below condition disallows reversal
            # if runtime.es_sell_candidate.alert_sent or runtime.nq_sell_candidate.alert_sent:
            #     send = False
                
        print("send 4: ", send)
        if send:
            print("ES Market Context: ", runtime.es_market_context.values())
            # send alert for ES buy candidate
            message = build_trade_alert(candle_repo = candle_repo, contract_id = runtime.es_contract, candidate = runtime.es_buy_candidate, liquidity_map = runtime.liquidity_es, daily_atr = runtime.es_daily_atr, current_time = current_30m_start)
            if message:
                execute_trade_and_log(runtime.es_buy_candidate, message, start_up, runtime.is_backtest)
                # send_telegram_alert_to_all(message)
                # runtime.es_buy_candidate.alert_sent = True
                # insert_trade(es_buy_candidate)

    
    # current_ts = last_closed_nq.timestamp

    # nq_3m_partial = [
    # c for c in nq_3m
    # if c["timestamp"] <= current_ts
    # ]

    # fvg = detect_3m_fvg(
    # nq_3m_partial,
    # ob
    # )

    # if not fvg:
    #     continue

    # print("3M FVG FOUND:", fvg)

    # # alert
    # print("🚨 ALERT 🚨")
    # print("Entry:", fvg["entry"])
    # print("Stop:", ob["protected_high"])
    # print("Target:", fvg["entry"] - 2 * (ob["protected_high"] - fvg["entry"]))

    # partial_market_data = {
    #     "NQ": {
    #         "30m": nq["30m"],
    #         "1h": nq["1h"],
    #         "3m": nq_3m[:i],
    #         "protected_high": None,
    #         "protected_low": None
    #     },
    #     "ES": {
    #         "30m": es["30m"],
    #         "1h": es["1h"],
    #         "3m": es_3m[:i],
    #         "protected_high": None,
    #         "protected_low": None
    #     },
    #     "daily": nq["30m"],
    #     "current_price": nq_3m[i]["close"]
    # }
    
    # result = evaluate_7h_setup(
    #     market_data=partial_market_data,
    #     seven_hour_open_ts=seven_open,
    #     wick_window_minutes=60
    # )

    # if result["stage"] != "NONE":
    #     print(
    #         current_ts,
    #         result["stage"],
    #         result.get("smt")
    #     )
    # ================================================================
    # updates that need to be done after processing last closed candle
    # ================================================================
    if dt.hour == 16 and dt.minute == 30:
        print("...")
        # capture current day liquidity in prev_liquidity
        # runtime.prev_liquidity_nq = runtime.liquidity_nq
        # runtime.prev_liquidity_es = runtime.liquidity_es
