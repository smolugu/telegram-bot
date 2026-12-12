from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from framework.state.weekly_state import get_latest_weekly_fvg
from helpers.enums import AuctionPhaseEnums, GroupEnums, MarketPhaseEnums, StructurePhaseEnums


class LondonMarketContext:

    def __init__(self, instrument, ib_18 = None):
        
        self.instrument = instrument
        self.ib_18 = ib_18 or {}
        self.ib_2 = {}
        self.ib_1 = {}
        self.directional_mode = None

        self.execution_state = {
            "rocket_triggered": False,
            "rocket_completed": False,
            "flush_triggered": False,
            "flush_completed": False,
            "auction_direction": None,     # bullish | bearish
            "auction_locked": False,
            "delivery_complete": False,
        }


        # -------- STRUCTURE --------
        self.structure = {
            "name": None,
            "group": None,
            "category": None,
            "market_phase": None,
            "is_compression": False,
            "is_compression_resolution": False,
            "is_strong_compression": False,
            "range_high_swept": False,
            "range_low_swept": False,
            "compression_strength": None,
            "compression_state": {
                "first_sweep": None,      # "high" | "low"
                "second_sweep": None,     # "high" | "low"
                "compression_resolved": False,
                "is_fresh_compression_resolution": False,
                "compression_partially_resolved": False,
            },
            "compression_high": None,
            "compression_low": None,
            "compressison_ce": None,
            "range_high": None,
            "range_low": None,
            "range_ce": None,
            "equilibrium_high": None,
            "equilibrium_low": None,
            "equilibrium_ce": None,   
            "mitigation_level": None,
            "ib_direction_8": None,
            "is_ib_strong_body": False,
            "ib_body_range": None,

            "position_vs_18": None,
            "ib_relationship": None,
            "overlap_type": None,
            "compression": False,
            "is_strong_compression": False,
            "range_high": None,
            "range_low": None,
            "ib_direction_1": None,
            "is_strong_body": False,
            "ib_body_range": None,
            "engulfing_deep_retracement": False,
            "pattern": None
        }

        # -------- SWEEP --------
        self.sweep = {
            "side": None,
            "time": None,
            "tier": None,
            "is_external": False,
            "count": 0,
            "count_low": 0,
            "count_high": 0,
            "inducement_level_high": None,
            "inducement_level_low": None,
            "is_smt_low": False,
            "sweeper_low": None,
            "is_smt_high": False,
            "sweeper_high": None
        }

        # -------- ACCEPTANCE --------
        self.acceptance = {
            "status": None,
            "held_outside": False
        }

        # -------- PHASE --------
        self.phase = "init"

    # =========================================
    # 1. UPDATE 1AM IB STRUCTURE
    # =========================================
    def set_18_1am_ibs(self, ib_18, ib_1, session_high, session_low):
        # seven_hour_candle_6pm = seven_hour_builder_candles["6PM"].values()
        # seven_hour_candle_1am = seven_hour_builder_candles["1AM"].values()
        # print("seven_hour_candle_6pm: ", ib_18x)
        # print("seven_hour_candle_1am: ", ib_1x)
        self.ib_18["high"] = ib_18["ib_high"]
        
        self.ib_18["low"] = ib_18["ib_low"]
        self.ib_18["ce"] = ib_18["ib_ce"]
        self.ib_1["high"] = ib_1["ib_high"]
        self.ib_1["low"] = ib_1["ib_low"]
        self.ib_1["ce"] = ib_1["ib_ce"]
        self.ib_1["open"] = ib_1["ib_open"]
        self.ib_1["close"] = ib_1["ib_close"]
        self.update_ib_relationships(session_high, session_low)
    
    def set_2am_ib(self, last_closed):
        self.ib_2["high"] = last_closed.high
        self.ib_2["low"] = last_closed.low
        self.ib_2["ce"] = (last_closed.high + last_closed.low) / 2
        self.ib_2["open"] = last_closed.open
        self.ib_2["close"] = last_closed.close
        self.ib_2["direction"] = "bullish" if last_closed.open < last_closed.close else "bearish"

    def update_ib_relationships(self, session_high, session_low):
        ib18_high = self.ib_18["high"]
        ib18_low = self.ib_18["low"]

        ib1_high = self.ib_1["high"]
        ib1_low = self.ib_1["low"]
        ib1_open = self.ib_1["open"]
        ib1_close = self.ib_1["close"]

        body = abs(ib1_close - ib1_open)
        range_ = ib1_high - ib1_low
        is_strong_body = body/range_ > 0.75
        ib_body_range = body/range_
        self.structure["ib_direction_1"] = "bullish" if ib1_open < ib1_close else "bearish"
        self.structure["is_strong_body"] = is_strong_body
        self.structure["ib_body_range"] = ib_body_range
        print("ib1_high, ib18_high: ", ib1_high, ib18_high)
        print("ib1_low, ib18_low: ", ib1_low, ib18_low)
        # -----------------------------------
        # 1. INSIDE → compression
        # -----------------------------------
        if ib1_high <= ib18_high and ib1_low >= ib18_low:
            print("Ib relationship: ib1 inside ib18")
            self.structure["name"] = "compression"
            self.structure["group"] = GroupEnums.COMPRESSION
            self.structure["structure_phase"] = StructurePhaseEnums.COMPRESSION
            self.structure["category"]= "compression"
            self.structure["market_phase"]= MarketPhaseEnums.COMPRESSION
            self.structure["is_compression"]= True
            self.structure["ib_relationship"] = "inside"
            self.structure["compression"] = True
            self.structure["is_strong_compression"] = True
            self.structure["compression_high"] = ib18_high
            self.structure["compression_low"] = ib18_low
            self.structure["compression_ce"] = (ib18_high + ib18_low) / 2
            self.structure["range_high"] = session_high
            self.structure["range_low"] = session_low
            self.structure["range_ce"] = (session_high + session_low ) / 2

        # -----------------------------------
        # 2. ENGULFING → expansion happened
        # -----------------------------------
        elif ib1_high > ib18_high and ib1_low < ib18_low:
            print("Ib relationship: ib1 engulfs ib18")
            self.structure["name"] = "decompression"
            self.structure["group"] = GroupEnums.DECOMPRESSION
            self.structure["category"]= "decompression"
            self.structure["market_phase"] = MarketPhaseEnums.DECOMPRESSION
            self.structure["structure_phase"] = StructurePhaseEnums.MIGRATION
            self.structure["auction_phase"] = AuctionPhaseEnums.EARLY_EXPANSION
            self.structure["compression"] = False
            self.structure["ib_relationship"] = "engulfing"
            self.structure["compression_high"] = ib18_high
            self.structure["compression_low"] = ib18_low
            

            self.structure["range_high"] = ib1_high
            self.structure["range_low"] = ib1_low
            self.structure["range_ce"] = (ib1_high + ib1_low) / 2

        # -----------------------------------
        # 3. ABOVE → directional bullish
        # -----------------------------------
        elif ib1_low > ib18_high:
            print("Ib relationship: ib1 above ib18")
            self.structure["name"] = "bullish_migration"
            self.structure["ib_relationship"] = "above_18"
            self.structure["compression"] = False

            self.structure["range_high"] = ib1_high
            self.structure["range_low"] = ib1_low

        # -----------------------------------
        # 4. BELOW → directional bearish
        # -----------------------------------
        elif ib1_high < ib18_low:
            print("Ib relationship: ib1 below ib18")
            self.structure["name"] = "bearish_migration"
            self.structure["ib_relationship"] = "below_18"
            self.structure["compression"] = False
            
            self.structure["range_high"] = ib1_high
            self.structure["range_low"] = ib1_low

        # -----------------------------------
        # 5. PARTIAL OVERLAP (true overlap)
        # -----------------------------------
        elif (
            (ib1_high > ib18_high and ib1_low < ib18_high and ib1_low > ib18_low)
            
        ):
            print("Ib relationship: partial overlap")
            self.structure["name"] = "bullish_overlap"
            self.structure["ib_relationship"] = "partial_overlap"
            self.structure["overlap_type"] = "bearish" if ib1_low < ib18_low else "bullish"

            # treat as weak compression
            self.structure["compression"] = True
            self.structure["is_strong_compression"] = False
            self.structure["compression_high"] = ib1_high
            self.structure["compression_low"] = ib18_low

            self.structure["range_high"] = ib1_high
            self.structure["range_low"] = ib18_low
        elif (
            (ib1_low < ib18_low and ib1_high > ib18_low and ib1_high < ib18_high)
        ):
            print("Ib relationship: partial overlap")
            self.structure["name"] = "bearish_overlap"
            self.structure["ib_relationship"] = "partial_overlap"
            self.structure["overlap_type"] = "bearish" if ib1_low < ib18_low else "bullish"

            # treat as weak compression
            self.structure["compression"] = True
            self.structure["is_strong_compression"] = False
            self.structure["compression_high"] = ib18_high
            self.structure["compression_low"] = ib1_low

            self.structure["range_high"] = ib18_high
            self.structure["range_low"] = ib1_low
        self.directional_mode = self.structure["ib_relationship"] in ["above_18", "below_18"]

    # =========================================
    # 2. POSITION RELATIVE TO IB
    # =========================================
    def update_position(self, candle):
        close = candle.close
        # print("ib_18 xyz: ", self.instrument, "|",  self.ib_18)
        if close > self.ib_18["high"]:
            self.structure["position_vs_18"] = "above"
        elif close < self.ib_18["low"]:
            self.structure["position_vs_18"] = "below"
        else:
            # print("insidexxx")
            self.structure["position_vs_18"] = "inside"

    # =========================================
    # 3. DETECT SWEEP
    # =========================================
    def detect_sweep(self, candle, levels):
        """
        levels = {
            "pdh": value, "pdl": value,
            "asia_high": value, "asia_low": value }
        """

        high = candle.high
        low = candle.low

        # -------------------------
        # SELL-SIDE SWEEP
        # -------------------------
        if self.structure["range_low"] is None or self.structure["range_high"] is None:
            print("range has None values")
        elif low < self.structure["range_low"]:
            self.sweep["side"] = "sell_side"
            self.sweep["time"] = candle.timestamp
            if self.sweep['count_low'] == 0:
                self.sweep["count_low"] += 1
                self.sweep["count"] += 1
                self.sweep["inducement_level_low"] = low
                
            elif low < self.sweep["inducement_level_low"]:
                self.sweep["count_low"] += 1
                self.sweep["count"] += 1
                self.sweep["inducement_level_low"] = low

            # Priority check
            # print("levels: ", levels)
            if levels.get("pdl") and low < levels["pdl"]["price"]:
                self.sweep["level"] = "pdl"
                self.sweep["tier"] = 1
                self.sweep["is_external"] = True

            elif levels.get("asia_low") and low < levels["asia_low"]["price"]:
                self.sweep["level"] = "asia_low"
                self.sweep["tier"] = 2
                self.sweep["is_external"] = True

            else:
                self.sweep["level"] = "internal"
                self.sweep["tier"] = 3
                self.sweep["is_external"] = False

        # -------------------------
        # BUY-SIDE SWEEP
        # -------------------------
        elif high > self.structure["range_high"]:
            self.sweep["side"] = "buy_side"
            self.sweep["time"] = candle.timestamp
            if self.sweep['count_high'] == 0:
                self.sweep["count_high"] += 1
                self.sweep["inducement_level_high"] = high

            elif high > self.sweep["inducement_level_high"]:
                self.sweep["count_high"] += 1
                self.sweep["inducement_level_high"] = high
            

            if levels.get("pdh") and high > levels["pdh"]["price"]:
                self.sweep["level"] = "pdh"
                self.sweep["tier"] = 1
                self.sweep["is_external"] = True

            elif levels.get("asia_high") and high > levels["asia_high"]["price"]:
                self.sweep["level"] = "asia_high"
                self.sweep["tier"] = 2
                self.sweep["is_external"] = True

            else:
                self.sweep["level"] = "internal"
                self.sweep["tier"] = 3
                self.sweep["is_external"] = False

    # =========================================
    # 4. ACCEPTANCE LOGIC
    # =========================================
    def update_acceptance(self, candle):
        close = candle.close

        if self.sweep["side"] == "sell_side":
            if close < self.structure["range_low"]:
                self.acceptance["status"] = "accepted"
                self.acceptance["held_outside"] = True
            else:
                self.acceptance["status"] = "rejected"

        
        elif self.sweep["side"] == "buy_side":
            if close > self.structure["range_high"]:
                self.acceptance["status"] = "accepted"
                self.acceptance["held_outside"] = True
            else:
                self.acceptance["status"] = "rejected"
        
        # update deep retracement flag for engulfing Ib
        if self.structure["ib_relationship"] == "engulfing" and self.structure["ib_direction_1"] == "bullish":
            self.structure["engulfing_deep_retracement"] = close < self.ib_1["ce"]
            self.phase = "recompression"
        elif self.structure["ib_relationship"] == "engulfing" and self.structure["ib_direction_1"] == "bearish":
            self.structure["engulfing_deep_retracement"] = close > self.ib_1["ce"]
            self.phase = "recompression"


    # =========================================
    # 5. DETERMINE MARKET PHASE
    #  TODO: need review
    # =========================================
    def update_phase(self):
        if self.structure["compression"] and self.sweep["count"] == 0:
            self.phase = "compression"

        elif self.sweep["count"] == 1 and self.acceptance["status"] == "rejected":
            self.phase = "inducement"

        elif self.acceptance["status"] == "accepted":
            if self.sweep["count"] == 1:
                self.phase = "expansion"
            else:
                self.phase = "trend"

        elif self.sweep["count"] >= 2 and self.acceptance["status"] == "rejected":
            self.phase = "recompression"
        
    
        if self.sweep["tier"] == 1 and self.acceptance["status"] == "rejected":
            self.phase = "high_confidence_reversal"

    # =========================================
    # 6. MAIN UPDATE PER 30M CANDLE
    # =========================================
    def update(self, candle, levels):
        self.update_position(candle)
        self.detect_sweep(candle, levels)
        self.update_acceptance(candle)
        self.update_phase()
        self.update_compression_state(levels)
        # self.update_pattern()

    def update_market_phase(self, weekly_state, last_closed_timestamp):
        print("updating market context")
        latest_fvg = get_latest_weekly_fvg(weekly_state)

        if latest_fvg is None:
            print("no latest fvg")
            return

        fvg = latest_fvg["fvg"]
        fvg_timestamp = fvg["timestamp"] + timedelta(minutes=60)
        print("fvg_timestamp: ", fvg_timestamp)
        ny_tz = ZoneInfo("America/New_York")
        
        # Ensure timestamp is in New York time
        if fvg_timestamp.tzinfo is None:
            raise ValueError("FVG timestamp must be timezone-aware")

        fvg_timestamp = fvg_timestamp.astimezone(ny_tz)
        # now = datetime.now(ny_tz)
        print("fvg_date: ", fvg_timestamp.date())
        print("now date: ", last_closed_timestamp.date())
        # FVG must be formed today, at or after 2 AM
        print("fvg >2 : ", fvg_timestamp.time() >= time(2, 0))
        if not (
            fvg_timestamp.date() == last_closed_timestamp.date() and 
            fvg_timestamp.time() >= time(2, 0)
        ):
            print("fvg not after 2")
            return

        if self.structure["name"] == "decompression":
            if latest_fvg["type"] == "bullish_fvg":
                print("xaa")
                self.structure["market_phase"] = MarketPhaseEnums.BULLISH_EXPANSION

            elif latest_fvg["type"] == "bearish_fvg":
                print("xbb")
                self.structure["market_phase"] = MarketPhaseEnums.BEARISH_EXPANSION
        
        if self.structure["name"] == "compression":
            if self.structure["compression_state"]["compression_partially_resolved"]:
                if latest_fvg["type"] == "bullish_fvg":
                    print("xaa 1")
                    self.structure["market_phase"] = MarketPhaseEnums.BULLISH_EXPANSION
    
                elif latest_fvg["type"] == "bearish_fvg":
                    print("xbb 1")
                    self.structure["market_phase"] = MarketPhaseEnums.BEARISH_EXPANSION


    
    # =========================================
    # 7. ON-DEMAND IB REACTION CHECK (BULLISH)
    # =========================================
    
    def check_bullish_ib_reaction(self, candle):
        return {
            "ib_18": self._bullish_rejection(candle, self.ib_18),
            "ib_1": self._bullish_rejection(candle, self.ib_1) if self.ib_1 else None
        }

    # -----------------------------------------
    # bullish rejection logic:
    # -----------------------------------------
    def _bullish_rejection(self, candle, ib):
        """
        Detect bullish rejection at IB levels using:
        LOW interaction + CLOSE confirmation
        """

        low = candle["low"]
        close = candle["close"]

        ib_high = ib["high"]
        ib_low = ib["low"]
        ib_ce = (ib_high + ib_low) / 2

        result = {
            "reject_low": False,
            "reject_ce": False,
            "reject_high": False,
            "strongest": None,
            "position": None
        }

        # -------------------------
        # POSITION
        # -------------------------
        if close > ib_high:
            result["position"] = "above"
        elif close < ib_low:
            result["position"] = "below"
        else:
            result["position"] = "inside"

        # -------------------------
        # BULLISH REJECTION LOGIC
        # -------------------------

        # Reject LOW
        if low <= ib_low and close > ib_low:
            result["reject_low"] = True

        # Reject CE
        if low <= ib_ce and close > ib_ce:
            result["reject_ce"] = True

        # Reject HIGH (reclaim)
        if low <= ib_high and close > ib_high:
            result["reject_high"] = True

        # -------------------------
        # STRONGEST SIGNAL PRIORITY
        # -------------------------
        if result["reject_low"]:
            result["strongest"] = "low"
        elif result["reject_ce"]:
            result["strongest"] = "ce"
        elif result["reject_high"]:
            result["strongest"] = "high"

        return result
    
    # -----------------------------------------
    # bearish rejection logic:
    # -----------------------------------------
    def _bearish_rejection(self, candle, ib):
        """
        Detect bearish rejection at IB levels using:
        LOW interaction + CLOSE confirmation
        """

        high = candle["high"]
        close = candle["close"]

        ib_high = ib["high"]
        ib_low = ib["low"]
        ib_ce = (ib_high + ib_low) / 2

        result = {
            "reject_low": False,
            "reject_ce": False,
            "reject_high": False,
            "strongest": None,
            "position": None
        }

        # -------------------------
        # POSITION
        # -------------------------
        if close > ib_high:
            result["position"] = "above"
        elif close < ib_low:
            result["position"] = "below"
        else:
            result["position"] = "inside"

        # -------------------------
        # BEARISH REJECTION LOGIC
        # -------------------------

        # Reject LOW
        if high >= ib_low and close < ib_low:
            result["reject_low"] = True

        # Reject CE
        if high >= ib_ce and close < ib_ce:
            result["reject_ce"] = True

        # Reject HIGH (reclaim)
        if high >= ib_high and close < ib_high:
            result["reject_high"] = True

        # -------------------------
        # STRONGEST SIGNAL PRIORITY
        # -------------------------
        if result["reject_low"]:
            result["strongest"] = "low"
        elif result["reject_ce"]:
            result["strongest"] = "ce"
        elif result["reject_high"]:
            result["strongest"] = "high"

        return result
    


    # =========================================
    # 7. Compression state
    # =========================================
    def update_compression_state(self, liquidity_level):
        # if the last closed candle sweeps both sides, we need which one swept first
        if liquidity_level["cr1am_high"]["swept"] and not liquidity_level["cr1am_low"]["swept"]:
            self.structure["compression_state"]["first_sweep"] = "high"
            self.structure["compression_state"]["compression_partially_resolved"] = True
        elif not liquidity_level["cr1am_high"]["swept"] and liquidity_level["cr1am_low"]["swept"]:
            self.structure["compression_state"]["first_sweep"] = "low"
            self.structure["compression_state"]["compression_partially_resolved"] = True
        elif liquidity_level["cr1am_high"]["swept"] and liquidity_level["cr1am_low"]["swept"]:
            first_sweep_high = liquidity_level["cr1am_high"]["timestamp"] < liquidity_level["cr1am_low"]["timestamp"]
            self.structure["compression_state"]["first_sweep"] = "high" if first_sweep_high else "low"
            self.structure["compression_state"]["second_sweep"] = "low" if first_sweep_high else "high"
            if not self.structure["compression_state"]["compression_resolved"]:
                self.structure["compression_state"]["compression_resolved"] = True
                self.structure["compression_state"]["compression_partially_resolved"] = True
                self.structure["compression_state"]["is_fresh_compression_resolution"] = True                
            else:
                self.structure["compression_state"]["is_fresh_compression_resolution"] = False
    # =========================================
    # Compression Data
    # =========================================
    def get_compression_data(self):
        is_compression = False
        compression_range = {"high": None, "low": None}
        is_compression = self.structure["compression"] or self.phase == "recompression"
        compression_range["high"] = self.structure["range_high"]
        compression_range["low"] = self.structure["range_low"]

        return is_compression, compression_range, self.sweep
    # =========================================
    # DEBUG / OUTPUT
    # =========================================
    def summary(self):
        return {
            "phase": self.phase,
            "structure": self.structure,
            "sweep": self.sweep,
            "acceptance": self.acceptance
        }

