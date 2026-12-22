from framework.models.auction.models.auction_progress import AuctionDirection
from framework.models.compression import detect_compression
from framework.models.displacement import is_displacement_candle
from framework.models.filters.auction_filter import allowed_auction_direction, check_auction_exhaustion, get_auction_progress_details, get_st_auction_progress_details, get_auction_direction
from framework.models.final_context import determine_ping_direction
from framework.models.ib_alignment import analyze_cross_asset_alignment
from helpers.enums import WeeklyBiasEnums, MarketPhaseEnums
from helpers.ib_helpers import check_ib_rejection
from helpers.sessions import in_session
from helpers.time_windows import get_active_window
from logs.log_candidates import log_alerted_candidate, log_reversal_candidate
from engine.helpers.start_of_day import get_start_of_trading_day
from helpers.additional_windows import SPECIFIC_WINDOWS

from datetime import datetime, time
from zoneinfo import ZoneInfo

# decision flow: context layer, direction layer and validation layer
def should_take_trade(context, setup):
    
    # context
    if context.chop:
        return False
    if context.atr_usage > 0.9:
        if setup.direction == context.direction:
            return False # block continuation
    
    # base setup
    if not (setup.sweep and setup.ob):
        return False
    # Filters
    score = 0
    if setup.smt:
        score += 2
    if setup.key_level:
        score += 2
    if setup.displacement:
        score += 3
    if score < 4:
        return False
    return True


# context to track the formation of low or high of the day on 1h timeframe, sweep of previous day high/low 
# and formation of 1h cisd will be a strong indication of reversal setup. 
# we can also use fvg formation as an additional layer of confirmation or disqualification depending on the context.
def track_asia_context(
    candles_1h,
    pdh,
    pdl,
    weekly_high,
    weekly_low,
    tz_str="America/New_York"):

    tz = ZoneInfo(tz_str)

    context = {
        "swept_pdh": False,
        "swept_pdl": False,

        "cisd": None,  # "bullish" or "bearish"
        "cisd_candle": None,

        "fvg": None,  # {"type": "bullish"/"bearish", "low": x, "high": y}

        "asia_high": None,
        "asia_low": None,

        "hod_candidate": None,
        "lod_candidate": None,

        "weekly_high_taken": False,
        "weekly_low_taken": False
    }

    prev_candle = None
    prev_prev_candle = None

    for i, c in enumerate(candles_1h):

        high = c.high
        low = c.low
        close = c.close
        open_ = c.open

        # -------------------------
        # Track Asia High/Low
        # -------------------------
        if context["asia_high"] is None or high > context["asia_high"]:
            context["asia_high"] = high

        if context["asia_low"] is None or low < context["asia_low"]:
            context["asia_low"] = low

        # -------------------------
        # Sweep PDH / PDL
        # -------------------------
        if high > pdh:
            context["swept_pdh"] = True

        if low < pdl:
            context["swept_pdl"] = True

        # -------------------------
        # Weekly High / Low Sweep
        # -------------------------
        if high > weekly_high:
            context["weekly_high_taken"] = True

        if low < weekly_low:
            context["weekly_low_taken"] = True

        # -------------------------
        # Detect CISD (simple version)
        # -------------------------
        if prev_candle:

            # Bullish CISD
            if (
                context["swept_pdl"]
                and close > prev_candle.high
            ):
                context["cisd"] = "bullish"
                context["cisd_candle"] = c

            # Bearish CISD
            if (
                context["swept_pdh"]
                and close < prev_candle.low
            ):
                context["cisd"] = "bearish"
                context["cisd_candle"] = c

        # -------------------------
        # Detect FVG (3-candle model)
        # -------------------------
        if prev_prev_candle and prev_candle:

            # Bullish FVG
            if prev_prev_candle.high < c.low:
                context["fvg"] = {
                    "type": "bullish",
                    "low": prev_prev_candle.high,
                    "high": c.low,
                    "created_at": c.timestamp
                }

            # Bearish FVG
            if prev_prev_candle.low > c.high:
                context["fvg"] = {
                    "type": "bearish",
                    "low": c.high,
                    "high": prev_prev_candle.low,
                    "created_at": c.timestamp
                }

        prev_prev_candle = prev_candle
        prev_candle = c

    # -------------------------
    # Identify HOD / LOD candidates
    # -------------------------
    if context["cisd"] == "bearish" and context["swept_pdh"]:
        context["hod_candidate"] = context["asia_high"]

    if context["cisd"] == "bullish" and context["swept_pdl"]:
        context["lod_candidate"] = context["asia_low"]

    return context



def context_for_london(market_context):
    # check price delivery in asia and early london
    # check session direction and atr usage
    # atr_usage > 1, no smt confirmation needed
    # atr_usage < 0.9, require smt confirmation
    # when asia delivers, we need ib rejectin at 1am for reversal
    # get bias on 1hr, sweep of previous day and formation of 1h cisd
    require_smt_confirmation = False
    if market_context.atr_usage < 0.9:
        require_smt_confirmation = True

    return {
        "is_asia_choppy": False,  # update with actual logic
        "session_direction": market_context.session_direction,  # update with actual logic
        "require_smt_confirmation": require_smt_confirmation,  # update with actual logic
    }

