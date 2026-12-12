from datetime import timedelta

from framework.models.auction.models.enums import HTFSwingStatus
from data.models.candle import Candle
from framework.models.auction.models.htf_swing import HTFSwing, SwingType

def update_swing_status(
    swings: list[HTFSwing],
    ltf_candles: list[Candle],
    htf_candles: list[Candle],
) -> None:
    """
    Updates the status of every HTF swing.

    BUY-SIDE / HIGH swing:
        OPEN -> TOUCHED when price first touches the swing level.
        OPEN/TOUCHED -> SWEPT when price subsequently trades through
        the swing level.

    SELL-SIDE / LOW swing:
        OPEN -> TOUCHED when price first touches the swing level.
        OPEN/TOUCHED -> SWEPT when price subsequently trades through
        the swing level.

    Important:
        A touch does NOT mean the swing has been swept.

        A swing can therefore transition:

            OPEN -> TOUCHED -> SWEPT

        A candle that opens directly beyond the swing level after the
        previous candle was completely on the opposite side is treated
        as a sweep.

        Once price is already beyond the level, subsequent candles do
        not generate another sweep.

    Status is updated in-place.
    """

    if not swings or not ltf_candles:
        return

    # Ensure chronological order
    ltf_candles = sorted(ltf_candles, key=lambda c: c.timestamp)

    for swing in swings:

        # ---------------------------------------------------------
        # Already reclaimed or swept
        # ---------------------------------------------------------

        if swing.status in (
            # HTFSwingStatus.SWEPT,
            HTFSwingStatus.RECLAIMED,
        ):
            continue

        # ---------------------------------------------------------
        # Determine when the swing becomes eligible for interaction
        # ---------------------------------------------------------

        if swing.timeframe == "1h":
            swing_confirmation_time = (
                swing.timestamp + timedelta(hours=2)
            )
        
        elif swing.timeframe == "4h":
            swing_confirmation_time = (
                swing.timestamp + timedelta(hours=8)
            )

        elif swing.timeframe == "7h":
            swing_confirmation_time = (
                swing.timestamp + timedelta(hours=14)
            )

        elif swing.timeframe == "1d":
            swing_confirmation_time = (
                swing.timestamp + timedelta(days=2)
            )

        else:
            raise ValueError(
                f"Unsupported swing timeframe: {swing.timeframe}"
            )

        # ---------------------------------------------------------
        # Need a previous candle because sweep detection depends
        # on whether price was completely on the opposite side
        # of the swing before the current candle.
        # ---------------------------------------------------------
        # =========================================================
        # 1. LTF interaction with levels
        # =========================================================
        for i in range(1, len(ltf_candles)):

            previous_candle = ltf_candles[i - 1]
            candle = ltf_candles[i]

            # Ignore candles before the swing was confirmed
            if candle.timestamp < swing_confirmation_time:
                continue

            # -----------------------------------------------------
            # BUY-SIDE / HIGH SWING
            # -----------------------------------------------------

            if swing.swing_type == SwingType.BUY_SIDE:

                # -------------------------------------------------
                # We only care about the FIRST interaction after
                # price was completely below the swing.
                #
                # If previous candle was completely below:
                #
                #     previous.high < swing.price
                #
                # and current candle reaches the level:
                #
                #     current.high == swing.price
                #
                # -> TOUCHED
                #
                # If current candle exceeds it:
                #
                #     current.high > swing.price
                #
                # -> SWEPT
                # -------------------------------------------------
                previous_below = previous_candle.high < swing.lower
                previous_interacted = (
                    previous_candle.high >= swing.lower
                    and previous_candle.low <= swing.upper
                )

                # if previous_candle.high <= swing.lower:
                if previous_below or previous_interacted:

                    # ---------------------------------------------
                    # Mitigated - swing close to swing price (high/low or middle candle wick)
                    # ---------------------------------------------
                    if candle.high == swing.close:
                        swing.status = HTFSwingStatus.TOUCHED
                        swing.mitigation_time = candle.timestamp
                        swing.is_touched = True
                        swing.is_mitigated = True

                        # Do NOT mark swept.
                        # Continue looking for a future sweep.
                        continue

                    elif candle.high > swing.close and candle.high <= swing.price:

                        swing.status = HTFSwingStatus.MITIGATED
                        swing.mitigation_time = candle.timestamp
                        swing.is_touched = False
                        swing.is_mitigated = True
                        # Do NOT mark swept.
                        # Continue looking for a future sweep.
                        continue

                    # ---------------------------------------------
                    # Price penetrated the swing
                    # ---------------------------------------------

                    elif candle.high > swing.price:

                        swing.is_swept = True
                        swing.status = HTFSwingStatus.SWEPT
                        swing.mitigation_time = candle.timestamp
                        swing.is_touched = False
                        swing.is_mitigated = True

                        break

            # -----------------------------------------------------
            # SELL-SIDE / LOW SWING
            # -----------------------------------------------------

            else:

                # -------------------------------------------------
                # We only care about the FIRST interaction after
                # price was completely above the swing.
                #
                # If previous candle was completely above:
                #
                #     previous.low > swing.price
                #
                # and current candle reaches the level:
                #
                #     current.low == swing.price
                #
                # -> TOUCHED
                #
                # If current candle goes below it:
                #
                #     current.low < swing.price
                #
                # -> SWEPT
                # -------------------------------------------------
                previous_above = previous_candle.low > swing.upper
                previous_interacted = (
                    previous_candle.low <= swing.upper
                    and previous_candle.high >= swing.lower
                )

                # if previous_candle.low >= swing.close:
                if previous_above or previous_interacted:

                    # ---------------------------------------------
                    # Mitigated - swing close to swing price (high/low or middle candle wick)
                    # ---------------------------------------------
                    if candle.low == swing.close:
                        swing.status = HTFSwingStatus.TOUCHED
                        swing.mitigation_time = candle.timestamp
                        swing.is_touched = True
                        swing.is_mitigated = True

                        # Do NOT mark swept.
                        # Continue looking for a future sweep.
                        continue

                    # ---------------------------------------------
                    # Exact touch
                    # ---------------------------------------------

                    elif candle.low < swing.close and candle.low >= swing.price:

                        swing.status = HTFSwingStatus.MITIGATED
                        swing.mitigation_time = candle.timestamp
                        swing.is_touched = False
                        swing.is_mitigated = True

                        # Do NOT mark swept.
                        # Continue looking for a future sweep.
                        continue

                    # ---------------------------------------------
                    # Price penetrated the swing
                    # ---------------------------------------------

                    elif candle.low < swing.price:

                        swing.is_swept = True
                        swing.status = HTFSwingStatus.SWEPT
                        swing.mitigation_time = candle.timestamp
                        swing.is_touched = False
                        swing.is_mitigated = True

                        break
        # =========================================================
        # 2. HTF RECLAIM
        # =========================================================

        for htf_candle in htf_candles:

            # Don't evaluate the confirmation candle itself
            # or anything before the swing becomes confirmed.
            if htf_candle.timestamp < swing_confirmation_time:
                continue

            # BUY-SIDE / HIGH SWING
            if swing.swing_type == SwingType.BUY_SIDE:

                if htf_candle.close > swing.price:
                    swing.status = HTFSwingStatus.RECLAIMED
                    
                    if swing.timeframe == "1h":
                        swing.reclaim_time = htf_candle.timestamp + timedelta(hours=1)

                    elif swing.timeframe == "4h":
                        swing.reclaim_time = htf_candle.timestamp + timedelta(hours=4)
            
                    elif swing.timeframe == "7h":
                        swing.reclaim_time = (
                            htf_candle.timestamp + timedelta(hours=7)
                        )
            
                    elif swing.timeframe == "1d":
                        swing.reclaim_time = (
                            htf_candle.timestamp + timedelta(days=1)
                        )
                    break

            # SELL-SIDE / LOW SWING
            else:

                if htf_candle.close < swing.price:
                    swing.status = HTFSwingStatus.RECLAIMED
                    if swing.timeframe == "1h":
                        swing.reclaim_time = htf_candle.timestamp + timedelta(hours=1)

                    elif swing.timeframe == "4h":
                        swing.reclaim_time = htf_candle.timestamp + timedelta(hours=4)
            
                    elif swing.timeframe == "7h":
                        swing.reclaim_time = (
                            htf_candle.timestamp + timedelta(hours=7)
                        )
            
                    elif swing.timeframe == "1d":
                        swing.reclaim_time = (
                            htf_candle.timestamp + timedelta(days=1)
                        )
                    break

            