class LondonMarketContextES:

    def __init__(self, instrument, ib_18 = {}):
        
        self.instrument = instrument
        self.ib_18 = ib_18
        self.ib_2 = {}
        self.ib_1 = {}
        self.directional_mode = None


        # -------- STRUCTURE --------
        self.structure = {
            "position_vs_18": None,
            "ib_relationship": None,
            "compression": False,
            "is_strong_compression": False,
            "range_high": None,
            "range_low": None,
            "ib_direction_1": None,
            "is_strong_body": False,
            "ib_body_range": None,
            "engulfing_deep_retracement": False
        }

        # -------- SWEEP --------
        self.sweep = {
            "side": None,
            "time": None,
            "tier": None,
            "is_external": False,
            "count": 0,
            "count_low": 0,
            "count_high": 0,
            "inducement_level_high": None,
            "inducement_level_low": None,
            "is_smt_low": False,
            "sweeper_low": None,
            "is_smt_high": False,
            "sweeper_high": None
        }

        # -------- ACCEPTANCE --------
        self.acceptance = {
            "status": None,
            "held_outside": False
        }

        # -------- PHASE --------
        self.phase = "init"

    
    def set_2am_ib(self, last_closed):
        self.ib_2["high"] = last_closed["high"]
        self.ib_2["low"] = last_closed["low"]
        self.ib_2["ce"] = (last_closed["high"] + last_closed["low"]) / 2
        self.ib_2["open"] = last_closed["open"]
        self.ib_2["close"] = last_closed["close"]
        self.ib_2["direction"] = "bullish" if last_closed["open"] < last_closed["close"] else "bearish"

    def update_ib_relationships(self):
        ib18_high = self.ib_18["high"]
        ib18_low = self.ib_18["low"]

        ib1_high = self.ib_1["high"]
        ib1_low = self.ib_1["low"]
        ib1_open = self.ib_1["open"]
        ib1_close = self.ib_1["close"]
        body = abs(ib1_close - ib1_open)
        range_ = ib1_high - ib1_low
        is_strong_body = body/range_ > 0.75
        ib_body_range = body/range_

        # -----------------------------------
        # 1. INSIDE → compression
        # -----------------------------------
        if ib1_high <= ib18_high and ib1_low >= ib18_low:
            self.structure["ib_relationship"] = "inside"
            self.structure["compression"] = True
            self.structure["is_strong_compression"] = True

            self.structure["range_high"] = ib18_high
            self.structure["range_low"] = ib18_low

        # -----------------------------------
        # 2. ENGULFING → expansion happened
        # -----------------------------------
        elif ib1_high > ib18_high and ib1_low < ib18_low:
            self.structure["ib_relationship"] = "engulfing"
            self.structure["compression"] = False

            self.structure["range_high"] = ib1_high
            self.structure["range_low"] = ib1_low
            self.structure["ib_direction_1"] = "bullish" if ib1_open < ib1_close else "bearish"
            self.structure["is_strong_body"] = is_strong_body
            self.structure["ib_body_range"] = ib_body_range

        # -----------------------------------
        # 3. ABOVE → directional bullish
        # -----------------------------------
        elif ib1_low > ib18_high:
            self.structure["ib_relationship"] = "above_18"
            self.structure["compression"] = False

            self.structure["range_high"] = ib1_high
            self.structure["range_low"] = ib1_low

        # -----------------------------------
        # 4. BELOW → directional bearish
        # -----------------------------------
        elif ib1_high < ib18_low:
            self.structure["ib_relationship"] = "below_18"
            self.structure["compression"] = False
            

            self.structure["range_high"] = ib1_high
            self.structure["range_low"] = ib1_low

        # -----------------------------------
        # 5. PARTIAL OVERLAP (true overlap)
        # -----------------------------------
        else:
            self.structure["ib_relationship"] = "partial_overlap"

            # treat as weak compression
            self.structure["compression"] = True
            self.structure["is_strong_compression"] = False

            self.structure["range_high"] = max(ib18_high, ib1_high)
            self.structure["range_low"] = min(ib18_low, ib1_low)
        self.directional_mode = self.structure["ib_relationship"] in ["above_18", "below_18"]

    # =========================================
    # 2. POSITION RELATIVE TO IB
    # =========================================
    def update_position(self, candle):
        close = candle["close"]
        print("ib_18: ", self.instrument, "|",  self.ib_18)
        if close > self.ib_18["high"]:
            self.structure["position_vs_18"] = "above"
        elif close < self.ib_18["low"]:
            self.structure["position_vs_18"] = "below"
        else:
            print("insidexxx")
            self.structure["position_vs_18"] = "inside"

    # =========================================
    # 3. DETECT SWEEP
    # =========================================
    def detect_sweep(self, candle, levels):
        """
        levels = {
            "pdh": value, "pdl": value,
            "asia_high": value, "asia_low": value }
        """

        high = candle["high"]
        low = candle["low"]

        # -------------------------
        # SELL-SIDE SWEEP
        # -------------------------
        if low < self.structure["range_low"]:
            self.sweep["side"] = "sell_side"
            self.sweep["time"] = candle.timestamp
            if self.sweep['count_low'] == 0:
                self.sweep["count_low"] += 1
                self.sweep["count"] += 1
                self.sweep["inducement_level_low"] = low
                
            elif low < self.sweep["inducement_level_low"]:
                self.sweep["count_low"] += 1
                self.sweep["count"] += 1
                self.sweep["inducement_level_low"] = low

            # # Priority check
            # print("levels: ", levels)
            if levels.get("pdl") and low < levels["pdl"]["price"]:
                self.sweep["level"] = "pdl"
                self.sweep["tier"] = 1
                self.sweep["is_external"] = True

            elif levels.get("asia_low") and low < levels["asia_low"]["price"]:
                self.sweep["level"] = "asia_low"
                self.sweep["tier"] = 2
                self.sweep["is_external"] = True

            else:
                self.sweep["level"] = "internal"
                self.sweep["tier"] = 3
                self.sweep["is_external"] = False

        # -------------------------
        # BUY-SIDE SWEEP
        # -------------------------
        elif high > self.structure["range_high"]:
            self.sweep["side"] = "buy_side"
            self.sweep["time"] = candle.timestamp
            if self.sweep['count_high'] == 0:
                self.sweep["count_high"] += 1
                self.sweep["inducement_level_high"] = high

            elif high > self.sweep["inducement_level_high"]:
                self.sweep["count_high"] += 1
                self.sweep["inducement_level_high"] = high
            

            if levels.get("pdh") and high > levels["pdh"]["price"]:
                self.sweep["level"] = "pdh"
                self.sweep["tier"] = 1
                self.sweep["is_external"] = True

            elif levels.get("asia_high") and high > levels["asia_high"]["price"]:
                self.sweep["level"] = "asia_high"
                self.sweep["tier"] = 2
                self.sweep["is_external"] = True

            else:
                self.sweep["level"] = "internal"
                self.sweep["tier"] = 3
                self.sweep["is_external"] = False

    # =========================================
    # 4. ACCEPTANCE LOGIC
    # =========================================
    def update_acceptance(self, candle):
        close = candle["close"]

        if self.sweep["side"] == "sell_side":
            if close < self.structure["range_low"]:
                self.acceptance["status"] = "accepted"
                self.acceptance["held_outside"] = True
            else:
                self.acceptance["status"] = "rejected"

        
        elif self.sweep["side"] == "buy_side":
            if close > self.structure["range_high"]:
                self.acceptance["status"] = "accepted"
                self.acceptance["held_outside"] = True
            else:
                self.acceptance["status"] = "rejected"
        
        # update deep retracement flag for engulfing Ib
        if self.structure["ib_relationship"] == "engulfing" and self.structure["ib_direction_1"] == "bullish":
            self.structure["engulfing_deep_retracement"] = close < self.ib_1["ce"]
            self.phase = "recompression"
        elif self.structure["ib_relationship"] == "engulfing" and self.structure["ib_direction_1"] == "bearish":
            self.structure["engulfing_deep_retracement"] = close > self.ib_1["ce"]
            self.phase = "recompression"


    # =========================================
    # 5. DETERMINE MARKET PHASE
    #  TODO: need review
    # =========================================
    def update_phase(self):
        if self.structure["compression"] and self.sweep["count"] == 0:
            self.phase = "compression"

        elif self.sweep["count"] == 1 and self.acceptance["status"] == "rejected":
            self.phase = "inducement"

        elif self.acceptance["status"] == "accepted":
            if self.sweep["count"] == 1:
                self.phase = "expansion"
            else:
                self.phase = "trend"

        elif self.sweep["count"] >= 2 and self.acceptance["status"] == "rejected":
            self.phase = "recompression"
        
    
        if self.sweep["tier"] == 1 and self.acceptance["status"] == "rejected":
            self.phase = "high_confidence_reversal"

    # =========================================
    # 6. MAIN UPDATE PER 30M CANDLE
    # =========================================
    def update(self, candle, levels):
        self.update_position(candle)
        self.detect_sweep(candle, levels)
        self.update_acceptance(candle)
        self.update_phase()

    
    # =========================================
    # 7. ON-DEMAND IB REACTION CHECK (BULLISH)
    # =========================================
    
    def check_bullish_ib_reaction(self, candle):
        return {
            "ib_18": self._bullish_rejection(candle, self.ib_18),
            "ib_1": self._bullish_rejection(candle, self.ib_1) if self.ib_1 else None
        }

    # -----------------------------------------
    # bullish rejection logic:
    # -----------------------------------------
    def _bullish_rejection(self, candle, ib):
        """
        Detect bullish rejection at IB levels using:
        LOW interaction + CLOSE confirmation
        """

        low = candle["low"]
        close = candle["close"]

        ib_high = ib["high"]
        ib_low = ib["low"]
        ib_ce = (ib_high + ib_low) / 2

        result = {
            "reject_low": False,
            "reject_ce": False,
            "reject_high": False,
            "strongest": None,
            "position": None
        }

        # -------------------------
        # POSITION
        # -------------------------
        if close > ib_high:
            result["position"] = "above"
        elif close < ib_low:
            result["position"] = "below"
        else:
            result["position"] = "inside"

        # -------------------------
        # BULLISH REJECTION LOGIC
        # -------------------------

        # Reject LOW
        if low <= ib_low and close > ib_low:
            result["reject_low"] = True

        # Reject CE
        if low <= ib_ce and close > ib_ce:
            result["reject_ce"] = True

        # Reject HIGH (reclaim)
        if low <= ib_high and close > ib_high:
            result["reject_high"] = True

        # -------------------------
        # STRONGEST SIGNAL PRIORITY
        # -------------------------
        if result["reject_low"]:
            result["strongest"] = "low"
        elif result["reject_ce"]:
            result["strongest"] = "ce"
        elif result["reject_high"]:
            result["strongest"] = "high"

        return result
    
    # -----------------------------------------
    # bearish rejection logic:
    # -----------------------------------------
    def _bearish_rejection(self, candle, ib):
        """
        Detect bearish rejection at IB levels using:
        LOW interaction + CLOSE confirmation
        """

        high = candle["high"]
        close = candle["close"]

        ib_high = ib["high"]
        ib_low = ib["low"]
        ib_ce = (ib_high + ib_low) / 2

        result = {
            "reject_low": False,
            "reject_ce": False,
            "reject_high": False,
            "strongest": None,
            "position": None
        }

        # -------------------------
        # POSITION
        # -------------------------
        if close > ib_high:
            result["position"] = "above"
        elif close < ib_low:
            result["position"] = "below"
        else:
            result["position"] = "inside"

        # -------------------------
        # BEARISH REJECTION LOGIC
        # -------------------------

        # Reject LOW
        if high >= ib_low and close < ib_low:
            result["reject_low"] = True

        # Reject CE
        if high >= ib_ce and close < ib_ce:
            result["reject_ce"] = True

        # Reject HIGH (reclaim)
        if high >= ib_high and close < ib_high:
            result["reject_high"] = True

        # -------------------------
        # STRONGEST SIGNAL PRIORITY
        # -------------------------
        if result["reject_low"]:
            result["strongest"] = "low"
        elif result["reject_ce"]:
            result["strongest"] = "ce"
        elif result["reject_high"]:
            result["strongest"] = "high"

        return result
    

    # =========================================
    # Compression Data
    # =========================================
    def get_compression_data(self):
        is_compression = False
        compression_range = {"high": None, "low": None}
        is_compression = self.structure["compression"] or self.phase == "recompression"
        compression_range["high"] = self.structure["range_high"]
        compression_range["low"] = self.structure["range_low"]

        return is_compression, compression_range, self.sweep
    # =========================================
    # DEBUG / OUTPUT
    # =========================================
    def summary(self):
        return {
            "phase": self.phase,
            "structure": self.structure,
            "sweep": self.sweep,
            "acceptance": self.acceptance
        }