def check_for_reversal_setup_confirmation(current_window, smt_context, weekly_context, market_context, london_context, newyork_context, seven_hour_builder_candles, liquidity_levels, candidate, last_closed_candle, current_30m_start, bullish_smt_summary, bearish_smt_summary, co_asset, co_asset_candidate, auction_engine):
    # get session time
    # bias from previous 7hr candle (ex: bearish)
    # price is below (bearish) previous 7hr candle and (or) rejecting previous 7hr ib
    # price should be below or rejecting current 7hr ib
    # if price is above current 7hr ib and rejecting previous 7hr ib = Manipulation of current 7hr
    # high = last_closed_candle["high"]
    # low = last_closed_candle["low"]
    # get seven hour candles
    seven_hour_candle_6pm = seven_hour_builder_candles["6PM"].values()
    seven_hour_candle_1am = seven_hour_builder_candles["1AM"].values()
    seven_hour_candle_8am = seven_hour_builder_candles["8AM"].values()
    
    window_name = get_active_window(current_30m_start)
    close = last_closed_candle.close
    high = last_closed_candle.high
    low = last_closed_candle.low
    

    # direction of trade
    look_for_shorts = False
    look_for_longs = False
    if candidate.side == "buy_side":
        look_for_shorts = True
    elif candidate.side == "sell_side":
        look_for_longs = True
    auction_allowed_direction = allowed_auction_direction(auction_engine.status)

    def determine_daily_bias():
        bias = "neutral"
        return bias

    # daily bias
    daily_bias = determine_daily_bias()
    structure_bias = "bullish" if look_for_longs else "bearish"
    htf_weekly_bias = weekly_context["bias"] if weekly_context["bias"] is not None else WeeklyBiasEnums.NEUTRAL
    weekly_bias = weekly_context["bias"]

    is_bullish_continuation = weekly_bias in (
        WeeklyBiasEnums.BULLISH,
        WeeklyBiasEnums.NEUTRAL_BEARISH,
    )

    is_bearish_continuation = weekly_bias in (
        WeeklyBiasEnums.BEARISH,
        WeeklyBiasEnums.NEUTRAL_BULLISH,
    )
    is_bullish_auction_in_progress, is_bearish_auction_in_progress = None, None
    is_st_bullish_auction_in_progress, is_st_bearish_auction_in_progress = None, None


    # expansion type function
    def categorize_expansion():
        # types: expansion, flush, rocket

        # is_strong_compression
        # strong displacement
        # smt
        # external liquidity untapped
        # prime time = liquidity injection + volatility expansion
        # atr availability


        expansion_type = "expansion"

        return expansion_type
    # displacement and atr check function
    # TODO: integrated 3m FVG detected in 30m OB candle,
    # we are currently looking at OB size only
    def displacement_atr_filter():
        allow_shorts = True
        allow_longs = True
        filters_passed = False
        if (market_context.overnight_expansion or market_context.exhaustion):
            if market_context.session_direction == "bearish":
                print("overnight bearish expansion or exhausion. not allowing shorts")
                allow_shorts = False
            elif market_context.session_direction == "bullish":
                print("overnight bullish expansion or exhausion. not allowing longs")
                allow_longs = False        
            else:
                print("step 4")
        
        print("inside last: ", candidate.instrument, candidate.sweep_and_ob_ce_confirmed)
        print("structure break: ", candidate.ob_data["structure_break"] if candidate.ob_data is not None else None, "strong_body_displacement: ", candidate.ob_data["strong_body_displacement"] if candidate.ob_data is not None else None)
        print("ob body range: ", candidate.ob_data["ob_body_range"] if candidate.ob_data is not None else None)
        if candidate.sweep_and_ob_ce_confirmed:
            print("sweep_and_ob_ce_confirmed")
            filters_passed = True
            print("aksnkdna 2")
        elif candidate.sweep_and_ob_confirmed:
            print("sweep_and_ob_confirmed")
            if candidate.ob_data is not None:
                # if candidate.ob_data["structure_break"] and candidate.ob_data["ob_body_range"] > 0.5:
                if candidate.ob_data["ob_body_range"] > 0.5:
                    filters_passed = True
                    print("lklkl 2")
            else:
                filters_passed = True
                print("lklkl 22")
        elif candidate.ob_data is not None:
            if candidate.ob_data["structure_break"] and candidate.ob_data["ob_body_range"] > 0.5:
                filters_passed = True
                print("aksnkdnaasdadasdas 2")
            elif candidate.ob_data["strong_body_displacement"]:
                filters_passed = True
                print("strong body displacement, allowing reversal")
            else:
                print("no strong body displacement, not allowing reversal")
        if look_for_longs and not allow_longs:
            print("market exhauted, not allowing longs")
            filters_passed = False
        if look_for_shorts and not allow_shorts:
            print("market exhauted, not allowing shorts")
            filters_passed = False
        
        return filters_passed
    
    def rejection_filter():
        filters_passed = False
        return (candidate.sweep_and_ob_confirmed 
            or candidate.sweep_and_ob_ce_confirmed
            or candidate.is_level_rejection 
            or candidate.fvg_confirmed
        )
    
    def new_displacement_filter():
        return candidate.fvg_confirmed
    
    def new_rejection_filter():
        filters_passed = False
        print("inside new rejection filter: ", candidate.instrument, " | sweep_and_ob_ce_confirmed: ", candidate.sweep_and_ob_ce_confirmed)
        print("structure break: ", candidate.ob_data["structure_break"] if candidate.ob_data is not None else None, "strong_body_displacement: ", candidate.ob_data["strong_body_displacement"] if candidate.ob_data is not None else None)
        print("ob body range: ", candidate.ob_data["ob_body_range"] if candidate.ob_data is not None else None)
        
        if candidate.sweep_and_ob_ce_confirmed:
            print("sweep_and_ob_ce_confirmed")
            filters_passed = True
            print("new_rejection_filter: sweep_and_ob_ce_confirmed")
        elif candidate.sweep_and_ob_confirmed:
            print("sweep_and_ob_confirmed")
            if candidate.ob_data is not None:
                # if candidate.ob_data["structure_break"] and candidate.ob_data["ob_body_range"] > 0.5:
                if candidate.ob_data["ob_body_range"] > 0.5:
                    filters_passed = True
                    print("new_rejection_filter: ob_body_range > 0.5 and sweep_and_ob_confirmed")
            else:
                filters_passed = True
                print("new_rejection_filter: sweep_and_ob_confirmed")
        elif candidate.ob_data is not None:
            if candidate.ob_data["structure_break"] and candidate.ob_data["ob_body_range"] > 0.5:
                filters_passed = True
                print("new_rejection_filter: structure break and ob_body_range > 0.5")
            elif candidate.ob_data["strong_body_displacement"]:
                filters_passed = True
                print("new_rejection_filter: strong body displacement, allowing reversal")
            else:
                print("new_rejection_filter: no strong body displacement, not allowing reversal")
        
        return filters_passed
        

    # strong ob body check important in decompression, value flip, migration continuation structures.
    def displacement_filter():
        filters_passed = False
        
        print("inside displacement filter: ", candidate.instrument, " | sweep_and_ob_ce_confirmed: ", candidate.sweep_and_ob_ce_confirmed)
        
        print("structure break: ", candidate.ob_data["structure_break"] if candidate.ob_data is not None else None, "strong_body_displacement: ", candidate.ob_data["strong_body_displacement"] if candidate.ob_data is not None else None)
        print("ob body range: ", candidate.ob_data["ob_body_range"] if candidate.ob_data is not None else None)
        if candidate.fvg_confirmed:
            filters_passed = True
            print("displacement from 3m fvg")
        elif candidate.sweep_and_ob_ce_confirmed:
            print("sweep_and_ob_ce_confirmed")
            filters_passed = True
            print("displacement_filter: sweep_and_ob_ce_confirmed")
        elif candidate.sweep_and_ob_confirmed:
            print("sweep_and_ob_confirmed")
            if candidate.ob_data is not None:
                # if candidate.ob_data["structure_break"] and candidate.ob_data["ob_body_range"] > 0.5:
                if candidate.ob_data["ob_body_range"] > 0.5:
                    filters_passed = True
                    print("displacement_filter: ob_body_range > 0.5 and sweep_and_ob_confirmed")
            else:
                filters_passed = True
                print("displacement_filter: sweep_and_ob_confirmed")
        elif candidate.ob_data is not None:
            if candidate.ob_data["structure_break"] and candidate.ob_data["ob_body_range"] > 0.5:
                filters_passed = True
                print("displacement_filter: structure break and ob_body_range > 0.5")
            elif candidate.ob_data["strong_body_displacement"]:
                filters_passed = True
                print("displacement_filter: strong body displacement, allowing reversal")
            else:
                print("displacement_filter: no strong body displacement, not allowing reversal")
        
        return filters_passed

    def direction_atr_exhaustion():
        is_bearish_atr_exhausted = False
        is_bullish_atr_exhausted = False
        if (market_context.overnight_expansion or market_context.exhaustion or co_asset["market_context"].overnight_expansion or co_asset["market_context"].exhaustion ):
            if market_context.session_direction == "bearish":
                is_bearish_atr_exhausted = True
            elif market_context.session_direction == "bullish":
                is_bullish_atr_exhausted = True
        return is_bullish_atr_exhausted, is_bearish_atr_exhausted
    
    def check_retracement_exhaustion(asset_market_context, asset_weekly_context):
        # print("weekly_context: ", asset_weekly_context)
        asset_weekly_bias = asset_weekly_context["bias"]
        # print("asset_weekly_bias: ", asset_weekly_bias)
        session_start = get_start_of_trading_day(last_closed_candle.timestamp)
        # print("session_start: ", session_start)

        def get_pre_session_cisd(active_cisds, session_start):
            eligible_cisds = [
                cisd for cisd in active_cisds
                if cisd["timestamp"] < session_start
            ]

            if not eligible_cisds:
                return None

            return max(
                eligible_cisds,
                key=lambda cisd: cisd["timestamp"]
            )
        
        
        print("asset_weekly_bias: ", asset_weekly_bias)
        asset_in_bullish_continuation = asset_weekly_bias in (
            WeeklyBiasEnums.BULLISH,
            WeeklyBiasEnums.NEUTRAL_BEARISH,
        )
    
        asset_in_bearish_continuation = asset_weekly_bias in (
            WeeklyBiasEnums.BEARISH,
            WeeklyBiasEnums.NEUTRAL_BULLISH,
        )
        print("asset_in_bearish_continuation: ", asset_in_bearish_continuation)
        print("asset_in_bullish_continuation: ", asset_in_bullish_continuation)
        print("market_direction: ", asset_market_context.session_direction)
        if (
            asset_in_bullish_continuation
            and asset_market_context.session_direction == "bearish"
        ):
            session_high = asset_market_context.session_high
            session_low = asset_market_context.session_low
            pre_session_cisd = get_pre_session_cisd(asset_weekly_context["active_bullish_cisds"], session_start)
            if pre_session_cisd is None:
                return False
            cisd_level = pre_session_cisd["target_level"]
            print("new_cisd_level:", cisd_level)
            print("active_bullish_cisds: ", asset_weekly_context["active_bullish_cisds"])

            retracement_range = session_high - cisd_level
            distance_travelled = session_high - session_low

        elif (
            asset_in_bearish_continuation
            and asset_market_context.session_direction == "bullish"
        ):
            session_high = asset_market_context.session_high
            session_low = asset_market_context.session_low
            if asset_weekly_context["new_bearish_cisd"] is None:
                return False
            cisd_level = asset_weekly_context["new_bearish_cisd"]["target_level"]

            print("new_bearish_cisd_level:", cisd_level)
            print("active_bearish_cisds: ", asset_weekly_context["active_bearish_cisds"])

            retracement_range = cisd_level - session_low
            distance_travelled = session_high - session_low

        else:
            return False

        if retracement_range <= 0:
            return False

        return distance_travelled / retracement_range > 0.95
    
    def atr_filter_v2():
        allow_shorts = True
        allow_longs = True
        filters_passed = False
        print("is_st_bullish_auction_in_progress: ", is_st_bullish_auction_in_progress)
        print("is_st_bearish_auction_in_progress: ", is_st_bearish_auction_in_progress)
        print("is_bullish_auction_in_progress: ", is_bullish_auction_in_progress)
        print("is_bearish_auction_in_progress: ", is_bearish_auction_in_progress)
        print("overnight_expansion: ", market_context.overnight_expansion)
        print("exhaustion: ", market_context.exhaustion)
        print("direction: ", market_context.session_direction)
        print("atr_usage: ", market_context.atr_usage)
        # 1. Check existing ATR exhaustion first.
        is_atr_exhausted = (
            market_context.overnight_expansion
            or market_context.exhaustion
            or co_asset["market_context"].overnight_expansion
            or co_asset["market_context"].exhaustion
        )
        # 2. Only check retracement exhaustion when ATR is not exhausted.
        is_retracement_exhausted = False
        print("atr filter function")
        print("is_atr_exhasuted: ", is_atr_exhausted)
        if not is_atr_exhausted:
            asset_re = check_retracement_exhaustion(market_context, weekly_context)
            co_asset_re = check_retracement_exhaustion(co_asset["market_context"], co_asset["weekly_context"])
            print("asset_re: ", asset_re)
            print("co_asset_re: ", co_asset_re)
            is_retracement_exhausted = (
                asset_re or co_asset_re
            )
            
        print("is_retracement_exhausted: ", is_retracement_exhausted)

        is_auction_complete = False
        print("auction 7h status: ", auction_engine.status.h7_status)
        print("auction 4h status: ", auction_engine.status.h4_status)
        print("co asset 7h state: ", co_asset["auction_engine"].status.h7_status)
        print("co asset 4h state: ", co_asset["auction_engine"].status.h4_status)
        print("session direction:", market_context.session_direction)
        is_auction_complete, most_recent_auction_complete_direction = check_auction_exhaustion(
            auction_engine, 
            market_context.session_direction,
            candidate.side,
            co_asset["auction_engine"], 
            co_asset["market_context"].session_direction,
            co_asset_candidate.side,
        )
        print("is_auction_complete: ", is_auction_complete)
        print("most_recent_complete_direction: ", most_recent_auction_complete_direction)
        # get auction details when not at htf
        # Existing direction-filter behavior.
        if is_atr_exhausted or is_retracement_exhausted or is_auction_complete:
            if is_atr_exhausted or is_retracement_exhausted:
                print("101")
                print("101 is_bullish_auction_in_progress or is_st_bullish_auction_in_progress: ", is_bullish_auction_in_progress, is_st_bullish_auction_in_progress)
                print("101 is_bearish_auction_in_progress or is_st_bearish_auction_in_progress: ", is_bearish_auction_in_progress, is_st_bearish_auction_in_progress)
                if market_context.session_direction == "bearish":
                    allow_shorts = False
                    print("102")
                elif market_context.session_direction == "bullish":
                    allow_longs = False
                    print("103")
            if is_auction_complete:
                if most_recent_auction_complete_direction == AuctionDirection.BULLISH:
                    allow_longs = False
                elif most_recent_auction_complete_direction == AuctionDirection.BEARISH:
                    allow_shorts = False
        else:
            if market_context.session_direction == "bearish":
                allow_longs = False
                print("104")
            elif market_context.session_direction == "bullish":
                allow_shorts = False
                print("106")
            # override market direction logic with auction direction
            if is_bullish_auction_in_progress or is_st_bullish_auction_in_progress:
                allow_shorts = False
                print("x104")
            if is_bearish_auction_in_progress or is_st_bearish_auction_in_progress:
                print("x_is_bearish_auction_in_progress: ", is_bearish_auction_in_progress)
                print("x_is_st_bearish_auction_in_progress: ", is_st_bearish_auction_in_progress)
                allow_longs = False
                print("x106")
            

        if look_for_longs and allow_longs:
            filters_passed = True
            print("107")
        if look_for_shorts and allow_shorts:
            filters_passed = True
            print("108") 

        return filters_passed, is_retracement_exhausted, is_atr_exhausted, is_auction_complete
    
    def atr_filter():
        allow_shorts = True
        allow_longs = True
        filters_passed = False
    
        print("overnight_expansion: ", market_context.overnight_expansion)
        print("exhaustion: ", market_context.exhaustion)
        print("direction: ", market_context.session_direction)
        print("atr_usage: ", market_context.atr_usage)
        # 1. Check existing ATR exhaustion first.
        is_atr_exhausted = (
            market_context.overnight_expansion
            or market_context.exhaustion
            or co_asset["market_context"].overnight_expansion
            or co_asset["market_context"].exhaustion
        )
        # 2. find retracement exhaustion
        is_retracement_exhausted = False
        asset_re = check_retracement_exhaustion(market_context, weekly_context)
        co_asset_re = check_retracement_exhaustion(co_asset["market_context"], co_asset["weekly_context"])
        print("asset_re: ", asset_re)
        print("co_asset_re: ", co_asset_re)
        is_retracement_exhausted = (
            asset_re or co_asset_re
        )
            
        print("is_retracement_exhausted: ", is_retracement_exhausted)
        # 3. check auction status
        is_auction_complete = False
        print("session direction:", market_context.session_direction)
        is_auction_complete, most_recent_auction_complete_direction, next_anticipated_auction_direction = check_auction_exhaustion(
            auction_engine, 
            market_context.session_direction,
            candidate.side,
            co_asset["auction_engine"], 
            co_asset["market_context"].session_direction,
            co_asset_candidate.side,
        )
        print("is_auction_complete: ", is_auction_complete)
        print("most_recent_complete_direction: ", most_recent_auction_complete_direction)
        # get auction details when not at htf
        # Existing direction-filter behavior.
        if is_atr_exhausted:
        
            if market_context.session_direction == "bearish":
                allow_shorts = False
                print("102")
            elif market_context.session_direction == "bullish":
                allow_longs = False
                print("103")
            
        else:
            if market_context.session_direction == "bearish":
                allow_longs = False
                print("104")
            elif market_context.session_direction == "bullish":
                allow_shorts = False
                print("106")

        if look_for_longs and allow_longs:
            filters_passed = True
            print("107")
        if look_for_shorts and allow_shorts:
            filters_passed = True
            print("108") 

        return filters_passed, is_retracement_exhausted, is_atr_exhausted, is_auction_complete, most_recent_auction_complete_direction, next_anticipated_auction_direction


    def atr_filter_old():
        allow_shorts = True
        allow_longs = True
        filters_passed = False

        print("overnight_expansion: ", market_context.overnight_expansion)
        print("exhaustion: ", market_context.exhaustion)
        print("direction: ", market_context.session_direction)
        print("atr_usage: ", market_context.atr_usage)
        
        if (market_context.overnight_expansion 
            or market_context.exhaustion 
            or co_asset["market_context"].overnight_expansion 
            or co_asset["market_context"].exhaustion
        ):
            if market_context.session_direction == "bearish":
                print("overnight bearish expansion or exhaustion → not allowing shorts")
                allow_shorts = False

            elif market_context.session_direction == "bullish":
                print("overnight bullish expansion or exhaustion → not allowing longs")
                allow_longs = False
        else:
            print("there is no overning expansion or exhaustion, not filtering based on that")
            if market_context.session_direction == "bearish":
                print("bearish direction → disabling longs")
                allow_longs = False

            elif market_context.session_direction == "bullish":
                print("bullish direction → disabling shorts")
                allow_shorts = False
        
        # # check auction status
        # auction_allowed_direction = allowed_auction_direction(auction_engine.status)
        # print("auction_allowed_direction: ", auction_allowed_direction)
        # # give preference to auction_direction
        # if auction_allowed_direction == AuctionDirection.BULLISH:
        #     allow_longs = True
        #     allow_shorts = False
        # elif auction_allowed_direction == AuctionDirection.BEARISH:
        #     allow_longs = False
        #     allow_shorts = True
        # print("allow longs after auction filter: ", allow_longs)
        # print("allow shorts after auction filter: ", allow_shorts)
        # when auction direction is neutral, ATR will be considered
        if look_for_longs and allow_longs:
            filters_passed = True
        if look_for_shorts and allow_shorts:
            filters_passed = True
        
        return filters_passed
    
    def co_asset_atr_exhaustion():
        
        co_asset_upside_exhausted = False
        co_asset_down_exhausted = False

        if (co_asset["market_context"].overnight_expansion or co_asset["market_context"].exhaustion):
            if co_asset["market_context"].session_direction == "bearish":
                print("overnight bearish expansion or exhausion. not allowing shorts")
                co_asset_down_exhausted = True
            elif co_asset["market_context"].session_direction == "bullish":
                print("overnight bullish expansion or exhausion. not allowing longs")
                co_asset_upside_exhausted = True        
        else:
            print("there is no overning expansion or exhaustion, not filtering based on that")
        
        return co_asset_upside_exhausted, co_asset_down_exhausted
    
    def smt_check():
        is_smt = False
        print("smt summary: ", bullish_smt_summary, bearish_smt_summary)
        if look_for_shorts:
            if (
                bearish_smt_summary["bearish_smt_1h_liquidity"] is not None 
                or bearish_smt_summary["bearish_smt_1h"] is not None 
                or bearish_smt_summary["bearish_smt_key_level"] is not None 
                or bearish_smt_summary["bearish_smt_30m_swing"] is not None
                or bearish_smt_summary["bearish_smt_7h_liquidity"] is not None
                or bearish_smt_summary["bearish_smt_4h_liquidity"] is not None
            ):
                is_smt = True
        elif look_for_longs:
            if (
                bullish_smt_summary["bullish_smt_1h_liquidity"] is not None 
                or bullish_smt_summary["bullish_smt_1h"] is not None 
                or bullish_smt_summary["bullish_smt_key_level"] is not None 
                or bullish_smt_summary["bullish_smt_30m_swing"] is not None
                or bullish_smt_summary["bullish_smt_7h_liquidity"] is not None
                or bullish_smt_summary["bullish_smt_4h_liquidity"] is not None
            ):
                is_smt = True
        return is_smt
    
    def smt_check_v2():

        is_smt = False
        print("candidate ts:", candidate.sweep_timestamp)
        print("co_asset_candidate:", co_asset_candidate.sweep_timestamp)
        candidate_sweep_timestamp = (
            candidate.sweep_timestamp
            if candidate.sweep_timestamp is not None
            else co_asset_candidate.sweep_timestamp
        )
        candidate_confirmation_timestamp = (
            candidate.confirmation_time
            if candidate.confirmation_time is not None
            else co_asset_candidate.confirmation_time
        )

        # for smt in smt_context["short_term_bullish"]:
        #     if "sweep_timestamp" not in smt:
        #         print("=== SMT OBJECT MISSING sweep_timestamp ===")
        #         print("SMT type:", type(smt))
        #         print("SMT object:", smt)
        #         print("SMT keys:", smt.keys() if isinstance(smt, dict) else "not a dict")
        #         print("==========================================")
        # for smt in smt_context["short_term_bearish"]:
        #     if "sweep_timestamp" not in smt:
        #         print("=== SMT OBJECT MISSING sweep_timestamp ===")
        #         print("SMT type:", type(smt))
        #         print("SMT object:", smt)
        #         print("SMT keys:", smt.keys() if isinstance(smt, dict) else "not a dict")
        #         print("==========================================")

        if look_for_shorts:

            if candidate_sweep_timestamp is not None:
                short_term_smt = any(
                    smt["sweep_timestamp"] >= candidate_sweep_timestamp
                    and smt["sweep_timestamp"] <= candidate_confirmation_timestamp
                    for smt in smt_context["short_term_bearish"]
                )
            else:
                short_term_smt = False
            htf_smt = any([
                smt_context["1h_htf_bearish"],
                smt_context["4h_htf_bearish"],
                smt_context["7h_htf_bearish"],
                smt_context["4h_previous_bearish"],
                smt_context["7h_previous_bearish"],
                smt_context["daily_previous_bearish"],
                smt_context["4h_current_bearish"],
                smt_context["7h_current_bearish"],
                smt_context["daily_current_bearish"],
            ])

            is_smt = short_term_smt and htf_smt

        elif look_for_longs:

            # for smt in smt_context["short_term_bullish"]:
            #     print(
            #         "SMT:",
            #         smt.get("source"),
            #         smt.get("level"),
            #         smt.get("sweeper"),
            #         "sweep_timestamp:",
            #         smt.get("sweep_timestamp"),
            #     )

            # print("=============================")
            if candidate_sweep_timestamp is not None:
                short_term_smt = any(
                    smt["sweep_timestamp"] >= candidate_sweep_timestamp
                    and smt["sweep_timestamp"] <= candidate_confirmation_timestamp
                    for smt in smt_context["short_term_bullish"]
                )
            else:
                short_term_smt = False

            htf_smt = any([
                smt_context["1h_htf_bullish"],
                smt_context["4h_htf_bullish"],
                smt_context["7h_htf_bullish"],
                smt_context["4h_previous_bullish"],
                smt_context["7h_previous_bullish"],
                smt_context["daily_previous_bullish"],
                smt_context["4h_current_bullish"],
                smt_context["7h_current_bullish"],
                smt_context["daily_current_bullish"],
            ])

            is_smt = short_term_smt and htf_smt

        return is_smt
    
    def london_smt_check():
        is_bearish_smt = False
        is_bullish_smt = False
        print("xx smt_summary: ##")
        # print("xx smt_summary: ", bullish_smt_summary, bearish_smt_summary)
        if bearish_smt_summary["bearish_smt_7h_liquidity"] is not None or bearish_smt_summary["bearish_smt_4h_liquidity"] is not None:
            is_bearish_smt = True
        if bullish_smt_summary["bullish_smt_7h_liquidity"] is not None or bullish_smt_summary["bullish_smt_4h_liquidity"] is not None:
            is_bullish_smt = True
        return is_bearish_smt, is_bullish_smt
    
    def overextended_atr():
        return market_context.atr_usage >= 2.0
    # HTF BIAS
    # TODO: combine htf bias based on weekly + 1h CISD + FVG and Auction Status
    # Primarily for the following structures as these are balanced inventory structures
        # sandwich_bullish
        # sandwich_bearish
        # sandwich_overlap_bullish
        # sandwich_overlap_bearish
        # bullish_rebalance_compression
        # bearish_rebalance_compression
        # bullish reintergration
        # bearish reintegration


    
    # sweep candle in totally below ib
    def below_ib(last_closed_candle, ib_low):
        if last_closed_candle.high < ib_low:
            return True
        return False
    
    # sweep candle is totally above ib
    def above_ib(last_closed_candle, ib_high):
        if last_closed_candle.low > ib_high:
            return True
        return False

    def filter_longs_london(look_for_longs, session_direction, atr_usage, is_smt):
        if not look_for_longs:
            return False
        if session_direction == "bullish":
            if atr_usage > 0.9:
                look_for_longs = False
                print("not allowing longs as atr > 0.9")
        elif session_direction == "bearish":
            if atr_usage < 0.9 and not is_smt:
                look_for_longs = False
                print("not allowing longs as atr < 0.9 and no smt")
        return look_for_longs

    def filter_shorts_london(look_for_shorts, session_direction, atr_usage, is_smt):
        if not look_for_shorts:
            return False
        if session_direction == "bearish":
            if atr_usage > 0.9:
                look_for_shorts = False
                print("not allowing shorts as atr > 0.9")
        elif session_direction == "bullish":
            if atr_usage < 0.9 and not is_smt:
                look_for_shorts = False
                print("not allowing shorts as atr < 0.9 and no smt")
        return look_for_shorts

    reversal_confirmation = False
    is_reversal_candidate = False
    ib_entry = None
    ib_stop_loss = None
    # direction = "bullish" if candidate.side == "sell_side" else "bearish"
    # check displacement, use displacement for confirmation but not disqualification, as some reversals can be disguised as displacement candles.
    # is_displacement = is_displacement_candle(
    #     last_closed_candle,
    #     daily_atr,
    #     direction,
    #     None,
    # )
    asia_swept = False

    # check session, identify session
    is_london_window = False
    # is_london_window = in_session(current_30m_start, 0, 0, 7, 0)        
    is_1am_wick_window = True if current_window == "7h_wick_0100" else False
    is_london_killzone = False
    # is_london_killzone = in_session(current_30m_start, 3, 0, 5, 0)
    
    is_8am_wick_window = True if current_window == "7h_wick_0800" else False
    is_post_london_killzone = False
    # is_post_london_killzone = in_session(current_30m_start, 5, 0, 6, 30)
    
    is_post_1AM_IB = True if current_window == "post_1AM_IB" else False
    is_post_1AM_IB_old = False
    
    is_post_8AM_IB = True if current_window == "post_8AM_IB" else False
    # in ny killzone lets include 8am wick window as out setup forms around 7hr wicks
    is_ny_am_killzone = False
    # is_ny_am_killzone = in_session(current_30m_start, 8, 0, 11, 30)
    is_ny_lunch_time = False
    # is_ny_lunch_time = in_session(current_30m_start, 12, 0, 13, 30)
    expansion_setup = False
    if market_context.compression_flags["nested_1_in_18"] or market_context.compression_flags["engulfing_1_over_18"]:
        # sweep is valid, already checked
        # check for displacement and structure break
        expansion_setup = True
    if window_name == "7h_wick_0800" and is_ny_am_killzone:
        is_ny_am_killzone = False
    print("----------------------------------------")
    print(f"Candidate: {candidate.instrument} {candidate.side}, {candidate.id}")
    print(f"{candidate.instrument} Structure: ", newyork_context.structure["name"])
    print(f"{co_asset_candidate.instrument} Structure: ", co_asset["newyork_context"].structure["name"])
    print("FVg confirmed: ", candidate.fvg_data)
    print("OB Confirmed:", candidate.ob_confirmed, "| sweep at:", candidate.sweep_timestamp, "| sweep level:", candidate.sweep_level,
                    "| OB data:", candidate.ob_data, "| Final OB confirmed:", candidate.final_ob_confirmed)
    print("is_london_killzone: ", is_london_killzone, " | is_post_london_killzone:", is_post_london_killzone, " |  is_ny_am_killzone: ", is_ny_am_killzone, " | is_ny_lunch_time: ", is_ny_lunch_time, " | window_name: ", window_name)
    # print("market context: ", market_context.values())
    print("bullish 1h smt: ##")
    # print("bullish 1h smt: ", market_context.bullish_smt_1h, "bearish 1h smt: ", market_context.bearish_smt_1h, "bullish 30m swing smt: ", market_context.bullish_smt_30m, "bearish 30m swing smt: ", market_context.bearish_smt_30m)
    
    session_direction = market_context.session_direction
    atr_usage = market_context.atr_usage
    london_context_from_market_context = context_for_london(market_context)

    # smt check
    # is_smt = smt_check()
    is_smt = smt_check_v2()
    is_recent_bearish_smt, is_recent_bullish_smt = london_smt_check()
    print("is_recent_bearish_smt: ", is_recent_bearish_smt)
    print("is_recent_bullish_smt: ", is_recent_bullish_smt)
    # print("weekly_context: ", weekly_context)
    is_bullish_auction_in_progress, is_bearish_auction_in_progress = get_auction_progress_details(
        auction_engine, 
        co_asset["auction_engine"],
    )
    is_st_bullish_auction_in_progress, is_st_bearish_auction_in_progress = get_st_auction_progress_details(
        auction_engine, 
        co_asset["auction_engine"],
    )
    is_atr_filter, is_retracement_exhausted, is_atr_exhausted, is_auction_complete, most_recent_auction_complete_direction, next_anticipated_auction_direction = atr_filter()
    
    # print("is_st_bullish_auction_in_progress: ", is_st_bullish_auction_in_progress)
    # print("is_st_bearish_auction_in_progress: ", is_st_bearish_auction_in_progress)
    print("is_atr_filter: ", is_atr_filter)
    print("daily_atr: ", market_context.daily_atr)
    is_bullish_atr_exhausted, is_bearish_atr_exhausted = direction_atr_exhaustion()
    co_asset_upside_exhausted, co_asset_down_exhausted = co_asset_atr_exhaustion()
    is_atr_overextended = overextended_atr()
    is_displacement = displacement_filter()
    is_rejection = rejection_filter()
    passed_atr_displacement_filter = displacement_atr_filter()
    bullish_atr_target_price = market_context.session_low + market_context.daily_atr
    bearish_atr_target_price = market_context.session_high - market_context.daily_atr
    auction_direction = get_auction_direction(auction_engine.status)
    
    # rejection or fvg_confirmed or strong OB

    is_sweep_rejection = candidate.fvg_confirmed or candidate.sweep_and_ob_confirmed or is_displacement
    def get_structure_smt():
        
        return False
    # check structure smt
    dt_current = current_30m_start
    is_structure_smt = False
    # if dt_current >= 9:
        # is_structure_smt = get_structure_smt()
    
    def check_mitigation_compression_equilibrium():
        allow_ce_longs = True
        allow_ce_shorts = True
        if newyork_context.structure["is_compression"] and newyork_context.structure["compression_state"]["compression_resolved"]:
            look_ce_longs = True
            look_ce_shorts = True
            print("compression resolved")
        elif (
            newyork_context.structure["is_compression"]
            and newyork_context.structure["compression_state"]["equilibrium_resolved"]
            and not liquidity_levels["cr8am_high"]["swept"] and look_for_shorts
        ):

            compression_ce = newyork_context.structure["compression_ce"]

            if candidate.ob_level < compression_ce:
                look_ce_longs = False
                look_ce_shorts = True
                print("compression equilibrium mitigated: bearish candidate")
        
        elif (
            newyork_context.structure["is_compression"]
            and newyork_context.structure["compression_state"]["equilibrium_resolved"]
            and not liquidity_levels["cr8am_low"]["swept"] and look_for_longs
        ):

            compression_ce = newyork_context.structure["compression_ce"]

            if candidate.ob_level > compression_ce:
                look_ce_longs = True
                look_ce_shorts = False
                print("compression equilibrium mitigated: bearish candidate")

        elif newyork_context.structure["is_compression"] and not newyork_context.structure["compression_state"]["compression_partially_resolved"]:
            look_ce_longs = False
            look_ce_shorts = False
            print("compression not resolved: ")
        elif (
            newyork_context.structure["is_compression"]
            and newyork_context.structure["compression_state"]["compression_partially_resolved"] 
            and liquidity_levels["cr8am_low"]["swept"]
        ):
            look_ce_longs = True
            look_ce_shorts = False
            print("compression partially resolved: lows")
        elif (
            newyork_context.structure["is_compression"]
            and newyork_context.structure["compression_state"]["compression_partially_resolved"] 
            and liquidity_levels["cr8am_high"]["swept"]
        ):
            look_ce_longs = False
            look_ce_shorts = True
            print("compression partially resolved: highs")
            
        return allow_ce_longs, allow_ce_shorts

    # -----------------------------------------------
    # disable or allow longs and shorts based on atr_usage and smt
    # -----------------------------------------------
    
    # -----------------------------------------------
    if is_1am_wick_window:
        print("is 1am wick window")
        if look_for_longs:
            if (
                is_atr_filter
                and is_smt
                and is_rejection
            ):
                print("is 1am wick window + ping with is_atr_filter")
                reversal_confirmation = True
                candidate.ping_type = "Mini Rocket" if is_atr_overextended else "Rocket"
                candidate.initial_target_price = market_context.session_high
                
                final_target_text = "ATR"
                candidate.final_target = "MINI" if is_atr_overextended else final_target_text
                candidate.final_target_price = bullish_atr_target_price
                
                # if candidate.ping_type == "Rocket":
                #     london_context.execution_state["rocket_triggered"] = True

            elif (
                is_bullish_continuation
                and not(is_bearish_auction_in_progress or is_st_bearish_auction_in_progress)
                and is_smt
                and is_rejection
                and is_displacement
            ):
                
                print("is 1am wick window + auction direction is bullish + longs")
                reversal_confirmation = True
                # continuation trade
                candidate.ping_type = "Rocket"
                candidate.initial_target_price = market_context.session_high
                candidate.final_target = "ATR"
                if auction_engine.status.active_objective is not None:
                    candidate.final_target_price = auction_engine.status.active_objective
                else:
                    candidate.final_target_price = bullish_atr_target_price 
                # london_context.execution_state["rocket_triggered"] = True

        elif look_for_shorts:

            if (
                is_atr_filter
                and is_smt
                and is_rejection
                and is_displacement
            ):
                print("is 1am wick window + ping with is_atr_filter")
                reversal_confirmation = True
                candidate.ping_type = "Mini Flush" if is_atr_overextended else "Flush"
                candidate.initial_target_price = market_context.session_low
                
                final_target_text = "ATR"
                candidate.final_target = "MINI" if is_atr_overextended else final_target_text
                candidate.final_target_price = bearish_atr_target_price
                
                # if candidate.ping_type == "Flush":
                #     london_context.execution_state["flush_triggered"] = True
            
            elif (
                is_bearish_continuation
                and is_smt
                and is_rejection
                and is_displacement
            ):
                print("is 1am wick window + auction direction is bearish + shorts")
                reversal_confirmation = True
                # continuation trade
                candidate.ping_type = "Flush"
                candidate.initial_target_price = market_context.session_low
                candidate.final_target = "ATR"
                if auction_engine.status.active_objective is not None:
                    candidate.final_target_price = auction_engine.status.active_objective
                else:
                    candidate.final_target_price = bearish_atr_target_price 
                # london_context.execution_state["flush_triggered"] = True
        
    
    elif is_post_1AM_IB:
        print("is post 1am ib window")
        # use structures for precise levels and alerts
        # Asia and London compression
        #   - if 1am doesn't go beyond 18 IB and stays inside, with 1am IB forming inside 18 IB, wait for 8AM candle reaction at compression range of 18IB and 1am IB. implement this in 8am wick window.
        # Asia compression, London expansion or London expansion - recompression
        #   - London expansion: (needs smt at 1am sweep for expansion, otherwise price can continue from upper section of 18 IB)
        #       - if 1am starts inside 18 IB, we have asia compression, we shall look for sweep of 18 IB extremes and high and low of 18 7hr candle and strong rejection back inside 18 IB - 2 AM Reversal, 3AM continuation, Expansion setup
        #           - look for displacement after sweep, smt confirmation (reversal, need SMT as it is early in price delivery)
        #           - if not displacement and SMT after 1am Sweep, look for continuation from 18 IB CE preferebly with SMT
        #           
        #   - London expansion - re-compression
        #       - 1am engulfs 18 IB with no displacement, we have expansion followed by recompression, setup at 6am or 8am with sweep of extremes at compression range of 1am IB
        # - if 1am IB engulfs 18 IB, we have expansion
        #   - if there is a displacement in IB direction, then continuation in the direction of 1am IB expansion
        #   - if there is no displacement, expect recompression, wait for sweep of 1am IB extremes, reversal expansion from sweep of the extremes of 1am compression range
        
        # # wait for sweep of compression range / structure range
            # at this point, invalid sweeps are already being rejected after sweep detection
            # even inducement is checked for nq and es with 10 and 3 points as buffer respectively
            # current sweep is the sweep of compression range
            # there is a candidate -> valid sweep. check for bias, ib rejection, compression context, smt, 
            # expansion trade confirmation
            # get ib reaction data
        # check cross ib relationships between nq and es
        # london_context.structure["compression"] and london_context.structure["ib_relationship"] == "inside":
        london_structure_name = london_context.structure["name"]
        allow_conflict_longs = True
        allow_conflict_shorts = True
        market_phase = None
        market_phase_aligned = True
        print("london market phase: ", london_context.structure["market_phase"])
        print("co asset london market phase: ", co_asset["london_context"].structure["market_phase"])
        if (
            london_context.structure["market_phase"] == MarketPhaseEnums.BULLISH_EXPANSION
            or co_asset["london_context"].structure["market_phase"] == MarketPhaseEnums.BULLISH_EXPANSION
        ): 
            market_phase = MarketPhaseEnums.BULLISH_EXPANSION
        elif (
            london_context.structure["market_phase"] == MarketPhaseEnums.BEARISH_EXPANSION
            or co_asset["london_context"].structure["market_phase"] == MarketPhaseEnums.BEARISH_EXPANSION
        ):
            market_phase = MarketPhaseEnums.BEARISH_EXPANSION
        rocket_triggered = london_context.execution_state["rocket_triggered"]
        flush_triggered = london_context.execution_state["flush_triggered"]
        
        is_rejection = new_rejection_filter()
        is_displacement = new_displacement_filter()
        
        # if market_phase is None, keep markpet_phase_aligned as aligned
        if market_phase == MarketPhaseEnums.BULLISH_EXPANSION:
            if look_for_longs:
                market_phase_aligned = True
            else:
                market_phase_aligned = False
        elif market_phase == MarketPhaseEnums.BEARISH_EXPANSION:
            if look_for_longs:
                market_phase_aligned = False
            else:
                market_phase_aligned = True
        print("is_atr_filter: ", is_atr_filter)
        print("ATR exhausted: ", is_atr_exhausted)
        print("is_retracement_exhausted: ", is_retracement_exhausted)
        print("is_bullish_continuation: ", is_bullish_continuation)
        print("is_bearish_continuation: ", is_bearish_continuation) 
        print("is_smt: ", is_smt)
        print("is_rejection: ", is_rejection)
        print("is_displacement: ", is_displacement)
        print("is_st_bearish_auction_in_progress: ", is_st_bearish_auction_in_progress)
        print("is_st_bullish_auction_in_progress: ", is_st_bullish_auction_in_progress)
        print("is_auction_complete: ", is_auction_complete)
        print("next direction: ", next_anticipated_auction_direction)
        print("weekly_bias: ", weekly_context["bias"])

        if london_structure_name == "compression":
            print("inside compression at 1am IB")
            # price is in compression
            # delivery path: Manipulation and expansion
            # case 1: compression partially resolved and auction complete or retracement complete
            # case 2: compression resolved and auction complete or retracement complete
            if look_for_longs and allow_conflict_longs and not rocket_triggered and market_phase_aligned:
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and liquidity_levels["cr1am_low"]["swept"]
                    and not london_context.structure["compression_state"]["compression_resolved"]
                    
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = london_context.structure["compression_high"]
                    if is_bullish_continuation:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                    else:
                        candidate.final_target = "LIQUIDITY"
                    london_context.execution_state["rocket_triggered"] = True
                elif (
                    is_atr_filter
                    and is_smt
                    and is_rejection 
                    and london_context.structure["compression_state"]["compression_resolved"]
                    and (london_context.structure["compression_state"]["second_sweep"] == "low")
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = london_context.structure["range_high"]
                    if is_bullish_continuation:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                    else:
                        candidate.final_target = "LIQUIDITY"
                    london_context.execution_state["rocket_triggered"] = True
                        
            elif look_for_shorts and allow_conflict_shorts and not flush_triggered and market_phase_aligned:

                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and liquidity_levels["cr8am_high"]["swept"]
                    and not newyork_context.structure["compression_state"]["compression_resolved"]
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.structure["compression_low"]
                    if is_bearish_continuation:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                    else:
                        candidate.final_target = "LIQUIDITY"
                    london_context.execution_state["flush_triggered"] = True
                    
                elif (
                    is_atr_filter
                    and is_smt
                    and is_rejection 
                    and london_context.structure["compression_state"]["compression_resolved"]
                    and (london_context.structure["compression_state"]["second_sweep"] == "high")
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = london_context.structure["range_low"]
                    if is_bearish_continuation:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                    else:
                        candidate.final_target = "LIQUIDITY"
                    london_context.execution_state["flush_triggered"] = True
                    
        elif london_structure_name == "decompression":
            print("decompression at 1am IB")
            # price just resolved asia compression.
            # atr is not exhausted here. so retracement exhaustion or auction completion
            # price is in manipulation or manipulation completed and expansion already started


            print("Look_for_longs: ", look_for_longs)
            print("rocket triggered: ", rocket_triggered)
            if look_for_longs and allow_conflict_longs and not rocket_triggered and market_phase_aligned:
                # scenario 1: manipulation complete as determined by retracement completion or auction completion
                print("LONGS:")
                if is_atr_exhausted:
                    # reversal longs, is_smt, is_rejection, is_displacement
                    # short term auction
                    # is_atr_filter includes filtering of longs and shorts
                    print("ATR exhausted")
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("decompression at 1am IB 1: passed atr checks")
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = london_context.ib_1["high"]
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                        london_context.execution_state["rocket_triggered"] = True
                else:
                    # low of the day.
                    # retracement complete or auction complete
                    # is_retracement_exhausted (does not include longs and shorts filters), so
                    # need to use is_bullish_continuation

                    # retracement complete and bullish continuation found from weekly_state
                    if(
                      is_retracement_exhausted
                      and is_bullish_continuation
                      and is_smt
                      and is_rejection
                      and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("decompression at 1am IB 2 - passed retracement checks")
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = market_context.session_high
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        london_context.execution_state["rocket_triggered"] = True
                    elif (
                        is_auction_complete
                        and next_anticipated_auction_direction != AuctionDirection.BEARISH
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("decompression at 1am IB 3 - auction complete")
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = market_context.session_high
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        london_context.execution_state["rocket_triggered"] = True
                    else:
                        print("not captured")
                         

            elif look_for_shorts and allow_conflict_shorts and not flush_triggered and market_phase_aligned:
                
                if is_atr_exhausted:
                    # reversal longs, is_smt, is_rejection, is_displacement
                    # short term auction
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("decompression at 1am IB 1")
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = london_context.ib_1["low"]
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                        london_context.execution_state["flush_triggered"] = True
                else:
                    # low of the day.
                    # retracement complete or auction complete
                    if(
                        is_retracement_exhausted
                        and is_bearish_continuation
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("decompression at 1am IB 2 bullish retracement complete")
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = market_context.session_low
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        london_context.execution_state["flush_triggered"] = True
                    elif (
                        is_auction_complete
                        and next_anticipated_auction_direction == AuctionDirection.BEARISH
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("decompression at 1am IB 3 - auction complete")
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = market_context.session_low
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        london_context.execution_state["flush_triggered"] = True


        elif london_structure_name == "bullish_migration":
            print("bullish migration at 1am IB")
            # short from is_atr_filter
            # longs only upon bullish auction in progress
                        
            if look_for_longs and allow_conflict_longs and not rocket_triggered and not flush_triggered and market_phase_aligned:
                if is_atr_exhausted:
                    reversal_confirmation = False
                else:
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and is_bullish_auction_in_progress
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = market_context.session_high
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        london_context.execution_state["rocket_triggered"] = True
            elif look_for_shorts and allow_conflict_shorts and not flush_triggered and market_phase_aligned:
                if is_atr_exhausted:
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = (market_context.session_high + market_context.session_low)/2
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                        london_context.execution_state["flush_triggered"] = True
                else:
                
                    # high of the day.
                    # retracement complete or auction complete
                    # is_retracement_exhausted (does not include longs and shorts filters), so
                    # need to use is_bearish_continuation
                    # retracement complete and bearish continuation found from weekly_state

                    print("is_retracement_exhausted: ", is_retracement_exhausted)
                    print("is_auction_complete: ", is_auction_complete)
                    if(
                        is_retracement_exhausted
                        and is_bearish_continuation
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("bullish migration at 1am IB 2 - passed retracement checks")
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = market_context.session_low
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        london_context.execution_state["flush_triggered"] = True
                    elif (
                        is_auction_complete
                        and next_anticipated_auction_direction != AuctionDirection.BULLISH
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("bullish migration at 1am IB 3 - auction complete")
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = market_context.session_low
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        london_context.execution_state["flush_triggered"] = True
                    else:
                        print("not captured")
            

        elif london_structure_name == "bearish_migration":
            print("bearish migration at 1am IB")
            # long from is_atr_filter
            # shorts only upon bearish auction in progress
            
            if look_for_shorts and allow_conflict_shorts and not flush_triggered and not rocket_triggered and market_phase_aligned:
                if is_atr_exhausted:
                    reversal_confirmation = False
                else:
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and is_bearish_auction_in_progress
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = market_context.session_low
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        london_context.execution_state["flush_triggered"] = True
            elif look_for_longs and allow_conflict_longs and not rocket_triggered and market_phase_aligned:
                if is_atr_exhausted:
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = (market_context.session_high + market_context.session_low)/2
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                        # elif is_retracement_exhausted:
                        #     candidate.initial_target_price = market_context.session_open
                        #     candidate.final_target = "ATR"
                        #     candidate.final_target_price = bullish_atr_target_price
                        london_context.execution_state["rocket_triggered"] = True
                else:
                
                    # low of the day.
                    # retracement complete or auction complete
                    # is_retracement_exhausted (does not include longs and shorts filters), so
                    # need to use is_bullish_continuation
                    # retracement complete and bullish continuation found from weekly_state

                    print("is_retracement_exhausted: ", is_retracement_exhausted)
                    print("is_auction_complete: ", is_auction_complete)
                    if(
                        is_retracement_exhausted
                        and is_bullish_continuation
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("bearish migration at 1am IB 2 - passed retracement checks")
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = market_context.session_high
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        london_context.execution_state["rocket_triggered"] = True
                    elif (
                        is_auction_complete
                        and next_anticipated_auction_direction != AuctionDirection.BEARISH
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("bearish migration at 1am IB 3 - auction complete")
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = market_context.session_high
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        london_context.execution_state["rocket_triggered"] = True
                    else:
                        print("not captured")
            
        elif london_structure_name == "bullish_overlap":
            print("bullish overlap at 1am IB")
            
            co_asset_structure_name = co_asset["newyork_context"].structure["name"]
            if co_asset_structure_name in ("bearish_overlap", "bearish_migration"):
                is_smt = True
            if look_for_longs and allow_conflict_longs and not rocket_triggered and not flush_triggered and market_phase_aligned:
                if is_atr_exhausted:
                    reversal_confirmation = False
                else:
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and is_bullish_auction_in_progress
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = market_context.session_low + 2*(market_context.session_high - market_context.session_low)
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        # if is_bearish_continuation:
                        #     candidate.final_target = "LIQUIDITY"
                        # else:
                        #     candidate.final_target = "ATR"
                        #     candidate.final_target_price = bullish_atr_target_price
                        london_context.execution_state["rocket_triggered"] = True
            elif look_for_shorts and allow_conflict_shorts and not flush_triggered and not rocket_triggered and market_phase_aligned:
                if is_atr_exhausted:
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = (market_context.session_high + market_context.session_low)/2
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                        london_context.execution_state["flush_triggered"] = True
                else:
                    print("is_retracement_exhausted: ", is_retracement_exhausted)
                    print("is_auction_complete: ", is_auction_complete)
                    if(
                        is_retracement_exhausted
                        and is_bearish_continuation
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("bullish overlap at 1am IB 2 - passed retracement checks")
                        candidate.ping_type = "Flush"
                        # initial target price is half way to ATR or session_low
                        # candidate.initial_target_price = market_context.session_high - (market_context.session_high - bearish_atr_target_price)/2
                        candidate.initial_target_price = market_context.session_low
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        london_context.execution_state["flush_triggered"] = True
                    elif (
                        is_auction_complete
                        and next_anticipated_auction_direction != AuctionDirection.BULLISH
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("bullish overlap at 1am IB 3 - auction complete")
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = market_context.session_low
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        london_context.execution_state["flush_triggered"] = True
                    else:
                        print("not captured")
                    
        elif london_structure_name == "bearish_overlap":
            print("bearish overlap at 1am IB")
            
            co_asset_structure_name = co_asset["newyork_context"].structure["name"]
            if co_asset_structure_name in ("bullish_overlap", "bullish_migration"):
                is_smt = True
            
            if look_for_shorts and allow_conflict_shorts and not rocket_triggered and not flush_triggered and market_phase_aligned:
                if is_atr_exhausted:
                    reversal_confirmation = False
                else:
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and is_bearish_auction_in_progress
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = market_context.session_high + 2*(market_context.session_high - market_context.session_low)
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        london_context.execution_state["flush_triggered"] = True
            elif look_for_longs and allow_conflict_longs and not flush_triggered and not rocket_triggered and market_phase_aligned:
                if is_atr_exhausted:
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = (market_context.session_high + market_context.session_low)/2
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                        london_context.execution_state["rocket_triggered"] = True
                else:
                    print("is_retracement_exhausted: ", is_retracement_exhausted)
                    print("is_auction_complete: ", is_auction_complete)
                    if(
                        is_retracement_exhausted
                        and is_bullish_continuation
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("bearish overlap at 1am IB 2 - passed retracement checks")
                        candidate.ping_type = "Rocket"
                        # initial target price is half way to ATR or session_low
                        # candidate.initial_target_price = market_context.session_high - (market_context.session_high - bearish_atr_target_price)/2
                        candidate.initial_target_price = market_context.session_high
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        london_context.execution_state["rocket_triggered"] = True
                    elif (
                        is_auction_complete
                        and next_anticipated_auction_direction != AuctionDirection.BEARISH
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        print("bearish overlap at 1am IB 3 - auction complete")
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = market_context.session_high
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        london_context.execution_state["rocket_triggered"] = True
                    else:
                        print("not captured")
            
        else:
            print("No london structure found")
            print("is_bullish_auction_in_progress: ", is_bullish_auction_in_progress)
            print("is_bearish_auction_in_progress: ", is_bearish_auction_in_progress)
            if look_for_shorts and is_bearish_continuation and not is_bullish_auction_in_progress and not flush_triggered and market_phase_aligned:
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and not is_st_bullish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = market_context.session_high - 2*(market_context.session_low - market_context.session_high)
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    london_context.execution_state["flush_triggered"] = True
            elif look_for_longs and is_bullish_continuation and not is_bearish_auction_in_progress  and not rocket_triggered and market_phase_aligned:
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and not is_st_bearish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = market_context.session_high
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    london_context.execution_state["rocket_triggered"] = True
            # not sending alerts when there is no clear structure
            # reversal_confirmation = False
        
    elif is_8am_wick_window:
        # use auction direction + htf bias
        # capture 7h auction completion and structure smt. a unique time for large moves
        # 
        print("is 8am wick window")
        # ny_tz = ZoneInfo("America/New_York")
        
        # nine_am = datetime.combine(
        #     last_closed_candle.timestamp.date(),
        #     time(9, 0),
        #     tzinfo=ny_tz
        # )
        is_rejection = new_rejection_filter()
        is_displacement = new_displacement_filter()
        market_phase = None
        market_phase_aligned = True
        print("london market phase: ", london_context.structure["market_phase"])
        print("co asset london market phase: ", co_asset["london_context"].structure["market_phase"])
        if (
            london_context.structure["market_phase"] == MarketPhaseEnums.BULLISH_EXPANSION
            or co_asset["london_context"].structure["market_phase"] == MarketPhaseEnums.BULLISH_EXPANSION
        ): 
            market_phase = MarketPhaseEnums.BULLISH_EXPANSION
        elif (
            london_context.structure["market_phase"] == MarketPhaseEnums.BEARISH_EXPANSION
            or co_asset["london_context"].structure["market_phase"] == MarketPhaseEnums.BEARISH_EXPANSION
        ):
            market_phase = MarketPhaseEnums.BEARISH_EXPANSION
        dt = last_closed_candle.timestamp
        
        # check for compression at 8am IB
        if (
            (dt.hour == 8 and dt.minute == 30)
            or (dt.hour == 9 and dt.minute == 0)
            or (dt.hour == 9 and dt.minute == 30)
        ):
            print("compression resolution check in 8am wick window")
            if newyork_context.structure["is_compression"]:
                look_for_longs, look_for_shorts = check_mitigation_compression_equilibrium()
        
        
        if market_phase == MarketPhaseEnums.BULLISH_EXPANSION:
            if look_for_longs:
                market_phase_aligned = True
            else:
                market_phase_aligned = False
        elif market_phase == MarketPhaseEnums.BEARISH_EXPANSION:
            if look_for_longs:
                market_phase_aligned = False
            else:
                market_phase_aligned = True
        
        if look_for_longs and allow_conflict_longs:
            if is_atr_exhausted:
                # long from bearish exhaustion
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                ):
                    print("8am wick window, atr exhaustion")
                    reversal_confirmation = True

                    candidate.ping_type = "Rocket"
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["low"]
                        candidate.final_target = "LIQUIDITY"
                        candidate.final_target_price = (market_context.session_high + market_context.session_low)/2
                    else:
                        candidate.initial_target_price = (market_context.session_high + market_context.session_low)/2
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
            else:
                # long from retracement inside bullish continuation
                if (
                    is_retracement_exhausted
                    and is_bullish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                ):
                    print("8am wick window, retracement exhaustion")
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = market_context.session_high
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                # long from auction complete inside bullish continuation
                elif (
                    is_auction_complete
                    and market_phase_aligned
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                ):
                    print("8am wick window, auction complete")
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = market_context.session_high
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                # long from bullish auctin in progress
                elif (
                    is_bullish_auction_in_progress
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                ):
                    print("8am wick window, continuation bullish auction")
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = (market_context.session_low + bullish_atr_target_price)/2
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price


        elif look_for_shorts and allow_conflict_shorts:
            if is_atr_exhausted:
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                ):
                    print("8am wick window, atr exhaustion shorts")
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["high"]
                        candidate.final_target = "LIQUIDITY"
                        candidate.final_target_price = (market_context.session_high + market_context.session_low)/2
                    else:
                        candidate.initial_target_price = (market_context.session_high + market_context.session_low)/2
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
            else:
                if (
                    is_retracement_exhausted
                    and is_bearish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                ):
                    print("8am wick window, retracement exhaustion")
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = market_context.session_low
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                elif (
                    is_auction_complete
                    and market_phase_aligned
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                ):
                    print("8am wick window, auction complete")
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = market_context.session_low
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                elif (
                    is_bearish_auction_in_progress
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                ):
                    print("8am wick window, continuation bearish auction")
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = (market_context.session_high + bearish_atr_target_price)/2
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price

            

    elif is_post_8AM_IB:
        is_rejection = new_rejection_filter()
        is_displacement = new_displacement_filter()
        
        # compression
            # 8am IB inside 1am IB
            # 8am IB between 18 IB and 1am IB
        # Early expansion
            # 8am IB engulfs 1am IB
            ## continuation
                # continuation here implies reversal from 1am 
                # 1am IB direction, displacement above 1am IB, retracement to top of 1am IB
                # formation of OB after 2am IB in 1AM IB direction
            
        # continuation: ib direction, rejection from ib extreme or ce + rejection of 2am IB + no deep retracement into engulfing range
        # ib direction
        direction_8am_ib = newyork_context.structure["ib_direction_8"]
        # Ib_relationship: inside_1am, inside_18, engulfing_1am, engulfing_18, sandwich, above_1_18,
        # partial_overlap_bullish, partial_overlap_neutral, below_1_18, partial_overlap_bearish
        ib_relationship = newyork_context.structure["ib_relationship"]
        structure_name = newyork_context.structure["name"]
        # if ib_relationship in ("inside_1am", "inside_18"):
        # get relative IB relationship context
        # for example nq sandwich and es not. if sandwich by 9. ignore trade at 9 we need a sweep of extreme
        # reset IBs
        # split different filters like displacement, atr_usage, smt, direction, htf bias, 
        passed_atr_displacement_filter = displacement_atr_filter()
        # ===========================================
        # cross asset relationships and final context
        # ===========================================
        # cross asset alignment relationships
        # same and similar : confidence, inducement,leader, laggard
        # conflicting: preferred direction, conflic_resolution_direction
        # all cross asset relationships: inducement check
        cross_alignment = analyze_cross_asset_alignment(
            # nq structure
            newyork_context.structure if candidate.instrument == "NQ" else co_asset["newyork_context"].structure,
            # es structure
            co_asset["newyork_context"].structure if candidate.instrument == "NQ" else newyork_context.structure,
            # nq atr exhaustion

            market_context.overnight_expansion or market_context.exhaustion if candidate.instrument == "NQ" else co_asset["market_context"].overnight_expansion or co_asset["market_context"].exhaustion,
            # es atr exhasution
            co_asset["market_context"].overnight_expansion or co_asset["market_context"].exhaustion if candidate.instrument == "NQ" else market_context.overnight_expansion or market_context.exhaustion,
        )
        
        structure_bias = "bullish" if look_for_longs else "bearish"
        htf_weekly_bias = weekly_context["bias"] if weekly_context["bias"] is not None else structure_bias
        print("HTF WEEKLY BIAS: ", htf_weekly_bias.value)
        print("HTF bias in weekly context bias : ", weekly_context["bias"])
        htf_weekly_bias_enum = weekly_context["bias"] if weekly_context["bias"] is not None else WeeklyBiasEnums.NEUTRAL
        direction_context = determine_ping_direction(
            cross_alignment,
            newyork_context.structure if candidate.instrument == "NQ" else co_asset["newyork_context"].structure,
            co_asset["newyork_context"].structure if candidate.instrument == "NQ" else newyork_context.structure,
            htf_weekly_bias,
        )
        # inducement asset needs extra confirmation - strong OB
        require_strong_ob = False
        if (direction_context["inducement_asset"] is not None 
            and direction_context["inducement_asset"] == candidate.instrument):
            require_strong_ob = True
        
        # conflict handling
        allow_conflict_longs = True
        allow_conflict_shorts = True
        # in true directional conflict structures (not neutraal structures, and not same structure names)
        # htf bias is used to allow trades in that direction but if that direction is exhausted allow reversal
        
        # TODO: pausing conflict shorts and longs flags. review later
        # if direction_context["true_directional_conflict"] and not is_atr_filter:

        #     if direction_context["conflict_resolution_direction"] == "bullish":
        #         allow_conflict_shorts = False

        #     elif direction_context["conflict_resolution_direction"] == "bearish":
        #         allow_conflict_longs = False
                
        # base confidence scoring
        base_confidence_modifier = 0

        if direction_context["confidence"] == "very_high":
            base_confidence_modifier += 2

        elif direction_context["confidence"] == "high":
            base_confidence_modifier += 1

        elif direction_context["confidence"] == "low":
            base_confidence_modifier -= 1
        # ===========================================
        # *******************************************
        # ===========================================

        # if ib_relationship == "inside_1am":
        # print("compression resolution check in post 8am IB window")
        # ====================================
        # staircase confirmations
        # ====================================
        # block completed - VX Auction Engine + Retracement Exhaustion
        if structure_name == "staircase_gap_bullish":
            print("structure : staircase_gap_bullish")
            # strongest bullish migration structure
            # no overlap between IBs
            # active bullish repricing / migration
            # In staircase gap structures, shorts require migration failure — not just exhaustion

            # core pings:
            # long from retest of IB1 ↔ IB8 gap (Rocket)
            # short only after migration failure (Flush)
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if look_for_longs and allow_conflict_longs:
                # primary continuation setup TODO: update with auction complete
                # expect mitigation into latest migration gap
                # staircase gap bullish is already migrated and atr could be close to atr exhaustion
                # so atr filter is too restrictive
                # sweep is already validated to be sweeping ib8 lows or retesting gaps
                print("ob8_mtl_low swept: ", liquidity_levels["ob8_mtl_low"]["swept"])
                print("mr8am_mtl_low swept: ", liquidity_levels["mr8am_mtl_low"]["swept"])
                if (
                    # not is_atr_filter
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (liquidity_levels["ob8_mtl_low"]["swept"] or liquidity_levels["mr8am_mtl_low"]["swept"])
                    and candidate.ob_level >
                        newyork_context.structure["mitigation_level"] and candidate.ob_level < newyork_context.structure["range_high"]
                    and not flush_triggered
                    and not is_st_bearish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # continuation target
                    candidate.initial_target_price = newyork_context.structure["range_high"]
                    # if htf_weekly_bias_enum == WeeklyBiasEnums.NEUTRAL_BULLISH:
                    if is_bearish_continuation:
                        candidate.final_target = "LIQUIDITY"
                    else:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True


            elif look_for_shorts and allow_conflict_shorts:

                # only allow shorts after:
                # upside ATR exhaustion or retracement exhaustion or auction complete
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not flush_triggered
                    and not is_st_bullish_auction_in_progress
                ):
                    print("atr exhaustion in :", structure_name)
                    reversal_confirmation = True
                    candidate.initial_target_price = newyork_context.structure["mitigation_level"]
                    candidate.ping_type = "Flush"
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["high"]
                        candidate.final_target_price =  newyork_context.structure["mitigation_level"]
                        candidate.final_target = "MITL"
                    elif is_bullish_atr_exhausted:
                        # Exhaustion: mitigation first, then Daily Open
                        candidate.final_target = "LIQUIDITY"
                        candidate.final_target_price = newyork_context.ib_1["low"]
                    elif not is_bullish_atr_exhausted:
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                    
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bearish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    print("retracement exhaustion in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = market_context.session_open
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                    
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                ):
                    print("auction complete in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # TODO: update targets with auction objectives
                    candidate.initial_target_price = market_context.session_open
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                    
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "staircase_gap_bearish":
            print("structure : staircase_gap_bearish")
            # strongest bearish migration structure
            # no overlap between IBs
            # active bearish repricing / migration
            # In staircase gap structures, longs require migration failure — not just exhaustion
            # core pings:
            # short from retest of IB1 ↔ IB8 gap (Flush)
            # long only after migration failure (Rocket)
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if look_for_shorts and allow_conflict_shorts:
                # primary continuation setup TODO: update with auction complete
                # expect mitigation into latest migration gap
                # staircase gap bearish is already migrated and atr could be close to atr exhaustion
                # so atr filter is too restrictive
                # sweep is already validated to be sweeping ib8 high or retesting gaps
                print("ob8_mtl_high swept: ", liquidity_levels["ob8_mtl_high"]["swept"])
                print("mr8am_mtl_high swept: ", liquidity_levels["mr8am_mtl_high"]["swept"])
                if (
                    # not is_atr_filter
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (liquidity_levels["ob8_mtl_high"]["swept"] or liquidity_levels["mr8am_mtl_high"]["swept"])
                    and candidate.ob_level <
                        newyork_context.structure["mitigation_level"] and candidate.ob_level > newyork_context.structure["range_low"]
                    and not rocket_triggered
                    and not is_st_bullish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # continuation target
                    candidate.initial_target_price = newyork_context.structure["range_low"]
                    if is_bullish_continuation:
                        candidate.final_target = "LIQUIDITY"
                    else:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True


            elif look_for_longs and allow_conflict_longs:

                # only allow longs after:
                # upside ATR exhaustion or retracement exhaustion or auction complete
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not rocket_triggered
                    and not is_st_bearish_auction_in_progress
                ):
                    print("atr exhaustion in :", structure_name)
                    reversal_confirmation = True
                    candidate.initial_target_price = newyork_context.structure["mitigation_level"]
                    candidate.ping_type = "Rocket"
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["low"]
                        candidate.final_target_price =  newyork_context.structure["mitigation_level"]
                        candidate.final_target = "MITL"
                    elif is_bearish_atr_exhausted:
                        # Exhaustion: mitigation first, then Daily Open
                        candidate.final_target = "LIQUIDITY"
                        candidate.final_target_price = newyork_context.ib_1["high"]
                    elif not is_bearish_atr_exhausted:
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                    
                    newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bullish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    print("retracement exhaustion in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = market_context.session_open
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                    
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                ):
                    print("auction complete in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # TODO: update targets with auction objectives
                    candidate.initial_target_price = market_context.session_open
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

            
        
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "staircase_early_overlap_bullish":
            print("structure : staircase_early_overlap_bullish")
            # ideal trades:
            # 1. sweep of ib8 low + 3m smt long to ATR or HTF
            # 2. sweep of MTL + 3m smt long to ATR or HTF
            # 
            # In staircase overlap structures, liquidity resolution matters more than retracement depth
            # bullish migration already accepted
            # latest overlap formed early during migration in early london session
            # possible expansion in london
            # typically behaves like:
            # post-compression continuation structure

            # core pings:
            # long from equilibrium / mitigation (Rocket) - between ib8 low and overlap region, can even retest DO
            # short only after upside ATR exhaustion (Flush)
            # staircase gap bullish is already migrated and atr could be close to atr exhaustion
            # so atr filter is too restrictive
            # sweep is already validated to be sweeping ib8 lows or retesting gaps
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if look_for_longs and allow_conflict_longs:
                # primary continuation setup
                # expect shallow or deep mitigation based on migration strength from IB1 to IB8
                if (
                    # not is_atr_filter
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (is_bullish_auction_in_progress or (is_auction_complete and next_anticipated_auction_direction != AuctionDirection.BEARISH))
                    and not is_st_bearish_auction_in_progress
                    # and candidate.ob_level > newyork_context.ib_1["high"] and candidate.ob_level < newyork_context.structure["range_high"]
                    # and (liquidity_levels["ob8_mtl_low"]["swept"] or liquidity_levels["mr8am_mtl_low"]["swept"])
                    # and candidate.ob_level >
                    #     newyork_context.structure["mitigation_level"] and candidate.ob_level < newyork_context.structure["range_high"]
                    and not flush_triggered
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # target opposite end of active migration range
                    candidate.initial_target_price = newyork_context.structure["range_high"]
                    if is_bearish_continuation:
                        candidate.final_target = "LIQUIDITY"
                    else:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

            elif look_for_shorts and allow_conflict_shorts:
                # only allow shorts after:
                # upside ATR exhaustion or retracement exhaustion or auction complete
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.initial_target_price = newyork_context.structure["mitigation_level"]
                    candidate.ping_type = "Flush"
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["high"]
                        candidate.final_target_price =  newyork_context.structure["mitigation_level"]
                        candidate.final_target = "MITL"
                    elif is_bullish_atr_exhausted:
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                    elif not is_bullish_atr_exhausted:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                    
                    if candidate.ping_type == "Flush":
                        newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bearish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    print("retracement exhaustion in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.ib_1["high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    print("auction complete in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # TODO: update targets with auction objectives
                    candidate.initial_target_price = newyork_context.ib_1["high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                

        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "staircase_late_overlap_bullish":
            print("structure xx : staircase_late_overlap_bullish")
            # core pings: 
                # long from mitigation level (expansion)
                # short after ATR exhaustion (Flush)
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            print("is_atr_filter xx: ", is_atr_filter)
            if not liquidity_levels["cr8am_low"]["swept"]:
                look_for_longs = False
            if not liquidity_levels["cr8am_high"]["swept"]:
                look_for_shorts = False
            # migration has weakened at 8am IB. could be consolidating and expanding higher
            # use short term auction complete check
            if look_for_longs and allow_conflict_longs:
                if is_bullish_continuation:
                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and candidate.ob_level >
                            newyork_context.structure["mitigation_level"] and candidate.ob_level < newyork_context.structure["range_high"]
                        and not flush_triggered
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                
                if is_bearish_continuation:
                    reversal_confirmation = False

            elif look_for_shorts and allow_conflict_shorts:
                # shorts from atr exhaustion, retracement exhaustion and auction complete
                # same as bullish migration
                # use market_phase_aligned filter
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.initial_target_price = newyork_context.structure["mitigation_level"]
                    candidate.ping_type = "Flush"
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["high"]
                        candidate.final_target_price =  newyork_context.structure["mitigation_level"]
                        candidate.final_target = "MITL"
                    elif is_bullish_atr_exhausted:
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                    elif not is_bullish_atr_exhausted:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                    
                    if candidate.ping_type == "Flush":
                        newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bearish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    print("retracement exhaustion in :", structure_name)

                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # initial target = london low or ib_1 low
                    candidate.initial_target_price = newyork_context.ib_1["low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    print("auction complete in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # TODO: update targets with auction objectives
                    candidate.initial_target_price = newyork_context.ib_1["low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

        # block completed - VX Auction Engine + Retracement Exhaustion
        # TODO: intergrate weekly profile
        elif structure_name == "staircase_early_overlap_bearish":
            print("structure : staircase_early_overlap_bearish")
            # In staircase overlap structures,
            # liquidity resolution matters more than retracement depth

            # bearish migration already accepted
            # latest overlap formed early during migration in early london session
            # typically behaves like:
            # post-compression continuation structure

            # core pings:
            # short from equilibrium / mitigation (Flush)
            # - between ib8 high and overlap region, can even retest DO
            # long only after downside ATR exhaustion (Rocket)
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if look_for_shorts and allow_conflict_shorts:
                # primary continuation setup
                # expect shallow or deep mitigation based on migration strength from IB1 to IB8
                if (
                    # not is_atr_filter
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (is_bearish_auction_in_progress or (is_auction_complete and next_anticipated_auction_direction != AuctionDirection.BULLISH))
                    and not is_st_bullish_auction_in_progress
                    # and candidate.ob_level > newyork_context.ib_1["high"] and candidate.ob_level < newyork_context.structure["range_high"]
                    # and (liquidity_levels["ob8_mtl_low"]["swept"] or liquidity_levels["mr8am_mtl_low"]["swept"])
                    # and candidate.ob_level >
                    #     newyork_context.structure["mitigation_level"] and candidate.ob_level < newyork_context.structure["range_high"]
                    and not rocket_triggered
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # target opposite end of active migration range
                    candidate.initial_target_price = newyork_context.structure["range_low"]
                    if is_bullish_continuation:
                        candidate.final_target = "LIQUIDITY"
                    else:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            elif look_for_longs and allow_conflict_longs:
                # only allow longs after:
                # upside ATR exhaustion or retracement exhaustion or auction complete
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.initial_target_price = newyork_context.structure["mitigation_level"]
                    candidate.ping_type = "Rocket"
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["low"]
                        candidate.final_target_price =  newyork_context.structure["mitigation_level"]
                        candidate.final_target = "MITL"
                    elif is_bearish_atr_exhausted:
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                    elif not is_bearish_atr_exhausted:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                    
                    if candidate.ping_type == "Rocket":
                        newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bullish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    print("retracement exhaustion in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.ib_1["low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    print("auction complete in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # TODO: update targets with auction objectives
                    candidate.initial_target_price = newyork_context.ib_1["low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                

            
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "staircase_late_overlap_bearish":
            print("structure : staircase_late_overlap_bearish")
            print("allow_conflict_longs: ", allow_conflict_longs)
            print("allow_conflict_shorts: ", allow_conflict_shorts)
            # core pings: 
                # short from mitigation level (Flush)
                # long after ATR exhaustion (Rocket)
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            print("allow conflict longs: ", allow_conflict_longs)
            if not liquidity_levels["cr8am_low"]["swept"]:
                look_for_longs = False
            if not liquidity_levels["cr8am_high"]["swept"]:
                look_for_shorts = False

            if look_for_shorts and allow_conflict_shorts:
                if is_bearish_continuation:
                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and candidate.ob_level <
                            newyork_context.structure["mitigation_level"] and candidate.ob_level > newyork_context.structure["range_low"]
                        and not rocket_triggered
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                
                if is_bullish_continuation:
                    reversal_confirmation = False

            elif look_for_longs and allow_conflict_longs:
                # longs from atr exhaustion, retracement exhaustion and auction complete
                # same as bearish migration
                # use market_phase_aligned filter
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.initial_target_price = newyork_context.structure["mitigation_level"]
                    candidate.ping_type = "Rocket"
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["low"]
                        candidate.final_target_price =  newyork_context.structure["mitigation_level"]
                        candidate.final_target = "MITL"
                    elif is_bearish_atr_exhausted:
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                    elif not is_bearish_atr_exhausted:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                    
                    if candidate.ping_type == "Rocket":
                        newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bullish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    print("retracement exhaustion in :", structure_name)

                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # initial target = london high or ib_1 high
                    candidate.initial_target_price = newyork_context.ib_1["high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    print("auction complete in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # TODO: update targets with auction objectives
                    candidate.initial_target_price = newyork_context.ib_1["high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "staircase_bullish":
            print("structure : staircase_bullish")
            # continuous overlap bullish migration and equilibrium constantly rebuilding upward
            # continuous overlap migration favors exhaustion reversals more than explosive continuation
            # no displacement gaps
            # grinding continuation structure

            # core ping:
                # high probability Flush after ATR exhaustion
                # longs possible but lower expansion quality
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]

            if look_for_longs and allow_conflict_longs:

                # continuation possible
                # but lower quality than staircase gap structures
                # not sure about longs, once bearish move starts it will flush to daily open
                
                # longs after sweep of MTL (ce of ib8 high and ib18 low) and compression low
                # ob level above MTL or CR low and less than IB8 high

                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and candidate.ob_level < newyork_context.structure["range_high"]
                    and (
                        candidate.ob_level > newyork_context.structure["mitigation_level"]
                        or candidate.ob_level > newyork_context.structure["compression_low"]
                        )
                    and not is_st_bearish_auction_in_progress
                    and not flush_triggered
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.structure["range_high"]
                    candidate.final_target = "ATR" if is_bullish_continuation else "LIQUIDITY"
                    if is_bullish_continuation:
                        candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

            elif look_for_shorts and allow_conflict_shorts:

                # ideal setup:
                # exhaustion reversal after grinding migration
                
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not flush_triggered
                    and not is_st_bullish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.ib_18["high"]
                    candidate.final_target = "RL"
                    candidate.final_target_price = newyork_context.ib_18["low"]
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["high"]
                        candidate.final_target = "LIQUIDITY"
                        candidate.final_target_price = None
                    
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bearish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.ib_18["low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.ib_18["low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                

        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "staircase_bearish":
            print("structure : staircase_bearish")
            # continuous overlap bearish migration and equilibrium constantly rebuilding downward
            # continuous overlap migration favors exhaustion reversals more than explosive continuation
            # no displacement gaps
            # grinding continuation structure

            # core ping:
                # high probability Rocket after ATR exhaustion
                # shorts possible but lower expansion quality
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]

            if look_for_shorts and allow_conflict_shorts:
            
                # continuation possible
                # but lower quality than staircase gap structures
                # not sure about shorts, once bullish move starts it will rocket to daily open
                
                # shorts after sweep of MTL (ce of ib8 high and ib18 low) and compression high
                # ob level below MTL or CR high and > than IB8 low

                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and candidate.ob_level > newyork_context.structure["range_low"]
                    and (
                        candidate.ob_level < newyork_context.structure["mitigation_level"]
                        or candidate.ob_level < newyork_context.structure["compression_high"]
                        )
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.structure["range_low"]
                    candidate.final_target = "ATR" if is_bearish_continuation else "LIQUIDITY"
                    if is_bearish_continuation:
                        candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            elif look_for_longs and allow_conflict_longs:

                # ideal setup:
                # exhaustion reversal after grinding migration
                
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not rocket_triggered
                    and not is_st_bearish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.ib_18["low"]
                    candidate.final_target = "RL"
                    candidate.final_target_price = newyork_context.ib_18["low"]
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["low"]
                        candidate.final_target = "LIQUIDITY"
                        candidate.final_target_price = None
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bearish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.ib_18["high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.ib_18["high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

        # =====================================================
        # ACCEPTANCE COMPRESSION CONFIRMATIONS
        # TODO: candidate.fvg_confirmed may not be always true, need sweep_and_ob or fvg_confirmed or sweep rejection
        # at compression sweep
        # =====================================================
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bullish_acceptance_compression":
            print("structure : bullish_acceptance_compression")

            # bullish migration accepted first
            # then compression formed inside higher value

            # active compression structure
            # inducement/sweeps likely before expansion release

            # mitigation can occur:
            # - at IB1/IB8 extremes
            # - OR deeper into migration equilibrium
            #   between IB18 high and IB1 low

            # core pings:
                # long after downside liquidity sweep (Rocket)
                # short only after failed bullish acceptance + ATR exhaustion
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            # compression resolution
            look_for_longs, look_for_shorts = check_mitigation_compression_equilibrium(structure_name)
            if look_for_longs and allow_conflict_longs:
                # primary setup:
                # bullish release after compression sweep
                # Compression reversals are validated more by failed continuation than by immediate displacement
                    # so displacement check or strong body check is optional.
                    # we are only checking if there is an fvg formed inside the OB
                # filter sweeps for compression lows or mitigation level or 
                # sweep and ob candles rejecting compression lows, mitigation level
                # since this is compression, we need sweep with strong rejection
                # sweep candle time will be ping time
                # atr filter may be too restrictive
                if(
                    is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    if is_bullish_continuation:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                    else:
                        candidate.final_target = "LIQUIDITY"
                        
                    newyork_context.execution_state["rocket_triggered"] = True

            elif look_for_shorts and allow_conflict_shorts:
                # allow shorts only after:
                # failed bullish compression
                # upside ATR exhaustion
                # failed continuation
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.structure["mitigation_level"]
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_1["high"]
                        candidate.final_target_price = newyork_context.ib_8["ce"]
                        candidate.final_target = "MITL"
                    elif is_bullish_atr_exhausted:
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                    elif not is_bullish_atr_exhausted:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                    
                    if candidate.ping_type == "Flush":
                        newyork_context.execution_state["flush_triggered"] = True
                
                elif (
                    is_retracement_exhausted
                    and is_bearish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    print("retracement exhaustion in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # initial target = london low or ib_1 low
                    candidate.initial_target_price = newyork_context.ib_1["low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    print("auction complete in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # TODO: update targets with auction objectives
                    candidate.initial_target_price = newyork_context.ib_1["low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bearish_acceptance_compression":
            print("structure : bearish_acceptance_compression")
            
            # bearish migration accepted first
            # then compression formed inside lower value

            # active compression structure
            # inducement/sweeps likely before expansion release

            # mitigation can occur:
            # - at IB1/IB8 extremes
            # - OR deeper into transition equilibrium
            #   between IB18 low and IB1 high

            # core pings:
            # short after upside liquidity sweep (Flush)
            # long only after failed bearish acceptance + ATR exhaustion
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            # compression resolution
            look_for_longs, look_for_shorts = check_mitigation_compression_equilibrium(structure_name)
            if look_for_shorts and allow_conflict_shorts:
                # primary setup:
                # bearish release after compression sweep
                # Compression reversals are validated more by failed continuation than by immediate displacement
                    # so displacement check or strong body check is optional.
                    # we are only checking if there is an fvg formed inside the OB
                # filter sweeps for compression highs or mitigation level or 
                # sweep and ob candles rejecting compression highs, mitigation level
                # since this is compression, we need sweep with strong rejection
                # sweep candle time will be ping time
                # atr filter may be too restrictive
                if(
                    is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    if is_bearish_continuation:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                    else:
                        candidate.final_target = "LIQUIDITY"
                        
                    newyork_context.execution_state["flush_triggered"] = True

            elif look_for_longs and allow_conflict_longs:
                # allow longs only after:
                # failed bearish compression
                # upside ATR exhaustion
                # failed continuation
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.structure["mitigation_level"]
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_1["low"]
                        candidate.final_target_price = newyork_context.ib_8["ce"]
                        candidate.final_target = "MITL"
                    elif is_bearish_atr_exhausted:
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                    elif not is_bullish_atr_exhausted:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                    
                    if candidate.ping_type == "Rocket":
                        newyork_context.execution_state["rocket_triggered"] = True
                
                elif (
                    is_retracement_exhausted
                    and is_bullish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    print("retracement exhaustion in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # initial target = london high or ib_1 high
                    candidate.initial_target_price = newyork_context.ib_1["high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    print("auction complete in :", structure_name)
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # TODO: update targets with auction objectives
                    candidate.initial_target_price = newyork_context.ib_1["high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

                
        # =====================================================
        # REBALANCE COMPRESSION CONFIRMATIONS
        # =====================================================
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bullish_rebalance_compression":
            print("structure : bullish_rebalance_compression")

            # initial bullish migration occurred
            # then price compressed/rebalanced back into IB18

            # active rebalance compression structure
            #
            # both directions possible:
            # - Flush from compression highs
            # - Rocket from compression lows
            #
            # liquidity resolution matters more than retracement depth

            # ATR determines:
            # whether further expansion is feasible
            # after sweep validation add a flag

            # here structure is bullish, so 
            # set final targets accordingly, for sweep of compression_high, final_target = compression_lows, ping_type = Mini Flush
            # for sweep of Lows, final_target = ATR, initial_target= Compression_highs, Ping_type = Rocket
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            look_for_longs, look_for_shorts = check_mitigation_compression_equilibrium()
            if look_for_longs and allow_conflict_longs:

                # Rocket:
                # typical bullish setup, initial bullish migration, retest of DO, and the expanding higher
                # sweep of compression lows
                # failed downside acceptance
                #
                # can revisit:
                # - premarket highs and ATR
                # - IB1 highs
                # - migration highs
                if (
                    is_retracement_exhausted
                    and is_bullish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.structure["compression_high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.structure["compression_high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                    
            elif look_for_shorts and allow_conflict_shorts:

                # Flush:
                # sweep of compression highs
                # rejection from migration equilibrium
                # continuation setup, high of day formed in london
                
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (is_bearish_auction_in_progress or (is_auction_complete and next_anticipated_auction_direction != AuctionDirection.BULLISH))
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.structure["compression_low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

                    if is_bullish_continuation:
                        candidate.final_target = "LIQUIDITY"
                        candidate.final_target_price = None
                
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bearish_rebalance_compression":
            print("structure : bearish_rebalance_compression")
            # initial bearish migration occurred
            # then price compressed/rebalanced back into IB18

            # active rebalance compression structure
            #
            # both directions possible:
            # - Rocket from compression lows
            # - Flush from compression highs
            #
            # liquidity resolution matters more than retracement depth

            # ATR determines:
            # whether further expansion is feasible
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            look_for_longs, look_for_shorts = check_mitigation_compression_equilibrium()
            if look_for_shorts and allow_conflict_shorts:

                # Flush:
                # typical bearish setup, initial bearish migration, retest of DO, and the expanding lower
                # sweep of compression highs
                # failed upside acceptance
                #
                # can revisit:
                # - premarket lows and ATR
                # - IB1 lows
                # - migration lows
                if (
                    is_retracement_exhausted
                    and is_bearish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.structure["compression_low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.structure["compression_low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                    
            elif look_for_longs and allow_conflict_longs:

                # Rocket:
                # sweep of compression lows
                # rejection from migration equilibrium
                # continuation setup, low of day formed in london
                
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (is_bullish_auction_in_progress or (is_auction_complete and next_anticipated_auction_direction != AuctionDirection.BEARISH))
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.structure["compression_high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

                    if is_bearish_continuation:
                        candidate.final_target = "LIQUIDITY"
                        candidate.final_target_price = None
        
        
        # ====================================
        # reintegration confirmations
        # ==================================== 
        # Especially In Reintegration Environments The move often begins through acceptance failure
        # key confirmations: smt, atr > 0.9, sweep of IB8 extremes, 30m OB, 3m imbalance
        # optional but not required: displacement, 30m ob is acceptance failure
        # cross asset structure alignment?
        # ping type : Flush (failed continuation after trapped positioning)
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bullish_reintegration":
            print("structure : bullish reintegration")
            # weakened bullish structure
            # allow shorts if atr left
            # allow longs if atr exhaustion or used, smt, cross asset alignment
            # this is weak compression = so inducement is additional confirmation, not required
            # additional check using co_asset structure alignment
            # atr usage above open >0.9, no expansion below open
            # atr exhaustion -> reversal to ib1 high
            
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            # TODO: atr usage above or below open
            if newyork_context.structure["is_strong_compression"]:
                look_for_longs, look_for_shorts = check_mitigation_compression_equilibrium()
                # atr is not reached
                # continuation shorts
                # retracement complete in bullish_continuation
                if look_for_shorts and allow_conflict_shorts:
                    # primary setup:
                    # bearish release after compression sweep
                    # Compression reversals are validated more by failed continuation than by immediate displacement
                        # so displacement check or strong body check is optional.
                        # we are only checking if there is an fvg formed inside the OB
                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and (is_bearish_auction_in_progress or (is_auction_complete and next_anticipated_auction_direction != AuctionDirection.BULLISH))
                        and not is_st_bullish_auction_in_progress
                        and not flush_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                elif look_for_longs and allow_conflict_longs:
                    # auction complete or retracement complete
                    if (
                        is_retracement_exhausted
                        and is_bullish_continuation
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bearish_auction_in_progress
                        and not rocket_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                    elif (
                        is_auction_complete
                        and next_anticipated_auction_direction != AuctionDirection.BEARISH
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bearish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True

            else:
                if look_for_shorts and allow_conflict_shorts:
                    # classic protraction when is_bearish_continuation
                    
                    if(
                        (is_bearish_continuation or htf_weekly_bias_enum == WeeklyBiasEnums.NEUTRAL)
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and (liquidity_levels["cr8am_high"]["swept"] or co_asset["liquidity_levels"]["cr8am_high"]["swept"])
                        and candidate.ob_level < newyork_context.structure["mitigation_level"]
                        and not is_st_bullish_auction_in_progress
                        and not flush_triggered  
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                elif look_for_longs and allow_conflict_longs:
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bearish_auction_in_progress
                        and not rocket_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        final_target_text = "DO" if is_bearish_atr_exhausted else "ATR"
                        if is_atr_overextended:
                            candidate.initial_target_price = newyork_context.ib_8["low"]
                            candidate.final_target = "LIQUIDITY"
                        else:
                            candidate.final_target = final_target_text
                            candidate.final_target_price = market_context.session_open if final_target_text == "DO" else bullish_atr_target_price
                        
                        newyork_context.execution_state["rocket_triggered"] = True
                
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bearish_reintegration":
            print("structure : bearish reintegration")
            # TODO: separate sections for strong and weak compression
            # weakened bearish structure
            # allow longs if atr left
            # allow shorts if atr exhaustion or used, smt, cross asset alignment
            # this is weak compression = so inducement is additional confirmation, not required
            # additional check using co_asset structure alignment
            # atr usage below open >0.9, no expansion above open
            # atr exhaustion -> reversal to ib1 low
            print("atr filter value: ", is_atr_filter)
            # TODO: atr usage above or below open
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if newyork_context.structure["is_strong_compression"]:
                look_for_longs, look_for_shorts = check_mitigation_compression_equilibrium()
                # atr is not reached
                # continuation longs
                # retracement complete in bearish_continuation
                if look_for_longs and allow_conflict_longs:
                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and (is_bullish_auction_in_progress or (is_auction_complete and next_anticipated_auction_direction != AuctionDirection.BEARISH))
                        and not is_st_bearish_auction_in_progress
                        and not rocket_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                elif look_for_shorts and allow_conflict_shorts:
                    # auction complete or retracement complete
                    if (
                        is_retracement_exhausted
                        and is_bearish_continuation
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                        and not flush_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                    elif (
                        is_auction_complete
                        and next_anticipated_auction_direction != AuctionDirection.BULLISH
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                            
            else:
                if look_for_longs and allow_conflict_longs:
                    # classic protraction when is_bullish_continuation
                    
                    if(
                        (is_bullish_continuation or htf_weekly_bias_enum == WeeklyBiasEnums.NEUTRAL)
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and (liquidity_levels["cr8am_low"]["swept"] or co_asset["liquidity_levels"]["cr8am_low"]["swept"])
                        and candidate.ob_level > newyork_context.structure["mitigation_level"]
                        and not is_st_bearish_auction_in_progress
                        and not rocket_triggered   
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                elif look_for_shorts and allow_conflict_shorts:
                    if (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not is_st_bullish_auction_in_progress
                        and not flush_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        final_target_text = "DO" if is_bearish_atr_exhausted else "ATR"
                        if is_atr_overextended:
                            candidate.initial_target_price = newyork_context.ib_8["high"]
                            candidate.final_target = "LIQUIDITY"
                        else:
                            candidate.final_target = final_target_text
                            candidate.final_target_price = market_context.session_open if final_target_text == "DO" else bearish_atr_target_price
                        
                        newyork_context.execution_state["flush_triggered"] = True
            
        # ====================================
        # value flip confirmations
        # ==================================== 
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bullish_value_flip":
            print("structure : bullish value flip")
            # strong bearish repricing structure
            # failed bullish migration
            # market migrated below prior value aggressively

            # core pings:
                # short continuation from mitigation (Flush)
                # long only after downside ATR exhaustion (Rocket)
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if look_for_shorts and allow_conflict_shorts:
                # downside expansion still available
                # continuation flush from failed bullish reclaim
                # strong bearish sign moving towards ATR exhaustion
                #  we only need smt and rejection from IB18 lows
                #  basically retest of gap between ib8 and ib18

                # TODO: valid sweep is sweep of IB8 and retest of gap or retest of ib18 lows
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and not flush_triggered
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and not is_st_bullish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # opposite end of active range
                    candidate.initial_target_price = newyork_context.structure["range_low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            elif look_for_longs and allow_conflict_longs:

                # only allow reversal after:
                # downside ATR exhaustion
                # SMT divergence
                # failed downside continuation

                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # reversal objective back into failed migration equilibrium
                    candidate.initial_target_price = (
                        newyork_context.structure["mitigation_level"]
                    )
                    # if bearish atr exhausted final target = "DO" else "ATR"
                    final_target_text = "DO" if not is_bullish_atr_exhausted else "ATR"
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["low"]
                        candidate.final_target = "LIQUIDITY"
                    else:
                        candidate.final_target = final_target_text
                        candidate.final_target_price = market_context.session_open if final_target_text == "DO" else bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

            # after successful bullish reversal reclaim above open,
            # do not allow fresh shorts
            # bearish expansion already resolved

            # the below block is removed because the logic is very weak.
            # commenting now so i dont reintroduce it later
            # if look_for_shorts and candidate.ob_level > market_context.session_open:
            #     print("not allowing fresh shorts as bearish move completed and in bullish expansion")
            #     reversal_confirmation = False

        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bearish_value_flip":
            print("structure : bearish value flip")
            # strongest bullish failure structure
            # initial bearish migration completely failed
            # market migrated above prior value aggressively

            # core pings:
            # long continuation from mitigation (Rocket)
            # short only after upside ATR exhaustion (Flush)
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if look_for_longs and allow_conflict_longs:
                # upside expansion still available
                # continuation rocket from failed bearish reclaim
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and not rocket_triggered
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and not is_st_bearish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # opposite end of active range
                    candidate.initial_target_price = newyork_context.structure["range_high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

            elif look_for_shorts and allow_conflict_shorts:
                # only allow reversal after:
                # upside ATR exhaustion
                # SMT divergence
                # failed upside continuation
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # reversal objective back into failed migration equilibrium
                    candidate.initial_target_price = newyork_context.structure["mitigation_level"]
                    # candidate.final_target = "DO"
                    final_target_text = "DO" if not is_bullish_atr_exhausted else "ATR"
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["low"]
                        candidate.final_target = "LIQUIDITY"
                    else:
                        candidate.final_target = final_target_text
                        candidate.final_target_price = market_context.session_open if final_target_text == "DO" else bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            # after successful bearish reversal reclaim below open,
            # do not allow fresh longs
            # bullish expansion already resolved
            # the below block is removed because the logic is very weak.
            # commenting now so i dont reintroduce it later
            # if look_for_longs and candidate.ob_level < market_context.session_open:
            #     reversal_confirmation = False
        
        # ====================================
        # Decompression confirmations
        # ====================================
        # Set 1
        # ==================================== 
        # block completed - V4
        elif structure_name == "bullish_decompression" or structure_name == "bullish_mixed_decompression":
            print("structure : bullish decompression")

            # --------------------------------------------------
            # Bullish Decompression
            #
            # IB1 is above IB18
            # IB8 engulfs IB1
            #
            # IB8 direction does NOT determine the auction
            # direction. Weekly state determines the directional
            # permission.
            # --------------------------------------------------

            # --------------------------------------------------
            # Directional permissions
            #
            # Bullish / Neutral Bearish:
            #   - Longs allowed toward ATR exhaustion
            #   - Shorts blocked until ATR exhaustion
            #
            # Bearish / Neutral Bullish:
            #   - Bullish decompression is treated as a retracement
            #   - Shorts allowed
            #   - Longs disabled
            # --------------------------------------------------
            weekly_bias = weekly_context["bias"]
            
            # --------------------------------------------------
            # Weekly directional regime
            # --------------------------------------------------

            # structure movement with respect to weekly bias
            # upside movement from IB18 to ib1
            retracement_inside_bearish_bias = weekly_bias in (
                WeeklyBiasEnums.NEUTRAL_BULLISH,
                WeeklyBiasEnums.BEARISH,
            )
            
            allow_longs = True
            allow_shorts = True
            # if is_bullish_continuation:

            #     allow_longs = not is_atr_filter

            #     # ATR exhaustion currently unlocks shorts.
            #     #
            #     # PLACEHOLDER:
            #     # Later we will also allow shorts when the
            #     # Daily or 7H auction reaches its objective.
            #     #
            #     # Example future condition:
            #     # is_daily_or_7h_auction_complete = (
            #     #     daily_auction_complete
            #     #     or seven_hour_auction_complete
            #     # )

            #     allow_shorts = is_atr_filter

            # elif retracement_inside_bearish_bias:

            #     allow_longs = False
            #     allow_shorts = True

            # else:

            #     allow_longs = False
            #     allow_shorts = False

            # --------------------------------------------------
            # Core pings
            #
            # Long  -> ATR
            # Short -> DO
            # --------------------------------------------------
            print("allow_conflict_longs: ", allow_conflict_longs)
            print("rocket triggered: ", newyork_context.execution_state["rocket_triggered"])
            print("flush triggered: ", newyork_context.execution_state["flush_triggered"])

            if (
                look_for_longs
                and allow_conflict_longs
                and allow_longs
                and not newyork_context.execution_state["rocket_triggered"]
                and not newyork_context.execution_state["flush_triggered"]
            ):
                # --------------------------------------------------
                # Rocket expansion / bullish continuation
                # --------------------------------------------------
                if (

                    is_smt
                    and is_atr_filter
                    and is_rejection
                    and is_displacement
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["range_high"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price

                    newyork_context.execution_state["rocket_triggered"] = True

            elif (
                look_for_shorts
                
                # and allow_conflict_shorts
                # replace with is_atr_filter with auction completion
                # and (
                #     market_context.directional_exhaustion == "bullish" 
                #     or co_asset["market_context"].directional_exhaustion == "bullish"
                #     or htf_weekly_bias_enum == WeeklyBiasEnums.NEUTRAL_BULLISH
                # )
                and allow_shorts
                and not newyork_context.execution_state["flush_triggered"]
                # and not newyork_context.execution_state["rocket_triggered"]
                # REMOVING ALLOW_CONFLICT_LONGS AND ROCKET_TRIGGERED (not needed as at exhaustion reversal can happen
                # and rocket already triggered)
            ):
                print("looking for shorts")
                print("is_bullish_auc: ", is_bullish_auction_in_progress)
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_bullish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"

                    if retracement_inside_bearish_bias:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        candidate.initial_target_price = (
                            newyork_context.structure["range_low"]
                        )
                    elif is_atr_filter and not is_bullish_atr_exhausted:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        candidate.initial_target_price = (
                            newyork_context.structure["range_low"]
                        )

                    elif is_bullish_continuation and is_atr_filter:
                        # Short is a counter-directional trade
                        # after ATR exhaustion
                        candidate.final_target = "DO"
                        candidate.final_target_price = (
                            market_context.session_open
                        )
                        candidate.initial_target_price = (
                            newyork_context.structure["mitigation_level"]
                        )

                    newyork_context.execution_state["flush_triggered"] = True
                
            else:
                print("no filters found")

        # block completed - V4, including weekly bias terminology
        elif structure_name == "bearish_decompression" or structure_name == "bearish_mixed_decompression":
            print("structure : bearish decompression")

            # --------------------------------------------------
            # Bearish Decompression
            #
            # IB1 is below IB18
            # IB8 engulfs IB1
            #
            # IB8 direction does NOT determine the auction
            # direction. Weekly state determines the directional
            # permission.
            # --------------------------------------------------

            weekly_bias = weekly_context["bias"]

            # --------------------------------------------------
            # Weekly directional regime
            # --------------------------------------------------

            retracement_inside_bullish_bias = weekly_bias in (
                WeeklyBiasEnums.NEUTRAL_BEARISH,
                WeeklyBiasEnums.BULLISH,
            )

            # --------------------------------------------------
            # Directional permissions
            #
            # Bearish / Neutral Bullish:
            #   - Shorts allowed toward ATR exhaustion
            #   - Longs blocked until ATR exhaustion
            #
            # Neutral Bearish / Bullish:
            #   - Bearish decompression is treated as a retracement
            #   - Longs allowed
            #   - Shorts disabled
            # --------------------------------------------------
            allow_longs = True
            allow_shorts = True
            # if is_bearish_continuation:

            #     allow_shorts = not is_atr_filter

            #     # ATR exhaustion currently unlocks longs.
            #     #
            #     # PLACEHOLDER:
            #     # Later we will also allow longs when the
            #     # Daily or 7H auction reaches its objective.
            #     #
            #     # Example future condition:
            #     # is_daily_or_7h_auction_complete = (
            #     #     daily_auction_complete
            #     #     or seven_hour_auction_complete
            #     # )

            #     allow_longs = is_atr_filter

            # elif retracement_inside_bullish_bias:

            #     allow_shorts = False
            #     allow_longs = True

            # else:

            #     allow_shorts = False
            #     allow_longs = False

            # --------------------------------------------------
            # Core pings
            #
            # Short -> ATR
            # Long  -> DO
            # --------------------------------------------------

            if (
                look_for_shorts 
                and allow_conflict_shorts 
                and allow_shorts
                and not newyork_context.execution_state["rocket_triggered"]
                and not newyork_context.execution_state["flush_triggered"]
            ): 
                # --------------------------------------------------
                # Flush expansion / bearish continuation
                # --------------------------------------------------
                if (
                    is_smt
                    and is_atr_filter
                    and is_rejection
                    and is_displacement
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["range_low"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            elif (
                look_for_longs 
                and allow_longs
                and not newyork_context.execution_state["rocket_triggered"]
            ):

                if (                  
                    is_smt
                    and is_atr_filter
                    and is_rejection
                    and is_displacement
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    
                    if retracement_inside_bullish_bias:
                        # Long is a retracement trade
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        candidate.initial_target_price = newyork_context.structure["range_high"]
                        
                    elif is_atr_filter and not is_bearish_atr_exhausted:
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        candidate.initial_target_price = newyork_context.structure["range_high"]
                        
                    elif is_bearish_continuation and is_atr_filter:
                        # Long is a counter-directional trade after ATR exhaustion
                        candidate.final_target = "DO"
                        candidate.final_target_price = market_context.session_open
                        candidate.initial_target_price = (
                            newyork_context.structure["mitigation_level"]
                        )
                    newyork_context.execution_state["rocket_triggered"] = True


        # ====================================
        # Set 2 Decompression Structures
        # ==================================== 
        # block completed - V4, including weekly bias terminology
        elif structure_name == "bullish_macro_decompression":
            print("structure : bullish macro decompression")
            
            # ---------------------------------------------------------
            # Determine macro decompression scenario
            #
            # Scenario 1:
            # Price is migrating from IB1 toward / through IB18.
            #
            # Scenario 2:
            # Price returned to IB18 and consolidated between
            # 6:00 AM and 8:00 AM before the early expansion.
            # ---------------------------------------------------------
            
            candles_6_to_730 = newyork_context.candles_30m_6to730

            ib18_overlap = any(
                candle.low <= newyork_context.ib_18["high"]
                and candle.high >= newyork_context.ib_18["low"]
                for candle in candles_6_to_730
            )
            if ib18_overlap:
                macro_scenario = "consolidation"
                print(
                    "bullish macro decompression: "
                    "Scenario 2 - consolidation at IB18"
                )
            else:
                macro_scenario = "migration"
                print(
                    "bullish macro decompression: "
                    "Scenario 1 - migration from IB1"
                )
            # ---------------------------------------------------------
            # Directional permissions
            # ---------------------------------------------------------

            allow_longs = True
            allow_shorts = True
            if market_context.no_bearish_expansion_below_open:
                allow_shorts = False

            if macro_scenario == "migration":
                # ---------------------------------------------------------
                # Scenario 1:
                # Price is migrating from the IB1 manipulation toward /
                # through IB18.
                # if weekly bias is bullish, IB1 to IB18 can be retraacement in bullish trend
                # Weekly bias determines the allowed direction.
                # ---------------------------------------------------------
                # Migration is downward from IB1 toward IB18.
                migration_direction = "bearish"

                # Rule 2: Allow shorts when weekly direction agrees
                # with the downward migration.
                # if the move from ib1 to ib18 is migrating, then its only retracement
                # when weekly bias is bullish
                if htf_weekly_bias_enum in (
                    WeeklyBiasEnums.BEARISH,
                    WeeklyBiasEnums.NEUTRAL_BULLISH,
                ):
                    allow_shorts = True
                    allow_longs = False

                elif htf_weekly_bias_enum in (
                    WeeklyBiasEnums.BULLISH,
                    WeeklyBiasEnums.NEUTRAL_BEARISH
                ):
                    allow_shorts = False
                    allow_longs = True
                

            elif macro_scenario == "consolidation":

                # ---------------------------------------------------------
                # Scenario 2:
                # Price returned to IB18 and consolidated between
                # 6:00 AM and 8:00 AM.
                #
                # IB8 represents transition into early expansion.
                # Price can expand in either direction.
                # Weekly bias determines whether the resulting trade
                # is continuation or counter-bias.
                # ---------------------------------------------------------
                allow_longs = True
                allow_shorts = True

            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if (
                look_for_longs 
                and allow_conflict_longs 
                and allow_longs
                and not rocket_triggered
                and not flush_triggered
            ):
                if is_smt and is_rejection and is_displacement:
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = market_context.session_high
                    
                    if macro_scenario == "migration":
                        # Migration already has direction from weekly bias.
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True

                    elif macro_scenario == "consolidation":

                        # if weekly_bias in ("bullish", "bearish_neutral"):
                        if is_bullish_continuation:
                            # Bullish expansion agrees with weekly bias
                            candidate.final_target = "ATR"
                            candidate.final_target_price = bullish_atr_target_price
                            newyork_context.execution_state["rocket_triggered"] = True

                        elif is_bearish_continuation:
                            # Bullish expansion is counter to weekly bias
                            candidate.final_target = "LIQUIDITY"
                            # candidate.final_target_price = weekly_context["weekly_open"]                     

            elif (
                look_for_shorts 
                and allow_conflict_shorts
                and allow_shorts
                and not flush_triggered
                and not rocket_triggered
            ):
                if is_smt and is_rejection and is_displacement:
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = market_context.session_low
                    
                    if macro_scenario == "migration":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True

                    elif macro_scenario == "consolidation":

                        if is_bearish_continuation:
                            # Bearish expansion agrees with weekly bias
                            candidate.final_target = "ATR"
                            candidate.final_target_price = bearish_atr_target_price
                            newyork_context.execution_state["flush_triggered"] = True

                        # elif weekly_bias in ("bullish", "bearish_neutral"):
                        elif is_bullish_continuation:
                            # Bearish expansion is counter to weekly bias
                            candidate.final_target = "LIQUIDITY"
                            # candidate.final_target_price = weekly_context["weekly_open"]
        
        # block completed - V4, including weekly bias terminology
        elif structure_name == "bearish_macro_decompression":
            print("structure : bearish macro decompression")

            candles_6_to_8 = newyork_context.candles_30m_6to730

            ib18_overlap = any(
                candle.low <= newyork_context.ib_18["high"]
                and candle.high >= newyork_context.ib_18["low"]
                for candle in candles_6_to_8
            )

            if ib18_overlap:
                macro_scenario = "consolidation"
                print(
                    "bearish macro decompression: "
                    "Scenario 2 - consolidation at IB18"
                )
            else:
                macro_scenario = "migration"
                print(
                    "bearish macro decompression: "
                    "Scenario 1 - migration from IB1"
                )

            allow_longs = True
            allow_shorts = True
            if market_context.no_bullish_expansion_above_open:
                allow_longs = False

            if macro_scenario == "migration":

                # if is_bullish_continuation:
                #     allow_longs = True
                #     allow_shorts = False

                # elif is_bearish_continuation:
                #     allow_longs = False
                #     allow_shorts = True
                migration_direction = "bullish"
                # Rule 2: Allow longs when weekly direction agrees
                # with the migration direction.
                # if the move from ib1 to ib18 is migrating, then its only retracement
                # when weekly bias is bearish
                if htf_weekly_bias_enum in (
                    WeeklyBiasEnums.BEARISH,
                    WeeklyBiasEnums.NEUTRAL_BULLISH,
                ):
                    allow_shorts = True
                    allow_longs = False

                elif htf_weekly_bias_enum in (
                    WeeklyBiasEnums.BULLISH,
                    WeeklyBiasEnums.NEUTRAL_BEARISH
                ):
                    allow_shorts = False
                    allow_longs = True
                

            elif macro_scenario == "consolidation":

                allow_longs = True
                allow_shorts = True

            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]

            # ---------------------------------------------------------
            # ROCKET
            # ---------------------------------------------------------

            if (
                look_for_longs
                and allow_conflict_longs
                and allow_longs
                and not rocket_triggered
                and not flush_triggered
            ):
                if is_smt and is_rejection and is_displacement:

                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = market_context.session_high
                    
                    if macro_scenario == "migration":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True

                    elif macro_scenario == "consolidation":

                        if is_bullish_continuation:

                            candidate.final_target = "ATR"
                            candidate.final_target_price = bullish_atr_target_price
                            newyork_context.execution_state["rocket_triggered"] = True

                        elif is_bearish_continuation:

                            candidate.final_target = "LIQUIDITY"
                            # candidate.final_target_price = weekly_context["weekly_open"]

            # ---------------------------------------------------------
            # FLUSH
            # ---------------------------------------------------------

            elif (
                look_for_shorts
                and allow_conflict_shorts
                and allow_shorts
                and not flush_triggered
                and not rocket_triggered
            ):
                if is_smt and is_rejection and is_displacement:

                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = market_context.session_low

                    if macro_scenario == "migration":

                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True

                    elif macro_scenario == "consolidation":

                        if is_bearish_continuation:

                            candidate.final_target = "ATR"
                            candidate.final_target_price = bearish_atr_target_price
                            newyork_context.execution_state["flush_triggered"] = True

                        elif is_bullish_continuation:

                            candidate.final_target = "LIQUIDITY"
                            # candidate.final_target_price = weekly_context["weekly_open"]
        
        # block completed - V4, including weekly bias terminology
        elif structure_name == "bullish_mixed_macro_decompression":
            # ---------------------------------------------------------
            # BULLISH MACRO DECOMPRESSION — LONG / ROCKET
            # ---------------------------------------------------------

            if (
                look_for_longs
                and allow_conflict_longs
                and not rocket_triggered
                and not flush_triggered
            ):
                if (
                    newyork_context.structure["ib_direction_8"] == "bullish"
                    and newyork_context.structure["is_ib_strong_body"]
                    and newyork_context.structure["ib_body_range"] > 0.5
                    and is_smt
                    and is_rejection
                    and is_displacement
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = market_context.session_high

                    if is_bullish_continuation:
                        # IB8 direction agrees with weekly bias
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True

                    elif is_bearish_continuation:
                        # IB8 direction is counter to weekly bias
                        candidate.final_target = "LIQUIDITY"
                        # candidate.final_target_price = weekly_context["weekly_open"]
            # ---------------------------------------------------------
            # BULLISH MACRO DECOMPRESSION — SHORT / FLUSH
            # ---------------------------------------------------------

            elif (
                look_for_shorts
                and allow_conflict_shorts
                and not flush_triggered
                and not rocket_triggered
            ):
                if (
                    newyork_context.structure["ib_direction_8"] == "bearish"
                    and newyork_context.structure["is_ib_strong_body"]
                    and newyork_context.structure["ib_body_range"] > 0.5
                    and is_smt
                    and is_rejection
                    and is_displacement
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = market_context.session_low

                    if is_bearish_continuation:
                        # IB8 direction agrees with weekly bias
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True

                    elif is_bullish_continuation:
                        # IB8 direction is counter to weekly bias
                        candidate.final_target = "LIQUIDITY"
                        # candidate.final_target_price = weekly_context["weekly_open"]
        
        # block completed - V4, including weekly bias terminology
        elif structure_name == "bearish_mixed_macro_decompression":
            # ---------------------------------------------------------
            # BEARISH MACRO DECOMPRESSION — SHORT / FLUSH
            # ---------------------------------------------------------

            if (
                look_for_shorts
                and allow_conflict_shorts
                and not flush_triggered
                and not rocket_triggered
            ):
                if (
                    newyork_context.structure["ib_direction_8"] == "bearish"
                    and newyork_context.structure["is_ib_strong_body"]
                    and newyork_context.structure["ib_body_range"] > 0.5
                    and is_smt
                    and is_rejection
                    and is_displacement
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = market_context.session_low

                    if is_bearish_continuation:
                        # IB8 direction agrees with weekly bias
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True

                    elif is_bullish_continuation:
                        # IB8 direction is counter to weekly bias
                        candidate.final_target = "LIQUIDITY"
                        # candidate.final_target_price = weekly_context["weekly_open"]

            # ---------------------------------------------------------
            # BEARISH MACRO DECOMPRESSION — LONG / ROCKET
            # ---------------------------------------------------------

            elif (
                look_for_longs
                and allow_conflict_longs
                and not rocket_triggered
                and not flush_triggered
            ):
                if (
                    newyork_context.structure["ib_direction_8"] == "bullish"
                    and newyork_context.structure["is_ib_strong_body"]
                    and newyork_context.structure["ib_body_range"] > 0.5
                    and is_smt
                    and is_rejection
                    and is_displacement
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = market_context.session_high

                    if is_bullish_continuation:
                        # IB8 direction agrees with weekly bias
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True

                    elif is_bearish_continuation:
                        # IB8 direction is counter to weekly bias
                        candidate.final_target = "LIQUIDITY"
                        # candidate.final_target_price = weekly_context["weekly_open"]

        # ====================================
        # Set 3 Decompression Structures
        # ====================================
        
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bullish_early_decompression":
            print("structure : bullish early decompression")
            # similar to bullish_early_compression
            # market phase is in expansion phase after decompression in early london
            # core pings:
                # long from mitigation level to ATR
                # short at atr exhaustion to DO
            # flow same as staircase_gap_bullish
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if look_for_longs and allow_conflict_longs:
                # primary continuation setup
                # expect mitigation into latest migration gap
                if (
                    # not is_atr_filter
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (is_bullish_auction_in_progress or next_anticipated_auction_direction != AuctionDirection.BEARISH)
                    # and candidate.ob_level >
                    #     newyork_context.structure["mitigation_level"] and candidate.ob_level < newyork_context.structure["range_high"]
                    and not rocket_triggered
                    and not is_st_bearish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # continuation target
                    candidate.initial_target_price = newyork_context.structure["range_high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

            elif look_for_shorts and allow_conflict_shorts:

                # only allow shorts after:
                # upside ATR exhaustion or retraacement exhaustion or auction complete
                # SMT divergence
                # failed bullish migration = atr exhaustion + 30m OB
                # we dont need OB level to be below mitigation level -  too late
                
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.ib_8["low"]
                    candidate.final_target = "DO"
                    candidate.final_target_price = market_context.session_open
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["high"]
                        candidate.final_target = "MINI"
                        candidate.final_target_price = None
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bearish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.structure["compression_ce"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.structure["compression_ce"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
            
        
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bearish_early_decompression":
            print("structure : bearish early decompression")
            # similar to bearish_early_compression
            # market phase is in decompresion, expansion phase
            # core pings:
                # short from mitigation level to ATR
                # long at atr exhaustion to DO
            # flow is same as staircase_gap_bearish
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if look_for_shorts and allow_conflict_shorts:
                # primary continuation setup
                # expect mitigation into latest migration gap
                if (
                    # not is_atr_filter
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (is_bearish_auction_in_progress or next_anticipated_auction_direction != AuctionDirection.BULLISH)
                    and not flush_triggered
                    and not is_st_bullish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # continuation target
                    candidate.initial_target_price = newyork_context.structure["range_low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            elif look_for_longs and allow_conflict_longs:

                # only allow longs after:
                # upside ATR exhaustion or retraacement exhaustion or auction complete
                # SMT divergence
                # failed bearish migration = atr exhaustion + 30m OB
                
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    
                    candidate.initial_target_price = newyork_context.ib_8["high"]
                    candidate.final_target = "DO"
                    candidate.final_target_price = market_context.session_open
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["low"]
                        candidate.final_target = "MINI"
                        candidate.final_target_price = None
                    newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bullish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.structure["compression_ce"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.structure["compression_ce"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
            
                    
        elif structure_name == "mixed_early_decompression":
            print("structure : mixed early decompression")
            # this structure is showing a weak compression by end of 8am IB

        
        # ====================================
        # COMPRESSION STRUCTURES
        # ====================================
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bullish_early_compression":
            print("structure : bullish early compression")
            # market phase is in compresion follwed by expansion phase
            # core pings:
                # long from mitigation level to ATR
                # short at atr exhaustion to migration equilibrium and DO 
            # flow same as staircase_gap_bullish
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if look_for_longs and allow_conflict_longs:
                # primary continuation setup
                # expect mitigation into latest migration gap
                if (
                    # not is_atr_filter
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (is_bullish_auction_in_progress or next_anticipated_auction_direction != AuctionDirection.BEARISH)
                    # and candidate.ob_level >
                    #     newyork_context.structure["mitigation_level"] and candidate.ob_level < newyork_context.structure["range_high"]
                    and not rocket_triggered
                    and not is_st_bearish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    # continuation target
                    candidate.initial_target_price = newyork_context.structure["range_high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

            elif look_for_shorts and allow_conflict_shorts:

                # only allow shorts after:
                # upside ATR exhaustion or retraacement exhaustion or auction complete
                # SMT divergence
                # failed bullish migration = atr exhaustion + 30m OB
                # we dont need OB level to be below mitigation level -  too late
                
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    
                    candidate.initial_target_price = newyork_context.ib_8["low"]
                    candidate.final_target = "DO"
                    candidate.final_target_price = market_context.session_open
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["high"]
                        candidate.final_target = "MINI"
                        candidate.final_target_price = None
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bearish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.structure["compression_ce"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BULLISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bullish_auction_in_progress
                    and not flush_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.structure["compression_ce"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
        
        # block completed - VX Auction Engine + Retracement Exhaustion
        elif structure_name == "bearish_early_compression":
            print("structure : bearish early compression")
            # market phase is in compresion, expansion phase
            # core pings:
                # short from mitigation level to ATR
                # long at atr exhaustion to DO
            # flow is same as staircase_gap_bearish
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if look_for_shorts and allow_conflict_shorts:
                # primary continuation setup
                # expect mitigation into latest migration gap
                if (
                    # not is_atr_filter
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (is_bearish_auction_in_progress or next_anticipated_auction_direction != AuctionDirection.BULLISH)
                    and not flush_triggered
                    and not is_st_bullish_auction_in_progress
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    # continuation target
                    candidate.initial_target_price = newyork_context.structure["range_low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            elif look_for_longs and allow_conflict_longs:

                # only allow longs after:
                # upside ATR exhaustion or retraacement exhaustion or auction complete
                # SMT divergence
                # failed bearish migration = atr exhaustion + 30m OB
                
                if (
                    is_atr_filter
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    
                    candidate.initial_target_price = newyork_context.ib_8["high"]
                    candidate.final_target = "DO"
                    candidate.final_target_price = market_context.session_open
                    if is_atr_overextended:
                        candidate.initial_target_price = newyork_context.ib_8["low"]
                        candidate.final_target = "MINI"
                        candidate.final_target_price = None
                    newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_retracement_exhausted
                    and is_bullish_continuation
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.structure["compression_ce"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_auction_complete
                    and next_anticipated_auction_direction != AuctionDirection.BEARISH
                    and is_smt
                    and is_rejection
                    and is_displacement
                    and not is_st_bearish_auction_in_progress
                    and not rocket_triggered
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.structure["compression_ce"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
        elif structure_name == "dual_inside_compression":
            print("structure : dual side compression")
        elif structure_name == "centered_compression":
            print("structure : centered compression")
            

        # ====================================
        # sandwich confirmations
            # Most directional
            # ↓
            # sandwich_gap_bullish

            # sandwich_partial_overlap_bullish (acceptance)

            # sandwich_partial_overlap_bullish (rebalance)

            # sandwich_overlap_bullish

            # sandwich_bullish
            # ↑
            # Most balanced
        # ==================================== 
        # block completed - V3
        elif structure_name == "sandwich_gap_bullish":
            print("structure : sandwich gap bullish")
    
            # strongest bullish sandwich compression
            # compression inside bullish repricing territory and not inside old value
            # expect choppy price action at ny open, more than staircase structures
            # structure:
            # IB1 migrated above IB18
            # IB8 compressed cleanly inside the gap
            #
            # no overlap between:
            # - IB18 and IB8
            # - IB8 and IB1
            #
            # this is:
            # elevated compression inside accepted bullish migration

            # active liquidity battlefield:
            # IB8 compression range inside migration gap

            # core behavior:
            # - sweep of compression lows -> Rocket
            # - sweep of compression highs -> Flush
            #  Scenario A: Most common
                #  Compression Low Sweep
                #  ↓
                #  Rocket
            #  Scenario B: Next  common
                #  Compression High Sweep
                #  ↓
                #  Compression Low Sweep
                #  ↓
                #  Rocket
            #  Scenario C: 3rd most common
                #  Compression High Sweep
                #  ↓
                #  Compression Lows (Mini Flush)
            # Least :
                # Compression High Sweep
                # Flush to ATR

            # liquidity resolution matters more than retracement depth

            # ATR determines:
            # whether continuation expansion still feasible
            print("allow conflict longs: ", allow_conflict_longs)
            print("allow conflict shorts: ", allow_conflict_shorts)
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            if not liquidity_levels["cr8am_high"]["swept"] and not liquidity_levels["cr8am_low"]["swept"]:
                # no trades inside compression, there could be a setup towards one end of compression but price can also chop here.
                if look_for_longs and allow_conflict_longs:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Rocket"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_high"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False

                elif look_for_shorts and allow_conflict_shorts:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Flush"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_low"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False
                
            elif look_for_longs and allow_conflict_longs:
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_low"]["swept"]
                    and not newyork_context.structure["compression_state"]["compression_resolved"]
                    # ideally co_asset ready for rocket. coasset reached mtl
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket" if htf_weekly_bias == "bullish" else "Mini Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    if candidate.ping_type == "Rocket":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                    else:
                        candidate.final_target = "MINI"
                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and newyork_context.structure["compression_state"]["compression_resolved"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == "low" or is_bullish_continuation)
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

            elif look_for_shorts and allow_conflict_shorts:
                # for bullish structure shorts only at atr exhaustion of ES or NQ

                # Flush:
                # sweep of compression highs
                # rejection from upper equilibrium
                #
                # because equilibrium rebuilt continuously,
                # downside rebalance becomes highly viable
                print("mini flush compression")
                print("ny structure: ", newyork_context.structure)
                print("is_smt: ", is_smt)
                print("liquidity_levels['cr8am_low']['swept']: ", liquidity_levels["cr8am_low"]["swept"])
                print("co_asset['liquidity_levels']['cr8am_low']['swept']: ", co_asset["liquidity_levels"]["cr8am_low"]["swept"])
                
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_high"]["swept"]
                    and not liquidity_levels["cr8am_low"]["swept"]
                    # or not newyork_context.structure["compression_state"]["compression_resolved"]
                    # and not co_asset["liquidity_levels"]["cr8am_low"]["swept"]
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush" if htf_weekly_bias == "bearish" else "Mini Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    if candidate.ping_type == "Flush":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                    else:
                        candidate.final_target = "MINI"

                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (
                        # liquidity_levels["cr8am_high"]["swept"] or co_asset["liquidity_levels"]["cr8am_high"]["swept"])
                        # we are already inside SMT, so we need to know if co_asset is flush ready
                        # co_asset at mtl or atr exhaustion
                        liquidity_levels["cr8am_high"]["swept"])
                    and liquidity_levels["cr8am_low"]["swept"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == 'high' or is_bearish_continuation)
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            # if look_for_longs and allow_conflict_longs:

            #     # Rocket:
            #     # sweep of compression lows
            #     # failed downside acceptance
            #     #
            #     # ideal continuation setup
            #     # because bullish migration already accepted
            #     # TODO: valid sweep and rejection of compression lows

            #     if (
            #         is_smt
            #         and is_rejection
            #     ):

            #         reversal_confirmation = True
            #         candidate.ping_type = "Rocket"
            #         # opposite side of compression
            #         candidate.initial_target_price = newyork_context.structure["compression_high"]
                    
            #         # if ATR still available:
            #         # continuation expansion possible
            #         candidate.final_target = "ATR"

            # elif look_for_shorts and allow_conflict_shorts:

            #     # Flush:
            #     # sweep of compression highs
            #     # rejection from elevated migration equilibrium

            #     # if sweep of compression high and compression low already swept, skip short
            #     # else target compression low -> mini flush

            #     if (
            #         is_smt
            #         and is_rejection
            #         and not liquidity_levels["cr8am_low"]["swept"]
            #         and not co_asset["liquidity_levels"]["cr8am_low"]["swept"]
            #     ):
            #         reversal_confirmation = True
            #         candidate.ping_type = "Mini Flush"

            #         # opposite side of compression
            #         candidate.initial_target_price = newyork_context.structure["compression_low"]

            #         # if upside ATR exhausted:
            #         # downside likely terminates
            #         # at lower compression boundary
            #         #
            #         # otherwise:
            #         # full downside expansion possible
            #         # close trade at compression lows as there will be sharp rejection from compression lows
            #         candidate.final_target = "MINI"
        # block completed - V3
        elif structure_name == "sandwich_gap_bearish":
            print("structure : sandwich gap bearish")
    
            # strongest bearish sandwich compression
            # compression inside bearish repricing territory and not inside old value
            # expect choppy price action at ny open, more than staircase structures
            #
            # structure:
            # IB1 migrated below IB18
            # IB8 compressed cleanly inside the gap
            #
            # no overlap between:
            # - IB18 and IB8
            # - IB8 and IB1
            #
            # this is:
            # elevated compression inside accepted bearish migration

            # active liquidity battlefield:
            # IB8 compression range inside migration gap

            # core behavior:
            # - sweep of compression highs -> Flush
            # - sweep of compression lows -> Rocket
            #
            # liquidity resolution matters more than retracement depth

            # ATR determines:
            # whether continuation expansion still feasible
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]

            # ATR determines:
            # whether continuation expansion still feasible
            if not liquidity_levels["cr8am_high"]["swept"] and not liquidity_levels["cr8am_low"]["swept"]:
                # no trades inside compression, there could be a setup towards one end of compression but price can also chop here.
                if look_for_longs and allow_conflict_longs:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Rocket"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_high"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False

                elif look_for_shorts and allow_conflict_shorts:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Flush"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_low"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False
                
            
            elif look_for_shorts and allow_conflict_shorts:

                # Flush:
                # sweep of compression highs
                # failed upside acceptance
                #
                # continuation toward:
                # - IB1 lows
                # - migration lows
                # - external liquidity
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_high"]["swept"]
                    and not newyork_context.structure["compression_state"]["compression_resolved"]
                    # ideally co_asset ready for rocket. coasset reached mtl
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush" if htf_weekly_bias == "bearish" else "Mini Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    if candidate.ping_type == "Flush":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                    else:
                        candidate.final_target = "MINI"
                
                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and newyork_context.structure["compression_state"]["compression_resolved"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == "high" or is_bearish_continuation)
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            elif look_for_longs and allow_conflict_longs:

                # Rocket:
                # sweep of compression lows
                # rejection from lower equilibrium
                #
                # because equilibrium rebuilt continuously,
                # upside rebalance becomes highly viable
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_low"]["swept"]
                    and not liquidity_levels["cr8am_high"]["swept"]
                    # or not newyork_context.structure["compression_state"]["compression_resolved"]
                    # and not co_asset["liquidity_levels"]["cr8am_low"]["swept"]
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket" if htf_weekly_bias == "bullish" else "Mini Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    if candidate.ping_type == "Rocket":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                    else:
                        candidate.final_target = "MINI"

                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (
                        # liquidity_levels["cr8am_high"]["swept"] or co_asset["liquidity_levels"]["cr8am_high"]["swept"])
                        # we are already inside SMT, so we need to know if co_asset is flush ready
                        # co_asset at mtl or atr exhaustion
                        liquidity_levels["cr8am_low"]["swept"])
                    and liquidity_levels["cr8am_high"]["swept"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == 'low' or is_bullish_continuation)
                ):

                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

            
        # block completed - V4 - HTF for neutral structure
        elif structure_name == "sandwich_partial_overlap_bullish":
            print("structure : sandwich partial overlap bullish")
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            
            if newyork_context.structure["is_acceptance"]:
                print("acceptance block")
                # acceptance block
                # bullish migration accepted first
                # value acceptance / inventory balancing
                # compared to Sandwich Gap Bullish, market has already accepted higher values
                # so sweep of lows -> rocket will be preferred expectation
                
                # IB8 partially overlaps with IB1
                # while still remaining above IB18
                #
                # this is:
                # accepted bullish sandwich compression
                #
                # unlike sandwich_gap_bullish:
                # compression is now partially integrating
                # into the upper migration range

                # active liquidity battlefield:
                # IB8 compression range
                #
                # active migration equilibrium:
                # overlap between IB8 and IB1

                # core behavior:
                # - sweep of compression lows -> Rocket
                # - sweep of compression highs + atr axhaustion -> Flush
                #
                # liquidity resolution matters more than retracement depth

                # ATR determines:
                # whether continuation expansion still feasible

                # possible scenarious:
                # Most likely:
                #     sweep lows first
                #     → Rocket

                # Second most likely:
                #     sweep highs
                #     → sweep lows
                #     → Rocket

                # Less likely:
                #     sweep highs
                #     → immediate bullish continuation

                # Least likely:
                #     sweep highs
                #     → bearish expansion
                if look_for_longs and allow_conflict_longs:
                    print("inside longs")

                    # Rocket:
                    # sweep of compression lows
                    # failed downside acceptance
                    #
                    # bullish migration already accepted
                    # overlap acts as continuation equilibrium
                    print("is_smt: ", is_smt)
                    print("is_rejection: ", is_rejection)
                    print("is_displacement: ", is_displacement)
                    
                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and liquidity_levels["cr8am_low"]["swept"]
                        and candidate.ob_level > newyork_context.structure["mitigation_level"]
                        and not rocket_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        # opposite side of compression
                        candidate.initial_target_price = newyork_context.structure["compression_high"]

                        # bullish expansion is preferred expectation, so ATR
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True

                elif look_for_shorts and allow_conflict_shorts:

                    # Flush:
                    # sweep of compression highs
                    # rejection from upper migration equilibrium
                    #
                    # because overlap now exists,
                    # downside mitigation/rebalance becomes easier
                    # than pure sandwich gap structures

                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and liquidity_levels["cr8am_high"]["swept"]
                        # and not liquidity_levels["cr8am_low"]["swept"]
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush" if htf_weekly_bias == "bearish" else "Mini Flush"
                        # opposite side of compression
                        candidate.initial_target_price = newyork_context.structure["compression_low"]

                        # final target is compression low
                        if candidate.ping_type == "Flush":
                            candidate.final_target = "ATR"
                            candidate.final_target_price = bearish_atr_target_price
                            newyork_context.execution_state["rocket_triggered"] = True
                        else:
                            candidate.final_target = "MINI"
                    elif (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not flush_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Flush" if is_atr_overextended else "Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        candidate.final_target = "MINI" if is_atr_overextended else "DO"
                        if candidate.ping_type == "Flush":
                            newyork_context.execution_state["flush_triggered"] = True
                        if candidate.final_target == "DO":
                            candidate.final_target_price = market_context.session_open



            # rebalance block
            # compared to acceptance, both sides likely get cleaned in rebalance structure
            if newyork_context.structure["is_rebalance"]:

                print("structure : sandwich_partial_overlap_bullish with rebalance")

                # initial bullish migration occurred
                # but IB8 rebalanced downward into IB18
                #
                # active rebalance compression structure
                #
                # bullish separation weakened
                # equilibrium shifted lower

                # active compression range:
                # IB8 high ↔ IB18 low

                # core behavior:
                # - Rocket from compression lows
                # - Flush from compression highs

                # liquidity resolution matters more than retracement depth

                # scenarios
                # 1.
                    #  high sweep
                    # ↓
                    # low sweep
                    # ↓
                    # Rocket
                # 2. 
                    # low sweep
                    # ↓
                    # Rocket
                # 3. 
                    # high sweep
                    # ↓
                    # Flush
                    # ↓
                    # compression lows
                # 4. TODO: implement Flush if needed based on HTF
                    # high sweep
                    # ↓
                    # bearish expansion
                print("look for longs: ", look_for_longs)
                print("allow conflict longs: ", allow_conflict_longs)
                print("look for shorts: ", look_for_shorts)
                print("allow conflict shorts: ", allow_conflict_shorts)

                if look_for_longs and allow_conflict_longs:

                    # Rocket:
                    # sweep of compression lows
                    # failed downside acceptance
                    # scenario 1: second sweep lows and rocket
                    print("is_smt: ", is_smt)
                    print("is_rejection: ", is_rejection)
                    print("compression resolved: ", newyork_context.structure["compression_state"]["compression_resolved"])
                    print("second sweep is low: ", newyork_context.structure["compression_state"]["second_sweep"] == "low")
                    print("rocket triggered: ", rocket_triggered)
                    print("is_atr_filter: ", is_atr_filter)
                    
                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and newyork_context.structure["compression_state"]["compression_resolved"]
                        and (newyork_context.structure["compression_state"]["second_sweep"] == "low" or is_bullish_continuation)
                        and not rocket_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                    elif (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and liquidity_levels["cr8am_low"]["swept"]
                        and not rocket_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        # primary expansion candidate, final target is ATR
                        candidate.final_target = "RH"
                        candidate.final_target_price = newyork_context.structure["range_high"]
                        newyork_context.execution_state["rocket_triggered"] = True
                    elif (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not rocket_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Rocket" if is_atr_overextended else "Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        candidate.final_target = "MINI" if is_atr_overextended else "MITL"
                        candidate.final_target_price = newyork_context.structure["mitigation_level"]


                elif look_for_shorts and allow_conflict_shorts:

                    # Flush:
                    # sweep of compression highs
                    # rejection from migration imbalance
                    print("is_smt: ", is_smt)
                    print("is_rejection: ", is_rejection)
                    print("compression resolved: ", newyork_context.structure["compression_state"]["compression_resolved"])
                    print("second sweep is high: ", newyork_context.structure["compression_state"]["second_sweep"] == "high")
                    print("ob < mitl level: ", candidate.ob_level < newyork_context.structure["mitigation_level"])
                    print("rocket triggered: ", rocket_triggered)
                    print("is_atr_filter: ", is_atr_filter)

                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and liquidity_levels["cr8am_high"]["swept"]
                        and not liquidity_levels["cr8am_low"]["swept"]
                        and candidate.ob_level < newyork_context.structure["mitigation_level"]
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush" if htf_weekly_bias == "bearish" else "Mini Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        candidate.final_target = "ATR" if candidate.ping_type == "Flush" else "MINI"
                        if candidate.ping_type == "Flush":
                            candidate.final_target = "ATR"
                            candidate.final_target_price = bearish_atr_target_price
                            newyork_context.execution_state["flush_triggered"] = True
                        else:
                            candidate.final_target = "MINI"
                    elif (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and liquidity_levels["cr8am_high"]["swept"]
                        and liquidity_levels["cr8am_low"]["swept"]
                        and (newyork_context.structure["compression_state"]["second_sweep"] == "high" or is_bearish_continuation)
                        # since rocket is a high probability, make sure rocket hasnt triggered
                        and not rocket_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True

        # block completed - V4 - HTF for neutral structure
        elif structure_name == "sandwich_partial_overlap_bearish":
            print("structure : sandwich partial overlap bearish")
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            # acceptance block
            if newyork_context.structure["is_acceptance"]:
                print("structure : sandwich_partial_overlap_bearish with acceptance")

                # bearish migration accepted first
                #
                # IB8 partially overlaps with IB1
                # while still remaining below IB18
                #
                # this is:
                # accepted bearish sandwich compression
                #
                # unlike sandwich_gap_bearish:
                # compression is now partially integrating
                # into the lower migration range

                # active liquidity battlefield:
                # IB1 ↔ IB8 overlap compression
                #
                # active compression range:
                # IB8 high ↔ IB1 low

                # active migration equilibrium:
                # overlap between IB8 and IB1

                # core behavior:
                # - sweep of compression highs -> Flush
                # - sweep of compression lows -> Rocket
                #
                # liquidity resolution matters more than retracement depth

                # ATR determines:
                # whether continuation expansion still feasible
                rocket_triggered = newyork_context.execution_state["rocket_triggered"]
                flush_triggered = newyork_context.execution_state["flush_triggered"]

                if look_for_shorts and allow_conflict_shorts:

                    # Flush:
                    # sweep of compression highs
                    # failed upside acceptance
                    #
                    # bearish migration already accepted
                    # overlap acts as continuation equilibrium
                    
                    print("looking for shorts")
                    print("is_smt: ", is_smt)
                    print("is_displacement: ", is_displacement)
                    print("liquidity_levels: ", liquidity_levels["cr8am_high"]["swept"])
                    print("candidate.ob_level < newyork_c: ", candidate.ob_level < newyork_context.structure["mitigation_level"])
                    print("flush_triggered: ", flush_triggered)
                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and liquidity_levels["cr8am_high"]["swept"]
                        and candidate.ob_level < newyork_context.structure["mitigation_level"]
                        and not flush_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        # opposite side of compression
                        candidate.initial_target_price = newyork_context.structure["compression_low"]

                        # bullish expansion is preferred expectation, so ATR
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                    

                elif look_for_longs and allow_conflict_longs:

                    # Rocket:
                    # sweep of compression lows
                    # rejection from lower migration equilibrium
                    #
                    # because overlap now exists,
                    # upside mitigation/rebalance becomes easier
                    # than pure sandwich gap structures
                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and liquidity_levels["cr8am_low"]["swept"]
                        # and not liquidity_levels["cr8am_high"]["swept"]
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket" if htf_weekly_bias == "bullish" else "Mini Rocket"
                        # opposite side of compression
                        candidate.initial_target_price = newyork_context.structure["compression_high"]

                        # final target is compression low
                        if candidate.ping_type == "Rocket":
                            candidate.final_target = "ATR"
                            candidate.final_target_price = bullish_atr_target_price
                            newyork_context.execution_state["rocket_triggered"] = True
                        else:
                            candidate.final_target = "MINI"
                    elif (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not rocket_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Rocket" if is_atr_overextended else "Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        candidate.final_target = "MINI" if is_atr_overextended else "DO"
                        if candidate.ping_type == "Rocket":
                            newyork_context.execution_state["rocket_triggered"] = True

            # rebalance block
            if newyork_context.structure["is_rebalance"]:
                print("structure : sandwich_partial_overlap_bearish with rebalance")

                # initial bearish migration occurred
                # but IB8 rebalanced upward into IB18
                #
                # active rebalance compression structure
                #
                # bearish separation weakened
                # equilibrium shifted higher

                # IB8 did NOT integrate into IB1
                # instead:
                # compression rebalanced upward toward prior value

                # active compression range:
                # IB18 high ↔ IB8 low

                # migration imbalance zone:
                # IB1 high ↔ IB8 low

                # core behavior:
                # - Flush from compression highs
                # - Rocket from compression lows
                #
                # liquidity resolution matters more than retracement depth

                # ATR determines:
                # whether continuation expansion still feasible
                # scenarios
                # 1.
                    # low sweep
                    # ↓
                    # high sweep
                    # ↓
                    # Flush
                # 2. 
                    # high sweep
                    # ↓
                    # Flush
                # 3. 
                    # Low sweep
                    # ↓
                    # Mini Rocket
                    # ↓
                    # compression highs
                # 4. TODO: implement Rocket if needed based on HTF
                    # low sweep
                    # ↓
                    # bullish expansion
                if look_for_shorts and allow_conflict_shorts:

                    # Flush:
                    # sweep of compression highs
                    # failed upside acceptance
                    # scenario 1: second sweep highs flush
                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and newyork_context.structure["compression_state"]["compression_resolved"]
                        and (newyork_context.structure["compression_state"]["second_sweep"] == "high" or is_bearish_continuation)
                        and not flush_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                    elif (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and liquidity_levels["cr8am_high"]["swept"]
                        and not flush_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        # primary expansion candidate, final target is ATR
                        candidate.final_target = "RL"
                        candidate.final_target_price = newyork_context.structure["range_low"]
                        newyork_context.execution_state["flush_triggered"] = True
                    elif (
                        is_atr_filter
                        and is_smt
                        and is_rejection
                        and is_displacement
                        and not flush_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Flush" if is_atr_overextended else "Flush"
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        candidate.final_target = "MINI" if is_atr_overextended else "MITL"
                        candidate.final_target_price = newyork_context.structure["mitigation_level"]


                elif look_for_longs and allow_conflict_longs:

                    # Rocket
                    # sweep of compression lows
                    # rejection from migration imbalance

                    if (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and liquidity_levels["cr8am_low"]["swept"]
                        and not liquidity_levels["cr8am_high"]["swept"]
                        and candidate.ob_level > newyork_context.structure["mitigation_level"]
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket" if htf_weekly_bias == "bullish" else "Mini Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        
                        if candidate.ping_type == "Rocket":
                            candidate.final_target = "ATR"
                            candidate.final_target_price = bullish_atr_target_price
                            newyork_context.execution_state["rocket_triggered"] = True
                        else:
                            candidate.final_target = "MINI"
                    elif (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and liquidity_levels["cr8am_high"]["swept"]
                        and liquidity_levels["cr8am_low"]["swept"]
                        and (newyork_context.structure["compression_state"]["second_sweep"] == "low" or is_bullish_continuation)
                        # since rocket is a high probability, make sure rocket hasnt triggered
                        and not flush_triggered
                    ):
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True

                        
        # block completed - V5 (strong IB8 and ib8 ce level)
        elif structure_name == "sandwich_overlap_bullish":
            print("structure : sandwich overlap bullish")
            # as compared to sandwich gap bullish, this is no longer repricing, but balanced inventory
            # sandwich gap still contains unresolved migration
            # sandwich_overlap_bullish: resolved migration + balanced inventory. two-sided liquidity collection
    
            # initial bullish migration occurred
            #
            # but now:
            # - IB8 overlaps upward into IB1
            # - AND downward into IB18
            #
            # this is:
            # full sandwich overlap compression
            #
            # equilibrium now spans:
            # - prior value
            # - migration value
            # - active compression value

            # strongest two-sided compression battlefield
            #
            # bullish migration still exists,
            # but separation weakened materially

            # active compression range:
            # IB1 high ↔ IB18 low

            # active equilibrium:
            # overlap between:
            # - IB18
            # - IB8
            # - IB1

            # core behavior:
            # - Rocket from compression lows
            # - Flush from compression highs
            #
            # liquidity resolution matters more than retracement depth

            # ATR determines:
            # whether continuation expansion still feasible
            
            # market behavior in this structure
            # auction
            # ↓
            # auction
            # ↓
            # auction complete
            # ↓
            # expansion
            print("allow conflict longs: ", allow_conflict_longs)
            print("allow conflict shorts: ", allow_conflict_shorts)
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            # TODO: integrate 8amIb range as this is local compression range in sandwich structures
            
            if not liquidity_levels["cr8am_high"]["swept"] and not liquidity_levels["cr8am_low"]["swept"]:
                # no trades inside compression, there could be a setup towards one end of compression but price can also chop here.
                if look_for_longs and allow_conflict_longs:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Rocket"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_high"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False

                elif look_for_shorts and allow_conflict_shorts:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Flush"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_low"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False
                
            elif look_for_longs and allow_conflict_longs:
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_low"]["swept"]
                    and not newyork_context.structure["compression_state"]["compression_resolved"]
                    # ideally co_asset ready for rocket. coasset reached mtl
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket" if htf_weekly_bias == "bullish" else "Mini Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    if candidate.ping_type == "Rocket":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                    else:
                        candidate.final_target = "MINI"
                elif (
                    is_smt
                    and is_rejection 
                    and is_displacement
                    and newyork_context.structure["compression_state"]["compression_resolved"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == "low" or is_bullish_continuation)
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                elif (
                        is_smt
                        and is_rejection
                        and is_displacement
                        and newyork_context.ib_8["is_strong_body"]
                        and last_closed_candle.low < newyork_context.structure["equilibrium_ce"]
                    ):
                        print("rocket - rejecting from IB8 Ce")
                        reversal_confirmation = True
                        candidate.ping_type = "Rocket"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_high"]
                        )
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True

            elif look_for_shorts and allow_conflict_shorts:
                # for bullish structure shorts only at atr exhaustion of ES or NQ

                # Flush:
                # sweep of compression highs
                # rejection from upper equilibrium
                #
                # because equilibrium rebuilt continuously,
                # downside rebalance becomes highly viable
                print("mini flush compression")
                print("ny structure: ", newyork_context.structure)
                print("is_smt: ", is_smt)
                print("liquidity_levels['cr8am_low']['swept']: ", liquidity_levels["cr8am_low"]["swept"])
                print("co_asset['liquidity_levels']['cr8am_low']['swept']: ", co_asset["liquidity_levels"]["cr8am_low"]["swept"])
                
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_high"]["swept"]
                    and not liquidity_levels["cr8am_low"]["swept"]
                    # or not newyork_context.structure["compression_state"]["compression_resolved"]
                    # and not co_asset["liquidity_levels"]["cr8am_low"]["swept"]
                ):
                    reversal_confirmation = True
                    if (
                        newyork_context.ib_8["is_strong_body"]
                        and htf_weekly_bias == "bullish"
                        # and candidate.ob_level > newyork_context.structure["range_high"]
                    ):
                        reversal_confirmation = False
                    candidate.ping_type = "Flush" if htf_weekly_bias == "bearish" else "Mini Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    candidate.final_target = "MINI"

                    if candidate.ping_type == "Flush":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                    else:
                        candidate.final_target = "MINI"

                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (
                        # liquidity_levels["cr8am_high"]["swept"] or co_asset["liquidity_levels"]["cr8am_high"]["swept"])
                        # we are already inside SMT, so we need to know if co_asset is flush ready
                        # co_asset at mtl or atr exhaustion
                        liquidity_levels["cr8am_high"]["swept"])
                    and liquidity_levels["cr8am_low"]["swept"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == 'high' or is_bearish_continuation)
                ):

                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    candidate.final_target = "DO" if newyork_context.ib_8["is_strong_body"] else "ATR"
                    candidate.final_target_price = (
                        bearish_atr_target_price
                        if candidate.final_target == "ATR"
                        else market_context.session_open
                    )
                    newyork_context.execution_state["flush_triggered"] = True

            # if look_for_longs and allow_conflict_longs:

            #     # Rocket:
            #     # sweep of compression lows
            #     # continuation back toward:
            #     # - IB1 highs
            #     # - migration highs
            #     # - external liquidity
            #     # TODO: review smt for all structures for cr8am_high or low levels
            #     if (
            #         is_smt
            #         and is_rejection
            #         and not liquidity_levels["cr8am_high"]["swept"]
            #         and not co_asset["liquidity_levels"]["cr8am_high"]["swept"]
            #     ):

            #         reversal_confirmation = True
            #         candidate.ping_type = "Mini Rocket"
            #         candidate.initial_target_price = newyork_context.structure["compression_high"]
            #         # market still hasnt decided direction, close at compression high
            #         candidate.final_target = "MINI"
            #     elif (
            #         is_smt
            #         and is_rejection
            #         and (
            #             liquidity_levels["cr8am_high"]["swept"] 
            #             or co_asset["liquidity_levels"]["cr8am_high"]["swept"]
            #         )
            #     ):
            #         reversal_confirmation = True
            #         candidate.ping_type = "Rocket"
            #         candidate.initial_target_price = newyork_context.structure["compression_high"]
            #         # both sides liquidity harvested, price ready to expand
            #         candidate.final_target = "ATR"

            # elif look_for_shorts and allow_conflict_shorts:

            #     # Flush:
            #     # sweep of compression highs
            #     # rejection from upper equilibrium
            #     #
            #     # because equilibrium fully rebuilt,
            #     # downside rebalancing becomes highly viable

            #     if (
            #         is_smt
            #         and is_rejection
            #         and not liquidity_levels["cr8am_low"]["swept"]
            #         and not co_asset["liquidity_levels"]["cr8am_low"]["swept"]
            #     ):

            #         reversal_confirmation = True
            #         candidate.ping_type = "Mini Flush"
            #         candidate.initial_target_price = newyork_context.structure["compression_low"]
            #         # market hasnt decided yet
            #         candidate.final_target = "MINI"
            #     elif (
            #         is_smt
            #         and is_rejection
            #         and (
            #             liquidity_levels["cr8am_low"]["swept"] 
            #             or 
            #             co_asset["liquidity_levels"]["cr8am_low"]["swept"]
            #         )
            #     ):
            #         reversal_confirmation = True
            #         candidate.ping_type = "Flush"
            #         candidate.initial_target_price = newyork_context.structure["compression_low"]
            #         # market harvested liquidity on both sides
            #         candidate.final_target = "ATR"
                    
        # block completed - V5 (strong IB8 and ib8 ce level)
        elif structure_name == "sandwich_overlap_bearish":
            print("structure : sandwich_overlap_bearish")
            # main logic: neutral structure
            # trade range for Mini
            # trade weekly bias for Rockets or Flush

            # initial bearish migration occurred
            #
            # but now:
            # - IB8 overlaps downward into IB1
            # - AND upward into IB18
            #
            # this is:
            # full sandwich overlap compression
            #
            # equilibrium now spans:
            # - prior value
            # - migration value
            # - active compression value

            # strongest two-sided compression battlefield
            #
            # bearish migration still exists,
            # but separation weakened materially

            # active compression range:
            # IB18 high ↔ IB1 low

            # active equilibrium:
            # overlap between:
            # - IB18
            # - IB8
            # - IB1

            # core behavior:
            # - Flush from compression highs
            # - Rocket from compression lows
            #
            # liquidity resolution matters more than retracement depth

            # ATR determines:
            # whether continuation expansion still feasible
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]

            # ATR determines:
            # whether continuation expansion still feasible
            if not liquidity_levels["cr8am_high"]["swept"] and not liquidity_levels["cr8am_low"]["swept"]:
                # no trades inside compression, there could be a setup towards one end of compression but price can also chop here.
                if look_for_longs and allow_conflict_longs:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Rocket"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_high"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False

                elif look_for_shorts and allow_conflict_shorts:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Flush"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_low"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False
                
            
            elif look_for_shorts and allow_conflict_shorts:

                # Flush:
                # sweep of compression highs
                # failed upside acceptance
                #
                # continuation toward:
                # - IB1 lows
                # - migration lows
                # - external liquidity
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_high"]["swept"]
                    and not newyork_context.structure["compression_state"]["compression_resolved"]
                    # ideally co_asset ready for rocket. coasset reached mtl
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush" if htf_weekly_bias == "bearish" else "Mini Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    
                    if candidate.ping_type == "Flush":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                    else:
                        candidate.final_target = "MINI"
                # TODO: rocket ready on co_asset
                elif (
                    is_smt
                    and is_rejection 
                    and is_displacement
                    and newyork_context.structure["compression_state"]["compression_resolved"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == "high" or is_bearish_continuation)
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True
                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and newyork_context.ib_8["is_strong_body"]
                    and last_closed_candle.high > newyork_context.structure["equilibrium_ce"]
                ):
                    print("flush - rejecting from IB8 Ce")
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            elif look_for_longs and allow_conflict_longs:

                # Rocket:
                # sweep of compression lows
                # rejection from lower equilibrium
                #
                # because equilibrium rebuilt continuously,
                # upside rebalance becomes highly viable
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_low"]["swept"]
                    and not liquidity_levels["cr8am_high"]["swept"]
                    # or not newyork_context.structure["compression_state"]["compression_resolved"]
                    # and not co_asset["liquidity_levels"]["cr8am_low"]["swept"]
                ):
                    print("compression high not swept: long")
                    print("strong body: ", newyork_context.ib_8["is_strong_body"])
                    print("htf bias: ", htf_weekly_bias)

                    print("ob level below: ", candidate.ob_level < newyork_context.structure["range_low"])

                    reversal_confirmation = True
                    if (
                        newyork_context.ib_8["is_strong_body"]
                        and htf_weekly_bias == "bearish"
                        # and candidate.ob_level < newyork_context.structure["range_low"]
                    ):
                        reversal_confirmation = False
                    
                    candidate.ping_type = "Rocket" if htf_weekly_bias == "bullish" else "Mini Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    if candidate.ping_type == "Rocket":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                    else:
                        candidate.final_target = "MINI"

                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (
                        # liquidity_levels["cr8am_high"]["swept"] or co_asset["liquidity_levels"]["cr8am_high"]["swept"])
                        # we are already inside SMT, so we need to know if co_asset is flush ready
                        # co_asset at mtl or atr exhaustion
                        liquidity_levels["cr8am_low"]["swept"])
                    and liquidity_levels["cr8am_high"]["swept"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == 'low' or is_bullish_continuation)
                ):

                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    candidate.final_target = "DO" if newyork_context.ib_8["is_strong_body"] else "ATR"
                    candidate.final_target_price = (
                        bullish_atr_target_price 
                        if candidate.final_target == "ATR" 
                        else market_context.session_open)
                    newyork_context.execution_state["rocket_triggered"] = True

            # if look_for_shorts and allow_conflict_shorts:

            #     # Flush:
            #     # sweep of compression highs
            #     # failed upside acceptance
            #     #
            #     # continuation back toward:
            #     # - IB1 lows
            #     # - migration lows
            #     # - external liquidity

            #     if (
            #         is_smt
            #         and is_rejection
            #         and not liquidity_levels["cr8am_low"]["swept"]
            #         and not co_asset["liquidity_levels"]["cr8am_low"]["swept"]
            #     ):

            #         reversal_confirmation = True
            #         candidate.ping_type = "Mini Flush"

            #         candidate.initial_target_price = newyork_context.structure["compression_low"]
            #         # market is not ready yet for the move
            #         candidate.final_target = "MINI"
            #     elif (
            #         is_smt
            #         and is_rejection
            #         and (
            #             liquidity_levels["cr8am_low"]["swept"]
            #               or 
            #             co_asset["liquidity_levels"]["cr8am_low"]["swept"]
            #         )
            #     ):
            #         reversal_confirmation = True
            #         candidate.ping_type = "Flush"

            #         candidate.initial_target_price = newyork_context.structure["compression_low"]
            #         # market has harvested liquidity on both sides and ready to expand
            #         candidate.final_target = "ATR"

            # elif look_for_longs and allow_conflict_longs:

            #     # Rocket:
            #     # sweep of compression lows
            #     # rejection from lower equilibrium
            #     #
            #     # because equilibrium fully rebuilt,
            #     # upside rebalancing becomes highly viable

            #     if (
            #         is_smt
            #         and is_rejection
            #         and not liquidity_levels["cr8am_high"]["swept"]
            #         and not co_asset["liquidity_levels"]["cr8am_high"]["swept"]
            #     ):

            #         reversal_confirmation = True
            #         candidate.ping_type = "Mini Rocket"
            #         candidate.initial_target_price = newyork_context.structure["compression_high"]
            #         # market not ready yet for the final move
            #         candidate.final_target = "MINI"
            #     elif (
            #         is_smt
            #         and is_rejection
            #         and (
            #             liquidity_levels["cr8am_high"]["swept"] 
            #              or 
            #             co_asset["liquidity_levels"]["cr8am_high"]["swept"]
            #         )
            #     ):
            #         reversal_confirmation = True
            #         candidate.ping_type = "Rocket"
            #         candidate.initial_target_price = newyork_context.structure["compression_high"]
            #         # market has harvested liquidity on both sides and ready to expand
            #         candidate.final_target = "ATR"
        # block completed - V5 (strong IB8 and ib8 ce level)
        # ====================
        # sandwich bullish Notes:
        # 1. No directinal bias with strong compression
        # 2. expansion after compression is resolved
        # ====================
        elif structure_name == "sandwich_bullish":
            print("structure : sandwich_bullish")
            # continuous bullish overlap migration
            #
            # no clean gaps between IBs
            #
            # structure:
            # - IB1 migrated above IB18
            # - but still overlaps IB18
            # - IB8 overlaps both IB1 and IB18
            #
            # this is:
            # fully integrated bullish sandwich compression
            #
            # equilibrium continuously rebuilt upward

            # active compression range:
            # IB18 low ↔ IB1 high

            # IB8 acts as:
            # internal equilibrium node
            #
            # NOT:
            # isolated compression container

            # this structure behaves like:
            # grinding bullish migration with broad equilibrium

            # core behavior:
            # - Rocket from compression lows
            # - Flush from compression highs
            #
            # liquidity resolution matters more than retracement depth

            # ATR determines:
            # whether continuation expansion still feasible

            # both sides liquidity resolution required before expansion
            
            print("allow conflict longs: ", allow_conflict_longs)
            print("allow conflict shorts: ", allow_conflict_shorts)
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            
            if not liquidity_levels["cr8am_high"]["swept"] and not liquidity_levels["cr8am_low"]["swept"]:
                # no trades inside compression, there could be a setup towards one end of compression but price can also chop here.
                if look_for_longs and allow_conflict_longs:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Rocket"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_high"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False

                elif look_for_shorts and allow_conflict_shorts:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Flush"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_low"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False
                
            elif look_for_longs and allow_conflict_longs:

                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_low"]["swept"]
                    and not newyork_context.structure["compression_state"]["compression_resolved"]
                    # ideally co_asset ready for rocket. coasset reached mtl
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket" if htf_weekly_bias == "bullish" else "Mini Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    
                    if candidate.ping_type == "Rocket":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                    else:
                        candidate.final_target = "MINI"

                elif (
                    is_smt
                    and is_rejection 
                    and is_displacement
                    and newyork_context.structure["compression_state"]["compression_resolved"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == "low" or is_bullish_continuation)
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True
                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and newyork_context.ib_8["is_strong_body"]
                    and last_closed_candle.low < newyork_context.structure["equilibrium_ce"]
                ):
                    print("rocket - rejecting from IB8 Ce")
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket" if htf_weekly_bias == "bullish" else "Mini Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    candidate.final_target = "ATR" if htf_weekly_bias == "bullish" else "RH"
                    candidate.final_target_price = (
                        bullish_atr_target_price
                        if htf_weekly_bias == "bullish"
                        else newyork_context.structure["compression_high"]
                    )
                    newyork_context.execution_state["rocket_triggered"] = True

            elif look_for_shorts and allow_conflict_shorts:
                # for bullish structure shorts only at atr exhaustion of ES or NQ

                # Flush:
                # sweep of compression highs
                # rejection from upper equilibrium
                #
                # because equilibrium rebuilt continuously,
                # downside rebalance becomes highly viable
                print("mini flush compression")
                print("ny structure: ", newyork_context.structure)
                print("is_smt: ", is_smt)
                print("liquidity_levels['cr8am_low']['swept']: ", liquidity_levels["cr8am_low"]["swept"])
                print("co_asset['liquidity_levels']['cr8am_low']['swept']: ", co_asset["liquidity_levels"]["cr8am_low"]["swept"])
                
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_high"]["swept"]
                    and not liquidity_levels["cr8am_low"]["swept"]
                    # or not newyork_context.structure["compression_state"]["compression_resolved"]
                    # and not co_asset["liquidity_levels"]["cr8am_low"]["swept"]
                ):

                    reversal_confirmation = True
                    if (
                        newyork_context.ib_8["is_strong_body"]
                        # and htf_weekly_bias == "bullish"
                        and is_bullish_continuation
                        # and candidate.ob_level > newyork_context.structure["range_high"]
                    ):
                        reversal_confirmation = False
                    candidate.ping_type = "Flush" if htf_weekly_bias == "bearish" else "Mini Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    
                    if candidate.ping_type == "Flush":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                    else:
                        candidate.final_target = "MINI"

                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (
                        # liquidity_levels["cr8am_high"]["swept"] or co_asset["liquidity_levels"]["cr8am_high"]["swept"])
                        # we are already inside SMT, so we need to know if co_asset is flush ready
                        # co_asset at mtl or atr exhaustion
                        liquidity_levels["cr8am_high"]["swept"])
                    and liquidity_levels["cr8am_low"]["swept"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == 'high' or is_bearish_continuation)
                ):

                    reversal_confirmation = True
                    # TODO: do we need to check htf for neutral or bullish bias here?
                    # when neutral or bullish, there may not be a flush
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    # candidate.final_target = "ATR"
                    candidate.final_target = "DO" if newyork_context.ib_8["is_strong_body"] else "ATR"
                    candidate.final_target_price = (
                        bearish_atr_target_price
                        if candidate.final_target == "ATR"
                        else market_context.session_open
                    )
                    newyork_context.execution_state["flush_triggered"] = True

        # block completed - V5 (strong IB8 and ib8 ce level)
        elif structure_name == "sandwich_bearish":
            print("structure : sandwich_bearish")

            # continuous bearish overlap migration
            #
            # no clean gaps between IBs
            #
            # structure:
            # - IB1 migrated below IB18
            # - but still overlaps IB18
            # - IB8 overlaps both IB1 and IB18
            #
            # this is:
            # fully integrated bearish sandwich compression
            #
            # equilibrium continuously rebuilt downward

            # active compression range:
            # IB18 high ↔ IB1 low

            # IB8 acts as:
            # internal equilibrium node
            #
            # NOT:
            # isolated compression container

            # this structure behaves like:
            # grinding bearish migration with broad equilibrium

            # core behavior:
            # - Flush from compression highs
            # - Rocket from compression lows
            #
            # liquidity resolution matters more than retracement depth

            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]

            # ATR determines:
            # whether continuation expansion still feasible
            if not liquidity_levels["cr8am_high"]["swept"] and not liquidity_levels["cr8am_low"]["swept"]:
                # no trades inside compression, there could be a setup towards one end of compression but price can also chop here.
                if look_for_longs and allow_conflict_longs:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Rocket"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_high"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False

                elif look_for_shorts and allow_conflict_shorts:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Flush"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_low"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False
                
            
            elif look_for_shorts and allow_conflict_shorts:

                # Flush:
                # sweep of compression highs
                # failed upside acceptance
                #
                # continuation toward:
                # - IB1 lows
                # - migration lows
                # - external liquidity
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_high"]["swept"]
                    and not newyork_context.structure["compression_state"]["compression_resolved"]
                    # ideally co_asset ready for rocket. coasset reached mtl
                ):
                    reversal_confirmation = True
                    # candidate.ping_type = "Flush" if htf_weekly_bias == "bearish" else "Mini Flush"
                    candidate.ping_type = "Flush" if is_bearish_continuation else "Mini Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    
                    if candidate.ping_type == "Flush":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        newyork_context.execution_state["flush_triggered"] = True
                    else:
                        candidate.final_target = "MINI"

                # TODO: rocket ready on co_asset
                elif (
                    is_smt
                    and is_rejection 
                    and is_displacement
                    and newyork_context.structure["compression_state"]["compression_resolved"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == "high" or is_bearish_continuation)
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and newyork_context.ib_8["is_strong_body"]
                    and last_closed_candle.high > newyork_context.structure["equilibrium_ce"]
                ):
                    print("flush - rejecting from IB8 Ce")
                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_low"]
                    )
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            elif look_for_longs and allow_conflict_longs:

                # Rocket:
                # sweep of compression lows
                # rejection from lower equilibrium
                #
                # because equilibrium rebuilt continuously,
                # upside rebalance becomes highly viable
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_low"]["swept"]
                    and not liquidity_levels["cr8am_high"]["swept"]
                    # or not newyork_context.structure["compression_state"]["compression_resolved"]
                    # and not co_asset["liquidity_levels"]["cr8am_low"]["swept"]
                ):
                    reversal_confirmation = True
                    if (
                        newyork_context.ib_8["is_strong_body"]
                        # and htf_weekly_bias == "bearish"
                        and is_bearish_continuation
                        # and candidate.ob_level < newyork_context.structure["range_low"]
                    ):
                        reversal_confirmation = False
                    # candidate.ping_type = "Rocket" if htf_weekly_bias == "bullish" else "Mini Rocket"
                    candidate.ping_type = "Rocket" if is_bullish_continuation else "Mini Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    if candidate.ping_type == "Rocket":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                    else:
                        candidate.final_target = "MINI"

                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (
                        # liquidity_levels["cr8am_high"]["swept"] or co_asset["liquidity_levels"]["cr8am_high"]["swept"])
                        # we are already inside SMT, so we need to know if co_asset is flush ready
                        # co_asset at mtl or atr exhaustion
                        liquidity_levels["cr8am_low"]["swept"])
                    and liquidity_levels["cr8am_high"]["swept"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == 'low' or is_bullish_continuation)
                ):

                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = (
                        newyork_context.structure["compression_high"]
                    )
                    candidate.final_target = "DO" if newyork_context.ib_8["is_strong_body"] else "ATR"
                    candidate.final_target_price = (
                        bullish_atr_target_price 
                        if candidate.final_target == "ATR" 
                        else market_context.session_open)
                    newyork_context.execution_state["rocket_triggered"] = True
                
        # block completed - V3           
        elif structure_name == "sandwich_neutral_recompression":
            print("structure : sandwich_neutral_recompression")

            # structure:
            # - IB1 engulfs IB18
            # - IB8 inside IB1
            
            # core behavior:
            # - Flush from compression highs
            # - Rocket from compression lows
            #
            # liquidity resolution matters more than retracement depth

            # ATR determines:
            # whether continuation expansion still feasible
            print("allow conflict longs: ", allow_conflict_longs)
            print("allow conflict shorts: ", allow_conflict_shorts)
            rocket_triggered = newyork_context.execution_state["rocket_triggered"]
            flush_triggered = newyork_context.execution_state["flush_triggered"]
            # TODO: need to integrate sweep of 8am IB lows and highs as these are key compression levels inside larger
            # compression range
            if not liquidity_levels["cr8am_high"]["swept"] and not liquidity_levels["cr8am_low"]["swept"]:
                # no trades inside compression, there could be a setup towards one end of compression but price can also chop here.
                if look_for_longs and allow_conflict_longs:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Rocket"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_high"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False

                elif look_for_shorts and allow_conflict_shorts:
                    if (is_smt and is_rejection and is_displacement):
                        reversal_confirmation = True
                        candidate.ping_type = "Mini Flush"
                        candidate.initial_target_price = (
                            newyork_context.structure["compression_low"]
                        )
                        candidate.final_target = "MINI"
                    else:
                        reversal_confirmation = False
                
            elif look_for_longs and allow_conflict_longs:

                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_low"]["swept"]
                    and not newyork_context.structure["compression_state"]["compression_resolved"]
                    # ideally co_asset ready for rocket. coasset reached mtl
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket" if htf_weekly_bias == "bullish" else "Mini Rocket"
                    
                    if candidate.ping_type == "Rocket":    
                        candidate.final_target = "ATR"
                        candidate.initial_target_price = newyork_context.structure["range_high"]
                        candidate.final_target_price = bullish_atr_target_price
                        newyork_context.execution_state["rocket_triggered"] = True
                    else:
                        candidate.final_target = "MINI"
                        candidate.initial_target_price = newyork_context.structure["compression_high"]
                elif (
                    is_smt
                    and is_rejection 
                    and is_displacement
                    and newyork_context.structure["compression_state"]["compression_resolved"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == "low" or is_bullish_continuation)
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Rocket"
                    candidate.initial_target_price = newyork_context.structure["range_high"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bullish_atr_target_price
                    newyork_context.execution_state["rocket_triggered"] = True

            elif look_for_shorts and allow_conflict_shorts:
                # for bullish structure shorts only at atr exhaustion of ES or NQ

                # Flush:
                # sweep of compression highs
                # rejection from upper equilibrium
                #
                # because equilibrium rebuilt continuously,
                # downside rebalance becomes highly viable
                print("mini flush compression")
                print("ny structure: ", newyork_context.structure)
                print("is_smt: ", is_smt)
                print("liquidity_levels['cr8am_low']['swept']: ", liquidity_levels["cr8am_low"]["swept"])
                print("co_asset['liquidity_levels']['cr8am_low']['swept']: ", co_asset["liquidity_levels"]["cr8am_low"]["swept"])
                
                if (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and liquidity_levels["cr8am_high"]["swept"]
                    and not liquidity_levels["cr8am_low"]["swept"]
                    # or not newyork_context.structure["compression_state"]["compression_resolved"]
                    # and not co_asset["liquidity_levels"]["cr8am_low"]["swept"]
                ):
                    reversal_confirmation = True
                    candidate.ping_type = "Flush" if htf_weekly_bias == "bearish" else "Mini Flush"
                    
                    if candidate.ping_type == "Flush":
                        candidate.final_target = "ATR"
                        candidate.final_target_price = bearish_atr_target_price
                        candidate.initial_target_price = newyork_context.structure["compression_low"]
                        newyork_context.execution_state["flush_triggered"] = True
                    else:
                        candidate.final_target = "MINI"
                        candidate.initial_target_price = newyork_context.structure["range_low"]

                elif (
                    is_smt
                    and is_rejection
                    and is_displacement
                    and (
                        # liquidity_levels["cr8am_high"]["swept"] or co_asset["liquidity_levels"]["cr8am_high"]["swept"])
                        # we are already inside SMT, so we need to know if co_asset is flush ready
                        # co_asset at mtl or atr exhaustion
                        liquidity_levels["cr8am_high"]["swept"])
                    and liquidity_levels["cr8am_low"]["swept"]
                    and (newyork_context.structure["compression_state"]["second_sweep"] == 'high' or is_bearish_continuation)
                ):

                    reversal_confirmation = True
                    candidate.ping_type = "Flush"
                    candidate.initial_target_price = newyork_context.structure["range_low"]
                    candidate.final_target = "ATR"
                    candidate.final_target_price = bearish_atr_target_price
                    newyork_context.execution_state["flush_triggered"] = True

            # if look_for_shorts and allow_conflict_shorts:

            #     if (
            #         is_smt
            #         and is_rejection
            #         and not liquidity_levels["cr8am_low"]["swept"]
            #         and not co_asset["liquidity_levels"]["cr8am_low"]["swept"]
            #     ):

            #         reversal_confirmation = True
            #         candidate.ping_type = "Mini Flush"
            #         candidate.initial_target_price = newyork_context.structure["compression_low"]
            #         candidate.final_target = "MINI"
            #     elif (
            #         is_smt
            #         and is_rejection
            #         and (
            #             liquidity_levels["cr8am_low"]["swept"] or co_asset["liquidity_levels"]["cr8am_low"]["swept"] )
            #     ):

            #         reversal_confirmation = True
            #         candidate.ping_type = "Flush"
            #         candidate.initial_target_price = newyork_context.structure["compression_low"]
            #         candidate.final_target = "ATR"

            # elif look_for_longs and allow_conflict_longs:

            #     # Rocket:
            #     # sweep of compression lows
            #     if (
            #         is_smt
            #         and is_rejection
            #         and not liquidity_levels["cr8am_high"]["swept"]
            #         and not co_asset["liquidity_levels"]["cr8am_high"]["swept"]

            #     ):
            #         reversal_confirmation = True
            #         candidate.ping_type = "Mini Rocket"
            #         candidate.initial_target_price = newyork_context.structure["compression_high"]
            #         candidate.final_target = "MINI"
            #     elif (
            #         is_smt
            #         and is_rejection
            #         and (
            #             liquidity_levels["cr8am_high"]["swept"] 
            #             or co_asset["liquidity_levels"]["cr8am_high"]["swept"]
            #         )

            #     ):
            #         reversal_confirmation = True
            #         candidate.ping_type = "Rocket"
            #         candidate.initial_target_price = newyork_context.structure["compression_high"]
            #         candidate.final_target = "ATR"
                        
        
        elif structure_name == "centered_compression":
            print("structure : centered compression")
        
        elif ib_relationship == "inside_18":
            print("ib8am is inside ib18")
            # one line rule: returning to the edge weakens the move, compressing inside preserves it
            print("8am compression: ", ib_relationship, "sweep info: ", newyork_context.sweep)
            print("ib18_above_ib1: ", newyork_context.structure["ib18_above_ib1"])
            print("ib1_above_ib18: ", newyork_context.structure["ib18_below_ib1"])
            passed_atr_displacement_filter = displacement_atr_filter()
            print("post 8AM IB, passed atr displacemet filter: ", passed_atr_displacement_filter)
            
            # when ib8 is inside ib18 with ib1 above or below ib18
                # ib1 direction still intact, as it did not overlap with ib18 extremes
                # this is re-compression
                # if atr not exhausted, then high probability in the direction of IB1
            if newyork_context.structure["ib18_below_ib1"]:
                # allow longs when atr not exhausted and ib18 lows are swept with smt
                allow_bearish_expansion: True
                allow_bullish_expansion: True
                if market_context.atr_used_above_open > 0.7 or market_context.no_bearish_expansion_below_open:   
                    # invalidate shorts as expansion is low probability below open
                    allow_bearish_expansion = False
                    
                # else:
                #     # bearish expansion possible after rebalance to ib18 and ib1 range equilibrium
                #     print("implement this block")
                if look_for_longs and allow_bullish_expansion and passed_atr_displacement_filter and is_smt:
                    reversal_confirmation = True
                    candidate.ping_type = "Expansion"
                    # final target = 2nd target, actual final target = ATR
                    candidate.final_target = "PMH"
                elif look_for_shorts and allow_bearish_expansion and passed_atr_displacement_filter and is_smt:
                    reversal_confirmation = True
                    candidate.ping_type = "Expansion"
                    candidate.final_target = "IBL18"


            elif newyork_context.structure["ib18_above_ib1"]:
                # allow shorts when atr not exhausted and ib18 lows are swept with smt
                allow_bearish_expansion: True
                allow_bullish_expansion: True
                if market_context.atr_used_below_open > 0.7 or market_context.no_bullish_expansion_above_open:
                    # invalidate longs as expansion is low probability above open
                    allow_bullish_expansion = False
                    print("implement this block")

                if look_for_longs and allow_bullish_expansion and passed_atr_displacement_filter and is_smt:
                    reversal_confirmation = True
                    candidate.ping_type = "Expansion"
                    candidate.final_target = "IBH18"

                elif look_for_shorts and allow_bearish_expansion and passed_atr_displacement_filter and is_smt:
                    reversal_confirmation = True
                    candidate.ping_type = "Expansion"
                    candidate.final_target = "PML"
            
        elif ib_relationship in ("engulfing_1am", "engulfing_18"):
            print("8am early expansion: ", ib_relationship)
            # ist scenario: deep retracement = re-compression, sweep is valid, checked after the initial
            # sweep is detected
            if newyork_context.phase == "recompression":
                # handle similar to inside compression
                passed_atr_displacement_filter = displacement_atr_filter()
                print("post 8AM IB, passed atr displacemet filter: ", passed_atr_displacement_filter)
                reversal_confirmation = passed_atr_displacement_filter
                candidate.ping_type = "Flush" if look_for_longs else "Rocket"
                candidate.final_target = "ATR"
            else:
                # not recompression, we have sweep below ce of compression range.
                # we already have a valid ob. key OB similar to 2am IB is not required
                # we just need smt
                passed_atr_displacement_filter = displacement_atr_filter()
                print("post 8AM IB, passed atr displacemet filter: ", passed_atr_displacement_filter)
                reversal_confirmation = passed_atr_displacement_filter and is_smt
                candidate.ping_type = "Expansion"
                candidate.final_target = "ATR"
                

                
            # additional - pdh or pdl taken, atr exhausted, and onesided 8am IB

        elif ib_relationship == "sandwich":
            print("8am compression: ", ib_relationship)
            # no need to check displacement or atr exhaustion
            # valid sweep accounted for including inducement
            mini = False

            if co_asset["newyork_context"].structure["ib_relationship"] != "sandwich":
                if not co_asset["newyork_context"].structure["compression"]:
                    mini = True
            reversal_confirmation = True
            if last_closed_candle.open > newyork_context.structure["range_high"] or last_closed_candle.open < newyork_context.structure["range_low"]:
                # sweep is not at compression range extremes
                mini = False
            if mini:
                candidate.ping_type = "Mini Rocket" if look_for_longs else "Mini Flush"
            else:
                candidate.ping_type = "Rocket" if look_for_longs else "Flush"
            candidate.final_target = "LIQUIDITY"

        elif ib_relationship in ("above_1_18", "below_1_18"):
            print("8am market exhaustion or trending: ", ib_relationship)
            # main setup is reversal upon atr exhaustion
            passed_atr_displacement_filter = displacement_atr_filter()
            print("post 8AM IB, passed atr displacemet filter: ", passed_atr_displacement_filter)
            reversal_confirmation = passed_atr_displacement_filter and is_smt

        elif ib_relationship in ("partial_overlap_bullish", "partial_overlap_bearish"):
            # where is the sweep happening at compression high or rebalance level?
            
            # scanario 1:
            # no overlap between ib1 and ib8. there is a gap. 
            # so price can rebalance to this gap and expand higher
            # we need smt at rebalance level and atr not exhausted(optional) in the direction of asia and london
                # two options:
                # option1: if setup is forming at compressin high or low, then anticipate reversal to daily open. no expansion below
                # daily open as atr is already used up
                # option2: if setup is forming at rebalance level, expect continuation higher towards pre-market highs and atr 0.95%
                 
            if not newyork_context.structure["is_staircase"] and not co_asset["newyork_context"].structure["is_staircase"]:
                print("no staricase on both assets: ", newyork_context.structure["ib_relationship"])
                # there is a gap on both es and nq, price movement in one direction
                # sweep is already validated
                # need to check atr exhaustion for continuation, smt at rebalance level
                # additional: rejecting rebalance level and or IB1
                # option1: sweep at compression extremes external (partial_overlap_bullish -> compression high, partial_overlap_bearish -> compression low )
                # option2: sweep at RL, targer pre market highs and lows and atrs
                passed_atr_displacement_filter = displacement_atr_filter()
                print("post 8AM IB, passed atr displacemet filter: ", passed_atr_displacement_filter)
                print("is_smt: ", is_smt)
                # update candidate with profit targets
                if ib_relationship == "partial_overlap_bullish" and look_for_shorts:
                    # atr exhaustion -> target daily open
                    # atr not exhausted -> target ib18 high, rebalance level
                    if (market_context.overnight_expansion or market_context.exhaustion):
                        candidate.ping_type = "Expansion"
                        candidate.final_target = "DO"
                    else:
                        candidate.ping_type = "Quick Short"
                        candidate.final_target = "RL"
                    
                elif ib_relationship == "partial_overlap_bullish" and look_for_longs:
                    # target pre-market highs and atr 95%
                    if (market_context.overnight_expansion or market_context.exhaustion):
                        candidate.ping_type = "Quick Long"
                        candidate.final_target = "PMH"
                    else:
                        candidate.ping_type = "Expansion"
                        candidate.final_target = "ATR"
                elif ib_relationship == "partial_overlap_bearish" and look_for_longs:
                    # atr exhaustion -> target daily open
                    # atr not exhausted -> target ib18 lows, rebalance level
                    if (market_context.overnight_expansion or market_context.exhaustion):
                        candidate.ping_type = "Expansion"
                        candidate.final_target = "DO"
                    else:
                        candidate.ping_type = "Quick Long"
                        candidate.final_target = "RL"
                elif ib_relationship == "partial_overlap_bearish" and look_for_shorts:
                    # target pre-market lows and atr 95%
                    if (market_context.overnight_expansion or market_context.exhaustion):
                        candidate.ping_type = "Quick Short"
                        candidate.final_target = "PML"
                    else:
                        candidate.ping_type = "Expansion"
                        candidate.final_target = "ATR"

                reversal_confirmation = passed_atr_displacement_filter and is_smt
                print("xxx1: ", reversal_confirmation)
                print("targets: pre-market high/low and 0.95 atr")
                
            
            # scenario 2:
            elif newyork_context.structure["is_staircase"] and co_asset["newyork_context"].structure["is_staircase"]:
                print("staricase on both assets: ", newyork_context.structure["ib_relationship"])
                # there is no gap on both es and nq, asia and london build LRLR on staircase asset
                # allow only reversal = Ping Flush. 
                # additional: 
                    # liquidity purge at key levels PDH/L or London H/L
                    # atr exhaustion (optional)
                    # smt
                key_level_swept = False
                if look_for_longs:
                    key_level_swept = liquidity_levels["pdl"]["swept"] or liquidity_levels["london_low"]["swept"] or co_asset["liquidity_levels"]["pdl"]["swept"] or co_asset["liquidity_levels"]["london_low"]["swept"]
                elif look_for_shorts:
                    key_level_swept = liquidity_levels["pdh"]["swept"] or liquidity_levels["london_high"]["swept"] or co_asset["liquidity_levels"]["pdh"]["swept"] or co_asset["liquidity_levels"]["london_high"]["swept"]
                passed_atr_displacement_filter = displacement_atr_filter()
                print("post 8AM IB, passed atr displacemet filter: ", passed_atr_displacement_filter)
                print("is_smt: ", is_smt)
                reversal_confirmation = passed_atr_displacement_filter and is_smt and key_level_swept
                print("xxx1: ", reversal_confirmation)
                print("targets: pre-market high/low and 0.95 atr")
                candidate.ping_type = "Flush" if look_for_shorts else "Rocket"
                candidate.final_target = "ATR"
            # scenario 3:
            # same as scenario 2
            else:
                # gap on one of the asset, staicase on other
                # we shall look for only reversals, as there is strong compression on one and
                # weak compression on the other
                print("staricase on at leaset one assets: ", newyork_context.structure["ib_relationship"])
                key_level_swept = False
                if look_for_longs:
                    key_level_swept = liquidity_levels["pdl"]["swept"] or liquidity_levels["london_low"]["swept"] or co_asset["liquidity_levels"]["pdl"]["swept"] or co_asset["liquidity_levels"]["london_low"]["swept"]
                elif look_for_shorts:
                    key_level_swept = liquidity_levels["pdh"]["swept"] or liquidity_levels["london_high"]["swept"] or co_asset["liquidity_levels"]["pdh"]["swept"] or co_asset["liquidity_levels"]["london_high"]["swept"]
                passed_atr_displacement_filter = displacement_atr_filter()
                print("post 8AM IB, passed atr displacemet filter: ", passed_atr_displacement_filter)
                print("is_smt: ", is_smt)
                reversal_confirmation = passed_atr_displacement_filter and is_smt and key_level_swept
                print("xxx1: ", reversal_confirmation)
                print("targets: pre-market high/low and 0.95 atr")
                candidate.ping_type = "Flush" if look_for_shorts else "Rocket"
                candidate.final_target = "ATR"

        elif ib_relationship in ("partial_overlap_bullish_neutral", "partial_overlap_bearish_neutral"):
            print("ib_relationship: ", ib_relationship)
            # since price reaches edge of ib18 after initial move from ib18 to ib1, the initial move is weakened
            # high probability scenarios
                # if ib1 is below ib18 with ib8 above ib18, anticipate rebalance towards rebalance level and continue higher
                # if ib1 is above 1b18 with ib8 below ib18, anticipate rebalance towards rebalance level and continue lower
                # ib18 to ib1 -> atr should be small -> which implies manipulation
                # if atr ib18 to ib1 is large then there will be no continuation because atr is exhausted or used up from ib18 to ib1
            allow_shorts = True
            allow_longs = True
            # price is already at open near ib18, so no trade to target daily open
            if market_context.no_bullish_expansion_above_open:
                allow_longs = False
            elif market_context.no_bearish_expansion_below_open:
                allow_shorts = False
            

            if ib_relationship == "partial_overlap_bullish_neutral":
                # ib8 above ib18, ib1 below ib18
                if 0.4 < market_context.atr_used_below_open < 0.6:
                    # allow expansion above open from rebalance level
                    # sweep is already check for validity from rebalance level
                    reversal_confirmation = True
                else:
                    reversal_confirmation = False
            elif ib_relationship == "partial_overlap_bearish_neutral":
                if 0.4 < market_context.atr_used_above_open < 0.6:
                    # allow expansion below open from rebalance level
                    # sweep is already check for validity from rebalance level
                    reversal_confirmation = True
                else:
                    reversal_confirmation = False

           # low probability - we shall skip this for now
                # quick trade towards rebalance level as price is ranging
                # quick or short trade to rebalance level and Ib
            # check for displacement_atr_filter()
            if reversal_confirmation:
                print("8am weak compression -> will range or continue from rebalance level: ", ib_relationship)
                passed_atr_displacement_filter = displacement_atr_filter()
                print("post 8AM IB, passed atr displacemet filter: ", passed_atr_displacement_filter)
                reversal_confirmation = passed_atr_displacement_filter and is_smt
                candidate.ping_type = "Expansion"
                candidate.final_target = "ATR"
            
        else:
            print("ib relationship scenario not captured: ", ib_relationship)
            reversal_confirmation = False
        
        if reversal_confirmation:
            log_alerted_candidate(
                market_context=market_context,
                candidate=candidate,
                co_asset_candidate=co_asset_candidate,
                co_asset=co_asset,
                is_atr_filter=is_atr_filter,
                is_rejection=is_rejection,
                is_smt=is_smt,
                weekly_context=weekly_context,
                last_closed_candle=last_closed_candle,
                newyork_context=newyork_context,
                smt_context=smt_context,
                reversal_confirmation=reversal_confirmation,
                auction_engine=auction_engine
    
            )

        log_reversal_candidate(
            market_context=market_context,
            candidate=candidate,
            co_asset_candidate=co_asset_candidate,
            co_asset=co_asset,
            is_atr_filter=is_atr_filter,
            is_rejection=is_rejection,
            is_smt=is_smt,
            weekly_context=weekly_context,
            last_closed_candle=last_closed_candle,
            newyork_context=newyork_context,
            smt_context=smt_context,
            reversal_confirmation=reversal_confirmation,
            auction_engine=auction_engine
        )

        

    
    elif is_london_killzone:
        
        ib_high_18 = seven_hour_candle_6pm["ib_high"]
        ib_low_18 = seven_hour_candle_6pm["ib_low"]
        ib_ce_18 = seven_hour_candle_6pm["ib_ce"]
        ib_high_1 = seven_hour_candle_1am["ib_high"]
        ib_low_1 = seven_hour_candle_1am["ib_low"]
        ib_ce_1 = seven_hour_candle_1am["ib_ce"]
        #  filter london longs and shorts
        allow_longs = filter_longs_london(look_for_longs, session_direction, atr_usage, is_smt)
        allow_shorts = filter_shorts_london(look_for_shorts, session_direction, atr_usage, is_smt)    

        # london killzone shorts
        if look_for_shorts and allow_shorts:
            
            is_below_ib_18 = False
            is_above_ib_18 = False
            is_below_ib_1 = False
            is_above_ib_1 = False
            
            is_ib_rejection_18 = check_ib_rejection(last_closed_candle, ib_high_18, ib_low_18, ib_ce_18, "bearish")
            is_ib_rejection_1 = check_ib_rejection(last_closed_candle, ib_high_1, ib_low_1, ib_ce_1, "bearish")
            
            is_below_ib_18 = below_ib(last_closed_candle, ib_low_18)
            is_above_ib_18 = above_ib(last_closed_candle, ib_high_18)
            is_below_ib_1 = below_ib(last_closed_candle, ib_low_1)
            is_above_ib_1 = above_ib(last_closed_candle, ib_high_1)
            # asia sweep confirmation
            # update with smt. either es or nq or both should sweep asia
            asia_swept = liquidity_levels["asia_high"]["swept"] or co_asset["liquidity_levels"]["asia_high"]["swept"]
            print("instrument, direction: ", candidate.instrument, "bearish")
            print("is_ib_rejection_18: ", is_ib_rejection_18)
            print("is_ib_rejection_1: ", is_ib_rejection_1)
            print("is_below_ib_18: ", is_below_ib_18)
            print("is_above_ib_18: ", is_above_ib_18)
            print("is_below_ib_1: ", is_below_ib_1)
            print("is_above_ib_1: ", is_above_ib_1)
            print("asia_swept: ", asia_swept)
            # is_displacement = is_displacement_candle(
            #     last_closed_candle,
            #     daily_atr,
            #     direction,
            #     None,
            # )
            
            # bearish confirmation rules
            if is_ib_rejection_18 and is_ib_rejection_1:
                reversal_confirmation = True
                print("ib_high_18: ", ib_high_18, "ib_high_1: ", ib_high_1)
                if close < ib_low_18:
                    ib_entry = ib_low_18
                    ib_stop_loss = ib_high_18
                elif close < ib_ce_18:
                    ib_entry = ib_ce_18
                    ib_stop_loss = ib_high_18
                elif close < ib_low_1:
                    ib_entry = ib_low_1
                    ib_stop_loss = ib_high_1
                elif close < ib_ce_1:
                    ib_entry = ib_ce_1
                    ib_stop_loss = ib_high_1
                    
                print("step1: strong IB rejection, reversal confirmation")
                print("IB entry: ", ib_entry, "IB stop loss: ", ib_stop_loss)
                
            # manipulation
            elif is_ib_rejection_18 and is_above_ib_1:
                reversal_confirmation = False
                is_reversal_candidate = True
                print("step2: reversal candidate")
            elif is_ib_rejection_18 and is_below_ib_1:
                reversal_confirmation = True
                if close < ib_low_18:
                    ib_entry = ib_low_18
                    ib_stop_loss = ib_high_18
                elif close < ib_ce_18:
                    ib_entry = ib_ce_18
                    ib_stop_loss = ib_high_18
                print("step3, entry, stop_loss: ", ib_entry, ib_stop_loss)
                
            elif is_ib_rejection_18 and close < ib_ce_1:
                reversal_confirmation = True
                ib_entry = ib_ce_1
                ib_stop_loss = ib_high_1
                print("reversal confirmation at close below ib ce of 8am, entry, stop_loss: ", ib_entry, ib_stop_loss)
            
            elif is_ib_rejection_1 and close < ib_ce_18:
                reversal_confirmation = True
                ib_entry = ib_ce_18
                ib_stop_loss = ib_high_18
                print("reversal confirmation at close below ib ce of 1am - 2. entry, SL", ib_entry, ib_stop_loss)
            
            # bearish confirmation
            elif is_ib_rejection_1 and is_below_ib_18:
                reversal_confirmation = True
                if close < ib_low_1:
                    ib_entry = ib_low_1
                    ib_stop_loss = ib_high_1
                elif close < ib_ce_1:
                    ib_entry = ib_ce_1
                    ib_stop_loss = ib_high_1
                print("step4, entry, stop_loss: ", ib_entry, ib_stop_loss)
                
            elif is_ib_rejection_1 and is_above_ib_18:
                reversal_confirmation = False
                is_reversal_candidate = True
                print("step5")
            else:
                reversal_confirmation = False
                print("step6")
            # final confirmation using smt
            #  allow trade for reversal candidate only when SMT is present
            if is_smt and is_reversal_candidate:
                print("Smt confirmation for reversal candidate, allowing trade")
                reversal_confirmation = True
            
            # if asia_swept:
            #     if reversal_confirmation:
            #         print("Ib reversal confirmation: ", reversal_confirmation)
            #         print("asia high swept, allowing trade")
            # else:          
            #     print("Ib reversal confirmation: ", reversal_confirmation)
            #     print("asia high not swept, not allowing trade")
            #     reversal_confirmation = False
        
        # london killzone shorts
        elif look_for_longs and allow_longs:
            
            is_below_ib_18 = False
            is_above_ib_18 = False
            is_below_ib_1 = False
            is_above_ib_1 = False
            
            is_ib_rejection_18 = check_ib_rejection(last_closed_candle, ib_high_18, ib_low_18, ib_ce_18, "bullish")
            is_ib_rejection_1 = check_ib_rejection(last_closed_candle, ib_high_1, ib_low_1, ib_ce_1, "bullish")
            
            is_below_ib_18 = below_ib(last_closed_candle, ib_low_18)
            is_above_ib_18 = above_ib(last_closed_candle, ib_high_18)
            is_below_ib_1 = below_ib(last_closed_candle, ib_low_1)
            is_above_ib_1 = above_ib(last_closed_candle, ib_high_1)
            # asia sweep confirmation
            # update with smt. either es or nq or both should sweep asia
            asia_swept = liquidity_levels["asia_low"]["swept"] or co_asset["liquidity_levels"]["asia_low"]["swept"]
            print("instrument, direction: ", candidate.instrument, "bullish")
            print("is_ib_rejection_18: ", is_ib_rejection_18)
            print("is_ib_rejection_1: ", is_ib_rejection_1)
            print("is_below_ib_18: ", is_below_ib_18)
            print("is_above_ib_18: ", is_above_ib_18)
            print("is_below_ib_1: ", is_below_ib_1)
            print("is_above_ib_1: ", is_above_ib_1)
            print("asia_swept: ", asia_swept)
            
            # bullish confirmation rules
            if is_ib_rejection_18 and is_ib_rejection_1:
                reversal_confirmation = True
                print("ib_high_18: ", ib_high_18, "ib_high_1: ", ib_high_1)
                # displacement is from not the ob confirmation candle but last closed candle which passed 
                # bullish confirmation rules around ib_18 and ib_1
                # get fvg imbalance inside the last closed candle and use it for entry and stop loss if it is there. otherwise use ib levels for entry and stop loss
                if close > ib_high_18:
                    ib_entry = ib_high_18
                    ib_stop_loss = ib_low_18
                elif close > ib_ce_18:
                    ib_entry = ib_ce_18
                    ib_stop_loss = ib_low_18
                elif close > ib_high_1:
                    ib_entry = ib_high_1
                    ib_stop_loss = ib_low_1
                elif close > ib_ce_1:
                    ib_entry = ib_ce_1
                    ib_stop_loss = ib_low_1
                    
                print("step1: strong IB rejection, reversal confirmation")
                print("IB entry: ", ib_entry, "IB stop loss: ", ib_stop_loss)
                
            # manipulation
            elif is_ib_rejection_18 and is_below_ib_1:
                reversal_confirmation = False
                is_reversal_candidate = True
                print("step2: reversal candidate")
            elif is_ib_rejection_18 and is_above_ib_1:
                reversal_confirmation = True
                if close > ib_high_18:
                    ib_entry = ib_high_18
                    ib_stop_loss = ib_low_18
                elif close > ib_ce_18:
                    ib_entry = ib_ce_18
                    ib_stop_loss = ib_low_18
                print("step3, entry, stop_loss: ", ib_entry, ib_stop_loss)
                
            elif is_ib_rejection_18 and close > ib_ce_1:
                reversal_confirmation = True
                ib_entry = ib_ce_1
                ib_stop_loss = ib_low_1
                print("reversal confirmation at close below ib ce of 8am, entry, stop_loss: ", ib_entry, ib_stop_loss)
                
            elif is_ib_rejection_1 and close > ib_ce_18:
                reversal_confirmation = True
                ib_entry = ib_ce_18
                ib_stop_loss = ib_low_18
                print("reversal confirmation at close above ib ce of 1am. entry, stop loss: ", ib_entry, ib_stop_loss)
                
            # bearish confirmation
            elif is_ib_rejection_1 and is_above_ib_18:
                reversal_confirmation = True
                if close > ib_high_1:
                    ib_entry = ib_high_1
                    ib_stop_loss = ib_low_1
                elif close > ib_ce_1:
                    ib_entry = ib_ce_1
                    ib_stop_loss = ib_low_1
                print("step4, entry, stop_loss: ", ib_entry, ib_stop_loss)                
            elif is_ib_rejection_1 and is_below_ib_18:
                reversal_confirmation = False
                is_reversal_candidate = True
                print("step5: reversal candidate")
            else:
                reversal_confirmation = False
                print("step6: no IB rules met")

            # final confirmation using smt
            #  allow trade for reversal candidate only when SMT is present
            if is_smt and is_reversal_candidate:
                print("Smt confirmation for reversal candidate, allowing trade")
                reversal_confirmation = True
            # if asia_swept and reversal_confirmation:
            #     print("Ib reversal confirmation: ", reversal_confirmation)
            #     print("asia high swept, allowing trade")
            #     reversal_confirmation = True
            # else:
            #     reversal_confirmation = False
            #     print("asia high not swept, not allowing trade")
            #     print("Ib reversal confirmation: ", reversal_confirmation)
        # allow trade temporarity. implement other killzones and rules later.
        # elif is_displacement:
        #     print("outside london Killzone, but displacement candle detected, allowing trade")
        #     reversal_confirmation = True
        # else:
        #     print("outside london Killzone, no displacement, rejecting trade")
        #     reversal_confirmation = False
        
        # return True
        print("smt, reversal confirmation, candidate: ", is_smt, reversal_confirmation, is_reversal_candidate)
        # return reversal_confirmation or is_reversal_candidate
        candidate.set_ib_entry(ib_entry, ib_stop_loss)
        return reversal_confirmation
    # implement other killzones and rules later
    elif is_ny_am_killzone:
        ib_high_8 = seven_hour_candle_8am["ib_high"]
        ib_low_8 = seven_hour_candle_8am["ib_low"]
        ib_ce_8 = seven_hour_candle_8am["ib_ce"]
        ib_high_1 = seven_hour_candle_1am["ib_high"]
        ib_low_1 = seven_hour_candle_1am["ib_low"]
        ib_ce_1 = seven_hour_candle_1am["ib_ce"]
        
        allow_shorts = True
        allow_longs = True
        print("overnight expansion: ", market_context.overnight_expansion, "exhaustion: ", market_context.exhaustion, "bias: ", market_context.bias )
        if (market_context.overnight_expansion or market_context.exhaustion) and market_context.session_direction == "bearish":
            allow_shorts = False
        elif (market_context.overnight_expansion or market_context.exhaustion) and market_context.session_direction == "bullish":
            allow_longs = False
        print("allow_shorts: ", allow_shorts, "allow_longs: ", allow_longs)

        # look for shorts
        if look_for_shorts:
            # get IB reaction values
            is_below_ib_1 = False
            is_above_ib_1 = False
            is_below_ib_8 = False
            is_above_ib_8 = False
            
            is_ib_rejection_1 = check_ib_rejection(last_closed_candle, ib_high_1, ib_low_1, ib_ce_1, "bearish")
            is_ib_rejection_8 = check_ib_rejection(last_closed_candle, ib_high_8, ib_low_8, ib_ce_8, "bearish")
            
            is_below_ib_8 = below_ib(last_closed_candle, ib_low_8)
            is_above_ib_8 = above_ib(last_closed_candle, ib_high_8)
            is_below_ib_1 = below_ib(last_closed_candle, ib_low_1)
            is_above_ib_1 = above_ib(last_closed_candle, ib_high_1)

            # print ib reaction values
            print("instrument, direction: ", candidate.instrument, "bearish")
            print("is_ib_rejection_8: ", is_ib_rejection_8)
            print("is_ib_rejection_1: ", is_ib_rejection_1)
            print("is_below_ib_8: ", is_below_ib_8)
            print("is_above_ib_8: ", is_above_ib_8)
            print("is_below_ib_1: ", is_below_ib_1)
            print("is_above_ib_1: ", is_above_ib_1)
            print("asia_swept: ", asia_swept)

            # bearish confirmation rules
            if is_ib_rejection_1 and is_ib_rejection_8:
                reversal_confirmation = True
                print("ib_high_1: ", ib_high_1, "ib_high_8: ", ib_high_8)
                if close < ib_low_1:
                    ib_entry = ib_low_1
                    ib_stop_loss = ib_high_1
                elif close < ib_ce_1:
                    ib_entry = ib_ce_1
                    ib_stop_loss = ib_high_1
                elif close < ib_low_8:
                    ib_entry = ib_low_8
                    ib_stop_loss = ib_high_8
                elif close < ib_ce_8:
                    ib_entry = ib_ce_8
                    ib_stop_loss = ib_high_8
                    
                print("step1: strong IB rejection, reversal confirmation")
                print("IB entry: ", ib_entry, "IB stop loss: ", ib_stop_loss)
                
            # manipulation
            elif is_ib_rejection_1 and is_above_ib_8:
                reversal_confirmation = False
                is_reversal_candidate = True
                print("step2: reversal candidate")
            elif is_ib_rejection_1 and is_below_ib_8:
                reversal_confirmation = True
                if close < ib_low_1:
                    ib_entry = ib_low_1
                    ib_stop_loss = ib_high_1
                elif close < ib_ce_1:
                    ib_entry = ib_ce_1
                    ib_stop_loss = ib_high_1
                print("step3, entry, stop_loss: ", ib_entry, ib_stop_loss)
                
            elif is_ib_rejection_1 and close < ib_ce_8:
                reversal_confirmation = True
                ib_entry = ib_ce_8
                ib_stop_loss = ib_high_8
                print("reversal confirmation at close below ib ce of 8am, entry, stop_loss: ", ib_entry, ib_stop_loss)
            
            elif is_ib_rejection_8 and close < ib_ce_1:
                reversal_confirmation = True
                ib_entry = ib_ce_1
                ib_stop_loss = ib_high_1
                print("reversal confirmation at close below ib ce of 1am - 2. entry, SL", ib_entry, ib_stop_loss)
            
            # bearish confirmation
            elif is_ib_rejection_8 and is_below_ib_1:
                reversal_confirmation = True
                if close < ib_low_8:
                    ib_entry = ib_low_8
                    ib_stop_loss = ib_high_8
                elif close < ib_ce_8:
                    ib_entry = ib_ce_8
                    ib_stop_loss = ib_high_8
                print("step4, entry, stop_loss: ", ib_entry, ib_stop_loss)
                
            elif is_ib_rejection_8 and is_above_ib_1:
                reversal_confirmation = False
                is_reversal_candidate = True
                print("step5")
            else:
                reversal_confirmation = False
                print("step6")
            # final confirmation using smt
            #  allow trade for reversal candidate only when SMT is present
            if is_smt and is_reversal_candidate:
                print("Smt confirmation for reversal candidate, not allowing trade in ny am")
                reversal_confirmation = False
                print("is_ny_lunch_time: ", is_ny_lunch_time)
                if is_ny_lunch_time:
                    print("smt + reversal candidate during lunch time = allowing trade")
                    reversal_confirmation = True
                else:
                    print("is_ny_lunch_time: ", is_ny_lunch_time)
                
            if not allow_shorts:
                reversal_confirmation = False
                print("Not in a bearish overnight expansion or exhaustion, rejecting shorts")            
        
        elif look_for_longs:
            # get IB reaction values
            is_below_ib_1 = False
            is_above_ib_1 = False
            is_below_ib_8 = False
            is_above_ib_8 = False
            
            is_ib_rejection_1 = check_ib_rejection(last_closed_candle, ib_high_1, ib_low_1, ib_ce_1, "bullish")
            is_ib_rejection_8 = check_ib_rejection(last_closed_candle, ib_high_8, ib_low_8, ib_ce_8, "bullish")
            
            is_below_ib_8 = below_ib(last_closed_candle, ib_low_8)
            is_above_ib_8 = above_ib(last_closed_candle, ib_high_8)
            is_below_ib_1 = below_ib(last_closed_candle, ib_low_1)
            is_above_ib_1 = above_ib(last_closed_candle, ib_high_1)

            # print ib reaction values
            # print("instrument, direction: ", candidate.instrument, "bullish")
            # print("is_ib_rejection_8: ", is_ib_rejection_8)
            # print("is_ib_rejection_1: ", is_ib_rejection_1)
            # print("is_below_ib_8: ", is_below_ib_8)
            # print("is_above_ib_8: ", is_above_ib_8)
            # print("is_below_ib_1: ", is_below_ib_1)
            # print("is_above_ib_1: ", is_above_ib_1)
            # print("asia_swept: ", asia_swept)

            # bullish confirmation rules
            if is_ib_rejection_1 and is_ib_rejection_8:
                reversal_confirmation = True
                print("ib_high_1: ", ib_high_1, "ib_high_8: ", ib_high_8)
                if close > ib_high_1:
                    ib_entry = ib_high_1
                    ib_stop_loss = ib_low_1
                elif close > ib_ce_1:
                    ib_entry = ib_ce_1
                    ib_stop_loss = ib_low_1
                elif close > ib_high_8:
                    ib_entry = ib_high_8
                    ib_stop_loss = ib_low_8
                elif close > ib_ce_8:
                    ib_entry = ib_ce_8
                    ib_stop_loss = ib_low_8
                    
                print("step1: strong IB rejection, reversal confirmation")
                print("IB entry: ", ib_entry, "IB stop loss: ", ib_stop_loss)
                
            # manipulation
            elif is_ib_rejection_1 and is_below_ib_8:
                reversal_confirmation = False
                is_reversal_candidate = True
                print("step2: reversal candidate")
            elif is_ib_rejection_1 and is_above_ib_8:
                reversal_confirmation = True
                if close > ib_high_1:
                    ib_entry = ib_high_1
                    ib_stop_loss = ib_low_1
                elif close > ib_ce_1:
                    ib_entry = ib_ce_1
                    ib_stop_loss = ib_low_1
                print("step3, entry, stop_loss: ", ib_entry, ib_stop_loss)
                
            elif is_ib_rejection_1 and close > ib_ce_8:
                reversal_confirmation = True
                ib_entry = ib_ce_8
                ib_stop_loss = ib_low_8
                print("reversal confirmation at close below ib ce of 8am, entry, stop_loss: ", ib_entry, ib_stop_loss)
                
            elif is_ib_rejection_8 and close > ib_ce_1:
                reversal_confirmation = True
                ib_entry = ib_ce_1
                ib_stop_loss = ib_low_1
                print("reversal confirmation at close above ib ce of 1am. entry, stop loss: ", ib_entry, ib_stop_loss)
                
            # bearish confirmation
            elif is_ib_rejection_8 and is_above_ib_1:
                reversal_confirmation = True
                if close > ib_high_8:
                    ib_entry = ib_high_8
                    ib_stop_loss = ib_low_8
                elif close > ib_ce_8:
                    ib_entry = ib_ce_8
                    ib_stop_loss = ib_low_8
                print("step4, entry, stop_loss: ", ib_entry, ib_stop_loss)                
            elif is_ib_rejection_8 and is_below_ib_1:
                reversal_confirmation = False
                is_reversal_candidate = True
                print("step5: reversal candidate")
            else:
                reversal_confirmation = False
                print("step6: no IB rules met")
            # final confirmation using smt
            #  allow trade for reversal candidate only when SMT is present
            if is_smt and is_reversal_candidate:
                print("Smt confirmation for reversal candidate, not allowing trade in ny am")
                reversal_confirmation = False
            if not allow_longs:
                reversal_confirmation = False
                print("Not in a bullish overnight expansion or exhaustion, rejecting longs")
        print("smt, reversal confirmation, candidate: ", is_smt, reversal_confirmation, is_reversal_candidate)
        # return reversal_confirmation or is_reversal_candidate
        candidate.set_ib_entry(ib_entry, ib_stop_loss)
        return reversal_confirmation
            
    elif is_post_london_killzone:
        print("window trade: ", "post london killzone")
        allow_longs = filter_longs_london(look_for_longs, session_direction, atr_usage, is_smt)
        allow_shorts = filter_shorts_london(look_for_shorts, session_direction, atr_usage, is_smt)
        if look_for_longs and allow_longs:
            reversal_confirmation = True
        if look_for_shorts and allow_shorts:
            reversal_confirmation = True
        return reversal_confirmation
    elif is_ny_lunch_time:
        # capture major reversal, skip retracements
        if candidate.ob_data is not None:
            if candidate.ob_data["structure_break"] and candidate.ob_data["strong_body_displacement"]:
                reversal_confirmation = True
        # block setups outside structures
        reversal_confirmation = False
        return reversal_confirmation
    else:
        print("window trade: ", "no window")
        print("inside last: ", candidate.instrument, candidate.sweep_and_ob_ce_confirmed)
        print("structure break: ", candidate.ob_data["structure_break"] if candidate.ob_data is not None else None, "strong_body_displacement: ", candidate.ob_data["strong_body_displacement"] if candidate.ob_data is not None else None)
        print("ob body range: ", candidate.ob_data["ob_body_range"] if candidate.ob_data is not None else None)
        print("market direction: ", market_context.session_direction)
        allow_shorts = True
        allow_longs = True
        if market_context.session_direction == "bearish" and market_context.atr_usage > 0.9:
            allow_shorts = False
            print("not allowing shorts as atr > 0.9 and direction is bearish")
        elif market_context.session_direction == "bullish" and market_context.atr_usage > 0.9:
            allow_longs = False
            print("not allowing longs as atr > 0.9 and direction is bullish")
        elif market_context.session_direction == "bearish" and market_context.atr_usage < 0.9:
            allow_longs = False

            print("not allowing longs as atr < 0.9 and direction is bearish")
        elif market_context.session_direction == "bullish" and market_context.atr_usage < 0.9:
            allow_shorts = False
            # check again, candidate is beind accessed after the reversal_confirmation is returned
            candidate.invalidate()
            print("not allowing shorts as atr < 0.9 and direction is bullish. resetting candidate")
        # TODO: integrate SMT
        # if short trade and bullish smt, dont allow trade and viceversa
        if candidate.sweep_and_ob_ce_confirmed:
            reversal_confirmation = True
            print("aksnkdna")
        elif candidate.sweep_and_ob_confirmed:
            if candidate.ob_data is not None:
                if candidate.ob_data["structure_break"] and candidate.ob_data["ob_body_range"] > 0.5:
                    reversal_confirmation = True
                    print("lklkl")
        elif candidate.ob_data is not None:
            if candidate.ob_data["structure_break"] and candidate.ob_data["strong_body_displacement"]:
                reversal_confirmation = True
                print("aksnkdnaasdadasdas")
            else:
                print("ob data not none, structure break: ", candidate.ob_data["structure_break"], "strong body displacement: ", candidate.ob_data["strong_body_displacement"])
        else:
            print("none+none")
        if look_for_longs and not allow_longs:
            print("market exhauted, not allowing longs")
            reversal_confirmation = False
        if look_for_shorts and not allow_shorts:
            print("market exhauted, not allowing shorts")
            reversal_confirmation = False
        # return reversal_confirmation
        return False
    print("final return: ", reversal_confirmation)
    return reversal_confirmation