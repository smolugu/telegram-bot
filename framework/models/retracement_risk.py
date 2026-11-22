from datetime import timezone, timedelta
from enum import StrEnum

from framework.models.mss_detection import find_bearish_mss_level_swing_points, find_bullish_mss_level_swing_points

class MSSStatus(StrEnum):
    CONFIRMED = "confirmed"
    WICKED = "wicked"
    UNTOUCHED = "untouched"


class RetracementRisk(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"




def find_bullish_inversion_level(candles, timeframe):
    if len(candles) < 3:
        return None

    candles = sorted(candles, key=lambda c: c.timestamp)

    # Identify the most recent bearish FVG
    bearish_fvg = None

    for i in range(len(candles) - 2):
        c1 = candles[i]
        c3 = candles[i + 2]

        # Bearish FVG
        if c1.low > c3.high:
            bearish_fvg = {
                "timestamp": c3.timestamp,
                "fvg_high": c1.low,
                "fvg_low": c3.high,
                "timeframe": timeframe
            }

    if bearish_fvg is None:
        return None

    fvg_timestamp = bearish_fvg["timestamp"]
    fvg_high = bearish_fvg["fvg_high"]
    fvg_low = bearish_fvg["fvg_low"]

    # Check reclamation only within the last 30 minutes
    cutoff = candles[-1].timestamp - timedelta(minutes=30)

    for candle in candles:
        if candle.timestamp <= fvg_timestamp:
            continue

        if candle.timestamp < cutoff:
            continue

        # Bullish reclamation of the bearish FVG
        if candle.close > fvg_high:
            return {
                "inversion": True,
                "level": fvg_high,
                "timestamp": candle.timestamp,
                "fvg_high": fvg_high,
                "fvg_low": fvg_low,
                "timeframe": timeframe
            }

    return None

def find_bearish_inversion_level(candles, timeframe):
    """
    Find the most recent bullish FVG that has been reclaimed
    bearishly within the last 30 minutes.

    Returns:
        {
            "inversion": True,
            "level": float,
            "timestamp": datetime,
            "fvg_high": float,
            "fvg_low": float
        }

        or None if no inversion is found.
    """

    if len(candles) < 3:
        return None

    candles = sorted(candles, key=lambda c: c.timestamp)

    latest_timestamp = candles[-1].timestamp
    cutoff_timestamp = latest_timestamp - timedelta(minutes=30)

    # Identify bullish FVGs
    bullish_fvgs = []

    for i in range(2, len(candles)):
        c1 = candles[i - 2]
        c3 = candles[i]

        # Bullish FVG
        if c1.high < c3.low:
            bullish_fvgs.append({
                "fvg_high": c3.low,
                "fvg_low": c1.high,
                "timestamp": c3.timestamp,
                "index": i,
                "timeframe": timeframe
            })

    if not bullish_fvgs:
        return None

    # Start with the most recent bullish FVG
    latest_fvg = bullish_fvgs[-1]

    fvg_high = latest_fvg["fvg_high"]
    fvg_low = latest_fvg["fvg_low"]
    fvg_index = latest_fvg["index"]
    fvg_timestamp = latest_fvg["timestamp"]

    cutoff = candles[-1].timestamp - timedelta(minutes=30)


    # Check whether this FVG was reclaimed within the last 30 minutes
    for candle in candles:

        if candle.timestamp <= fvg_timestamp:
            continue

        if candle.timestamp < cutoff:
            continue

        # Bearish reclamation: candle closes below the bullish FVG
        if candle.close < fvg_low:
            return {
                "inversion": True,
                "level": fvg_low,
                "timestamp": candle.timestamp,
                "fvg_high": fvg_high,
                "fvg_low": fvg_low,
                "timeframe": timeframe
            }

    return None



def get_retracement_risk(
    direction,
    candle_repo,
    end_time,
    contract,
    start_time,
    mss_15m_start_time,
    mss_15m: dict | None,
) -> str | None:

    start_utc = start_time.astimezone(timezone.utc)
    mss_15m_start_time_utc = mss_15m_start_time.astimezone(timezone.utc)
    end_utc = end_time.astimezone(timezone.utc)
    

    mss_statuses = []
    inversion_statuses = []
    mss_unmitigated_levels = []
    unmitigated_mss_level = None
    mss_15m_status = None
    is_inversion_15m = False
    is_inversion_5m = False
    is_inversion_3m = False

    # Detect MSS on 3m and 5m
    for timeframe in (3, 5, 15):
        if timeframe == 15:
            start = mss_15m_start_time_utc
        else:
            start = start_utc
        candles = candle_repo.get_between(
            contract,
            timeframe,
            start,
            end_utc,
        )

        if direction == "bearish":
            mss_result = find_bearish_mss_level_swing_points(candles)
            print("mss_result_ss: ", mss_result)
            if mss_result and mss_result["mss_status"] == "CONFIRMED":
                mss_unmitigated_levels.append(mss_result["mss_level"])
            inversion_result = find_bearish_inversion_level(candles, timeframe)
            
        elif direction == "bullish":
            mss_result = find_bullish_mss_level_swing_points(candles)
            if mss_result and mss_result["mss_status"] == "CONFIRMED":

                mss_unmitigated_levels.append(mss_result["mss_level"])
            inversion_result = find_bullish_inversion_level(candles, timeframe)
        else:
            raise ValueError(f"Invalid direction: {direction}")
        if inversion_result:
            if timeframe == 15:
                is_inversion_15m = True
            elif timeframe == 5:
                is_inversion_5m = True
            elif timeframe == 3:
                is_inversion_3m = True
        mss_statuses.append(
            mss_result["mss_status"] if mss_result else None
        )
        if inversion_result:
            inversion_statuses.append(inversion_result)
        if timeframe == 15 and mss_result:
            mss_15m_status = mss_result["mss_status"]


    # Include 15m MSS status if available
    mss_statuses.append(
        mss_15m["mss_status"] if mss_15m else None
    )

    # Ignore timeframes where MSS detection returned None
    statuses = [
        status for status in mss_statuses
        if status is not None
    ]
    if direction == "bearish":
        print("bearish unmitigated mss levels: ", mss_unmitigated_levels)
        unmitigated_mss_level = (
            min(mss_unmitigated_levels)
            if mss_unmitigated_levels
            else None
        )
    else:
        # unmitigated_mss_level = max(mss_unmitigated_levels)
        print("bullish unmitigated mss levels: ", mss_unmitigated_levels)
        unmitigated_mss_level = (
            max(mss_unmitigated_levels)
            if mss_unmitigated_levels
            else None
        )

    
    if not statuses:
        if not inversion_statuses:
            return None, None
        else:
            if is_inversion_15m:
                return RetracementRisk.LOW.value, None
            return RetracementRisk.MEDIUM.value, None

    # HIGH: At least one MSS has not been touched
    if "NOT_TOUCHED" in statuses:
        if not inversion_statuses:
            return RetracementRisk.HIGH.value, None
        else:
            if is_inversion_15m:
                return RetracementRisk.LOW.value, None
            return RetracementRisk.MEDIUM.value, None

    if mss_15m_status == "WICK_ONLY":
        if not inversion_statuses:
            return RetracementRisk.HIGH.value, None
        else:
            if is_inversion_15m:
                return RetracementRisk.LOW.value, None
            return RetracementRisk.MEDIUM.value, None


    if "WICK_ONLY" in statuses:
        if not inversion_statuses:
            return RetracementRisk.HIGH.value, None
        else:
            if is_inversion_15m:
                return RetracementRisk.LOW.value, None
            return RetracementRisk.MEDIUM.value, None
    # MEDIUM: MSS is wicked or confirmed but not mitigated
    if "WICK_ONLY" in statuses or "CONFIRMED" in statuses:
        return RetracementRisk.MEDIUM.value, unmitigated_mss_level

    # LOW: All detected MSS levels are mitigated
    if all(status == "MITIGATED" for status in statuses):
        return RetracementRisk.LOW.value, None

    if inversion_statuses:
        if is_inversion_15m:
            return RetracementRisk.LOW.value, None
        return RetracementRisk.MEDIUM.value, None
    return RetracementRisk.HIGH.value, None
